"""Décision finale sur les achats complets d'un seul trajet. Aucun accès réseau."""
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_CEILING
import re
import statistics
from urllib.parse import urlsplit

from routes import AEROPORTS, BASES, route

BAD = (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError, OverflowError)


def ensure(test):
    if not test:
        raise ValueError("contrôle de cohérence")


def instant(s):
    v = datetime.fromisoformat(s.replace("Z", "+00:00"))
    ensure(v.tzinfo is not None)
    return int(v.timestamp())


def fresh(ts, now):
    ensure(-60 <= now - ts <= 1800)
    return ts


def price(p, currency, *, signal=False):
    ensure(signal or p["status"] == "verified")
    ensure(p["currency"] == currency and type(p["amount"]) in (int, float))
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
    name = link["provider_name"].strip()
    ensure(1 <= len(name) <= 90 and not re.search(r'[<>\x00-\x1f]', name))
    return dict(cents=price(link["price"], currency), url=url, name=name,
                specificity=specificity, airline=link.get("provider_type") == "airline")


def segments(it, key, a, b, day, now):
    source = it[key]["segments"]
    ensure(1 <= len(source) <= 2 and not it[key].get("self_transfer"))
    items = []
    for s in source:
        origin, dest = s["departure_airport"], s["arrival_airport"]
        ensure(all(re.fullmatch("[A-Z]{3}", c) for c in (origin, dest)) and origin != dest)
        start, end = instant(s["departure_time_utc"]), instant(s["arrival_time_utc"])
        ensure(now < start < end and end - start <= 86400)
        if items:
            ensure(items[-1]["to"] == origin and 0 < start - items[-1]["end"] <= 86400)
        depart, land = s["departure_time_local"], s["arrival_time_local"]
        for stamp, utc in ((depart, start), (land, end)):
            ensure("T" in stamp and abs(datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc).timestamp()-utc) <= 14*3600)
        flight = s["marketing_carrier_code"] + " " + str(s["flight_number"])
        ensure(re.fullmatch(r"[A-Z0-9]{2,3} [A-Z0-9]{1,8}", flight))
        items.append(dict(flight=flight, origin=origin, to=dest, start=start, end=end,
                          depart=depart[:16], land=land[:16]))
    ensure(items[0]["origin"] == a and items[-1]["to"] == b and items[0]["depart"][:10] == day)
    return items


def itinerary(it, pair, now):
    o, d, out, back = pair
    ensure(not it.get("self_transfer") and it.get("cabin_class", "economy") == "economy")
    legs = {"outbound": segments(it, "outbound", o, d, out, now)}
    if back:
        legs["inbound"] = segments(it, "inbound", d, o, back, now)
        ensure(legs["inbound"][0]["start"] > legs["outbound"][-1]["end"])
    else:
        ensure(not it.get("inbound"))
    return legs


def purchases(reply, ref, pair, currency, now):
    """Les liens d'un même groupe sont interchangeables. Chaque groupe est obligatoire."""
    it = reply["itinerary"]
    ensure(not it.get("ignav_id") or it["ignav_id"] == ref["ignav_id"])
    legs = itinerary(it, pair, now)
    ensure(legs == itinerary(ref, pair, now))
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
            except BAD:
                continue
        best = min(options, key=lambda v: (v["cents"], v["specificity"] != "exact_flight", not v["airline"]))
        basket.append(dict(best, legs=sorted(keys, reverse=True)))
    ensure(seen == legs.keys() and sum(g["cents"] for g in basket) == price(it["price"], currency))
    basket.sort(key=lambda g: g["legs"][0] != "outbound")
    return legs, basket


def lookup(api, pair, market, now, count=2):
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
        observed = fresh(instant(result["observed_at"]), now)
        pool = []
        for it in result["itineraries"]:
            try:
                if not isinstance(it.get("ignav_id"), str) or not it["ignav_id"]:
                    continue
                legs = itinerary(it, pair, now)
                pool.append((price(it["price"], cur), legs["outbound"][0]["flight"].split()[0], it))
            except BAD:
                continue
    except BAD:
        return []
    pool.sort(key=lambda row: row[0])
    # Tester aussi une autre compagnie si son devis est à moins de 10 %.
    if len(pool) > 2:
        alt = next((i for i, row in enumerate(pool) if row[1] != pool[0][1] and row[0] <= 1.10*pool[1][0]), 1)
        pool.insert(1, pool.pop(alt))
    offers, seen = [], set()
    for _, _, it in pool:
        if len(seen) >= count:
            break
        code = it["ignav_id"]
        if code in seen:
            continue
        seen.add(code)
        reply = api("booking-links", dict(ignav_id=code, allow_third_party=True))
        try:
            ts = min(observed, fresh(instant(reply["observed_at"]), now)) if reply.get("observed_at") else observed
            legs, groups = purchases(reply, it, pair, cur, now)
            offers.append(dict(market=market, currency=cur, observed=ts, legs=legs, groups=groups))
        except BAD:
            continue
    return offers


def compare(api, pair, now, fx=None, split=False):
    o, d, out, back = pair
    ensure(o in BASES and d in AEROPORTS and 3 <= (date.fromisoformat(back)-date.fromisoformat(out)).days <= 21)
    offers = lookup(api, pair, "MA", now)
    if fx:
        offers += lookup(api, pair, "FR", now)
    if split:
        forwards = lookup(api, (o, d, out, None), "MA", now, 1)
        for go in forwards:
            for ret in lookup(api, (d, o, back, None), "MA", now, 1):
                if go["legs"]["outbound"][-1]["end"] >= ret["legs"]["outbound"][0]["start"]:
                    continue
                offers.append(dict(market="MA", currency="MAD", observed=min(go["observed"], ret["observed"]),
                                   legs=dict(outbound=go["legs"]["outbound"], inbound=ret["legs"]["outbound"]),
                                   groups=go["groups"]+[dict(ret["groups"][0], legs=["inbound"])]))
    for f in offers:
        foreign = f["currency"] != "MAD"
        rate, stamp = fx if foreign else ("1", "")
        cents = sum(g["cents"] for g in f["groups"])
        f.update(o=o, d=d, out=out, back=back, city=AEROPORTS[d][0], rate=str(rate), fxdate=stamp,
                 mad=convert(cents, rate), total=cents, compared=len(offers))
    return min(offers, key=lambda f: (Decimal(f["total"])*Decimal(f["rate"]), len(f["groups"]),
                                      f["market"] != "MA", -f["observed"]), default=None)


def evaluate(hist, pair, mad, day):
    o, d, *_ = pair
    prior = [v for k, v in hist.get(route(o, d), {}).items() if 1 <= (day-date.fromisoformat(k)).days <= 90]
    ref = round(statistics.median(v[0] for v in prior)) if len(prior) >= 7 else 0
    low = min(v[1] for v in prior) if ref else 0
    record = bool(ref and mad <= .8*ref and low - mad >= max(30, .01*low))
    good = record or mad <= ref*.60 or mad <= AEROPORTS[d][1]
    return dict(reference=ref, previous=low, days=len(prior), record=record, deal=good)
