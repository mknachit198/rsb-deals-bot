"""Décision finale sur les achats complets d'un seul trajet. Aucun accès réseau."""
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_CEILING
import re
import statistics
from urllib.parse import urlsplit

from routes import AEROPORTS, BASES, route

BAD = (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, OverflowError)
# Motifs de rejet comptés pendant un scan : ils disent pourquoi une réponse
# d'API valide n'a pas donné d'offre publiable.
REJETS = Counter()


def ensure(test, reason="coherence"):
    if not test:
        raise ValueError("rejet:" + reason)


def why(e):
    text = str(e.args[0]) if e.args else ""
    if text.startswith("rejet:"):
        return text[6:]
    if isinstance(e, KeyError):
        return "champ_absent:" + text[:30]
    return type(e).__name__


def instant(s):
    v = datetime.fromisoformat(s.replace("Z", "+00:00"))
    ensure(v.tzinfo is not None)
    return int(v.timestamp())


def fresh(ts, now):
    ensure(-60 <= now - ts <= 1800, "prix_trop_ancien")
    return ts


def price(p, currency, *, signal=False):
    ensure(signal or p["status"] == "verified", "prix_non_verifie")
    iso = str(p["currency"])
    ensure(iso == currency, "devise_" + (iso if re.fullmatch("[A-Z]{3}",iso) else "invalide"))
    ensure(type(p["amount"]) in (int, float), "montant")
    x = Decimal(str(p["amount"])) * 100
    ensure(x.is_finite() and 0 < x <= 100000000 and x == x.to_integral())
    return int(x)


def convert(cents, rate):
    return int((Decimal(cents) * Decimal(str(rate)) / 100).to_integral_value(rounding=ROUND_CEILING))


def vendor(link, currency):
    url = link["url"]
    u = urlsplit(url)
    ensure(url.startswith("https://") and len(url) <= 4096 and not re.search(r'[\s\\<>"\x00-\x1f]', url))
    ensure(u.hostname and u.netloc.lower() == u.hostname and re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,24}', u.hostname))
    ensure(not u.hostname.endswith((".localhost", ".internal", ".local")))
    specificity = link.get("specificity") or "unknown"
    ensure(specificity in ("exact_flight", "search_results", "unknown"))
    # Même règle que sanitize_text_field() de WordPress, sinon tout le lot est refusé.
    name = " ".join(link["provider_name"].split())
    ensure(1 <= len(name) <= 90 and len(name.encode()) <= 160 and not re.search(r'[<>\x00-\x1f]', name)
           and not re.search(r'%[0-9A-Fa-f]{2}', name), "nom_vendeur")
    return dict(cents=price(link["price"], currency), url=url, name=name,
                specificity=specificity, airline=link.get("provider_type") == "airline")


def segments(it, key, a, b, day, now):
    source = it[key]["segments"]
    ensure(1 <= len(source) <= 2 and not it[key].get("self_transfer"), "escales")
    items = []
    for s in source:
        origin, dest = s["departure_airport"], s["arrival_airport"]
        ensure(all(re.fullmatch("[A-Z]{3}", c) for c in (origin, dest)) and origin != dest, "aeroport")
        start, end = instant(s["departure_time_utc"]), instant(s["arrival_time_utc"])
        ensure(now < start < end and end - start <= 86400, "horaires")
        if items:
            ensure(items[-1]["to"] == origin and 0 < start - items[-1]["end"] <= 86400, "correspondance")
        depart, land = s["departure_time_local"], s["arrival_time_local"]
        for stamp, utc in ((depart, start), (land, end)):
            ensure("T" in stamp and abs(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()-utc) <= 14*3600, "heure_locale")
        flight = s["marketing_carrier_code"] + " " + str(s["flight_number"])
        ensure(re.fullmatch(r"[A-Z0-9]{2,3} [A-Z0-9]{1,8}", flight), "numero_vol")
        items.append(dict(flight=flight, origin=origin, to=dest, start=start, end=end,
                          depart=depart[:16], land=land[:16]))
    ensure(items[0]["origin"] == a and items[-1]["to"] == b and items[0]["depart"][:10] == day, "trajet_ou_date")
    return items


def itinerary(it, pair, now):
    o, d, out, back = pair
    ensure(not it.get("self_transfer") and it.get("cabin_class", "economy") == "economy", "cabine_ou_auto_transfert")
    legs = {"outbound": segments(it, "outbound", o, d, out, now)}
    if back:
        legs["inbound"] = segments(it, "inbound", d, o, back, now)
        ensure(legs["inbound"][0]["start"] > legs["outbound"][-1]["end"], "retour_avant_aller")
    else:
        ensure(not it.get("inbound"), "retour_inattendu")
    return legs


def purchases(reply, ref, pair, currency, now):
    """Les liens d'un même groupe sont interchangeables. Chaque groupe est obligatoire."""
    it = reply["itinerary"]
    ensure(not it.get("ignav_id") or it["ignav_id"] == ref["ignav_id"], "ignav_id_different")
    legs = itinerary(it, pair, now)
    ensure(legs == itinerary(ref, pair, now), "itineraire_modifie")
    seen, basket = set(), []
    for group in reply["booking_options"]:
        keys = group["legs"]
        ensure(isinstance(keys, list) and keys and len(set(keys)) == len(keys))
        ensure(set(keys) <= legs.keys() and not seen.intersection(keys))
        seen.update(keys)
        options = []
        for link in group["links"]:
            try:
                options.append(vendor(link, currency))
            except BAD as e:
                REJETS["lien:" + why(e)] += 1
        ensure(options, "groupe_sans_lien_prix_verifie")
        best = min(options, key=lambda v: (v["cents"], v["specificity"] != "exact_flight", not v["airline"]))
        basket.append(dict(best, legs=sorted(keys, reverse=True)))
    ensure(seen == legs.keys(), "trajet_sans_achat")
    ensure(sum(g["cents"] for g in basket) == price(it["price"], currency), "total_liens_different")
    basket.sort(key=lambda g: g["legs"][0] != "outbound")
    return legs, basket


def lookup(api, pair, market, now, count=2, *, first=False, cap=None):
    """first : s'arrêter au premier achat valide. cap : ignorer les devis au-delà (centimes)."""
    # Chaque recherche doit laisser au moins un appel pour contrôler le lien.
    if api.remaining < 2:
        return []
    o, d, out, back = pair
    cur = "MAD" if market == "MA" else "EUR"
    query = dict(origin=o, destination=d, market=market, adults=1, departure_date=out,
                 max_stops=1, allow_third_party=True)
    if back:
        query["return_date"] = back
    result = api("round-trip" if back else "one-way", query)
    if not result:
        return []
    try:
        # L'heure de réception ne prouve pas l'heure du relevé.
        observed = fresh(instant(result["observed_at"]), now) if result.get("observed_at") is not None else None
        if observed is None:
            REJETS["info:heure_recherche_inconnue"] += 1
        pool = []
        for it in result["itineraries"]:
            try:
                ensure(isinstance(it.get("ignav_id"), str) and it["ignav_id"], "sans_ignav_id")
                legs = itinerary(it, pair, now)
                pool.append((price(it["price"], cur), legs["outbound"][0]["flight"].split()[0], it))
            except BAD as e:
                REJETS["recherche:" + why(e)] += 1
    except BAD as e:
        REJETS["reponse:" + why(e)] += 1
        return []
    pool.sort(key=lambda row: row[0])
    if cap is not None:
        kept = [row for row in pool if row[0] <= cap]
        REJETS["info:au_dessus_du_prix_habituel"] += bool(pool and not kept)
        pool = kept
    # Tester aussi une autre compagnie si son devis est à moins de 10 %.
    if len(pool) > 2:
        alt = next((i for i, row in enumerate(pool) if row[1] != pool[0][1] and row[0] <= 1.10*pool[1][0]), 1)
        pool.insert(1, pool.pop(alt))
    offers, seen = [], set()
    for _, _, it in pool:
        if len(seen) >= count or api.remaining <= 0:
            break
        code = it["ignav_id"]
        if code in seen:
            continue
        seen.add(code)
        # Budget renvoie aussi {} à l’échéance ou en cas d’erreur réseau.
        # Ne compter comme invalide qu’une réponse effectivement reçue.
        sent_before = api.stats["booking-links"]
        errors_before = sum(api.errors.values())
        reply = api("booking-links", dict(ignav_id=code, allow_third_party=True))
        if not reply:
            if api.stats["booking-links"] == sent_before:
                break
            if sum(api.errors.values()) != errors_before:
                continue
        try:
            stamps = [] if observed is None else [observed]
            if reply.get("observed_at") is not None:
                stamps.append(fresh(instant(reply["observed_at"]), now))
            ts = min(stamps, default=now)
            legs, groups = purchases(reply, it, pair, cur, now)
            offers.append(dict(market=market, currency=cur, observed=ts, dated=bool(stamps), legs=legs, groups=groups))
            if first:
                break
        except BAD as e:
            REJETS["achat:" + why(e)] += 1
    return offers


def confirm(api, pair, now, fx, cap, target=None, combo=False):
    """Contrôle économe d'un signal. Un deuxième marché ou deux allers simples ne sont
    demandés que si le premier devis manque ou dépasse nettement le prix signalé."""
    limit = cap*100 if cap else None
    offers = lookup(api, pair, "MA", now, first=True, cap=limit)

    def enough():
        best = min((sum(g["cents"] for g in f["groups"]) for f in offers if f["currency"] == "MAD"), default=None)
        return best is not None and (not target or best <= 105*target)
    if not enough() and combo and api.remaining >= 4:
        offers += singles(api, pair, now)
    elif not enough() and fx:
        offers += lookup(api, pair, "FR", now, first=True,
                         cap=int(limit/float(fx[0])) if limit else None)
    return offers


def singles(api, pair, now):
    o, d, out, back = pair
    offers = []
    for go in lookup(api, (o, d, out, None), "MA", now, 1):
        for ret in lookup(api, (d, o, back, None), "MA", now, 1):
            if go["legs"]["outbound"][-1]["end"] >= ret["legs"]["outbound"][0]["start"]:
                continue
            offers.append(dict(market="MA", currency="MAD", observed=min(go["observed"], ret["observed"]),
                               dated=go["dated"] and ret["dated"],
                               legs=dict(outbound=go["legs"]["outbound"], inbound=ret["legs"]["outbound"]),
                               groups=go["groups"]+[dict(ret["groups"][0], legs=["inbound"])]))
    return offers


def compare(api, pair, now, fx=None, split=False, *, allow_undated=True, cap=None, target=None, combo=False):
    o, d, out, back = pair
    ensure(o in BASES and d in AEROPORTS and 3 <= (date.fromisoformat(back)-date.fromisoformat(out)).days <= 21)
    if cap is not None:
        offers = confirm(api, pair, now, fx, cap, target, combo)
    else:
        # Avec quatre appels et un taux de change disponible, comparer un
        # devis complet par marché. Sinon le dernier appel FR resterait sans lien.
        limit_ma = 1 if fx and api.remaining == 4 else 2
        offers = lookup(api, pair, "MA", now, limit_ma)
        if fx:
            offers += lookup(api, pair, "FR", now)
        if split:
            offers += singles(api, pair, now)
    if not allow_undated:
        REJETS["achat:heure_inconnue"] += sum(not f["dated"] for f in offers)
        offers = [f for f in offers if f["dated"]]
    for f in offers:
        foreign = f["currency"] != "MAD"
        rate, stamp = fx if foreign else ("1", "")
        cents = sum(g["cents"] for g in f["groups"])
        f.update(o=o, d=d, out=out, back=back, city=AEROPORTS[d][0], rate=str(rate), fxdate=stamp,
                 mad=convert(cents, rate), total=cents, compared=len(offers))
    return min(offers, key=lambda f: (Decimal(f["total"])*Decimal(f["rate"]), len(f["groups"]),
                                      f["market"] != "MA", -f["observed"]), default=None)


def usual(hist, pair, day):
    """Plancher habituel : médiane des prix les plus bas du jour, sur 30 jours."""
    rows = [((day-date.fromisoformat(k)).days, v[1]) for k, v in hist.get(route(*pair[:2]), {}).items()]
    prior = [(age, low) for age, low in rows if 1 <= age <= 90]
    month = [low for age, low in prior if age <= 30]
    if len(month) < 7:
        return dict(reference=0, low30=0, previous=0, days=len(month))
    return dict(reference=round(statistics.median(month)), low30=min(month),
                previous=min(low for _, low in prior), days=len(month))


def anomaly(base, mad):
    """15 % sous le plancher habituel et au plus bas sur 30 jours (2 % d'arrondi), ou 35 % dessous."""
    ref = base["reference"]
    return bool(ref and (mad <= .65*ref or mad <= .85*ref and mad <= 1.02*base["low30"]))


def ceiling(base, pair):
    """Au-delà, le tarif est réel mais banal : il n'a pas sa place sur le radar."""
    return base["reference"] or AEROPORTS[pair[1]][1]


def evaluate(hist, pair, mad, day):
    base = usual(hist, pair, day)
    ref, low = base["reference"], base["previous"]
    record = bool(ref and mad <= .8*ref and low - mad >= max(30, .01*low))
    return dict(reference=ref, previous=low, days=base["days"], record=record,
                deal=record or anomaly(base, mad))
