"""RSB V6. Python 3.11+, bibliothèque standard. Aucune dépense sans réservation WordPress."""
import base64
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import statistics
import sys
import time
from urllib import error, parse, request

from prix import BAD, compare, convert, ensure, evaluate, price
from routes import AEROPORTS, BASES, PRIORITES, route


class Failure(Exception):
    pass


class Direct(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, data=None, headers=None, timeout=42):
    head = {"Accept": "application/json", "User-Agent": "RSB-Radar/6.0"}
    head.update(headers or {})
    if data is not None:
        head["Content-Type"] = "application/json"
        data = json.dumps(data, allow_nan=False).encode()
    try:
        req = request.Request(url, data=data, headers=head)
        with request.build_opener(Direct()).open(req, timeout=timeout) as r:
            obj = json.loads(r.read(6000000))
            if not isinstance(obj, dict):
                raise Failure("Format JSON inattendu")
            return obj
    except error.HTTPError as e:
        raise Failure("HTTP " + str(e.code)) from None
    except (ValueError, OSError, error.URLError, EOFError):
        raise Failure("Réseau ou JSON invalide") from None


def secret(name):
    v = os.environ.get(name, "").strip()
    if not v:
        raise Failure("Configuration manquante " + name)
    return v


def wordpress(endpoint, data):
    root = secret("WP_URL").rstrip("/")
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+(?:/[\w.-]+)*', root):
        raise Failure("WP_URL doit être une adresse HTTPS sans wp-admin.")
    token = base64.b64encode((secret("WP_USER")+":"+secret("WP_APP_PASSWORD")).encode()).decode()
    try:
        result = fetch(root+"/wp-json/rsb/v6/"+endpoint, data, {"Authorization": "Basic "+token})
    except Failure as e:
        raise Failure("WordPress /"+endpoint+" — "+str(e)) from None
    if result.get("protocol") != 6:
        raise Failure("Connecteur WordPress V6 manquant")
    return result


def get_fx(day):
    # Un taux trop ancien ou absent écarte la France, jamais de taux inventé.
    try:
        source = fetch("https://api.frankfurter.dev/v2/rate/EUR/MAD", timeout=10)
        ensure(source["base"] == "EUR" and source["quote"] == "MAD")
        rate, stamp = str(source["rate"]), source["date"]
        ensure(5 < float(rate) < 20 and 0 <= (day-date.fromisoformat(stamp)).days <= 5)
        return rate, stamp
    except (Failure, *BAD):
        return None


class Budget:
    def __init__(self, grant):
        self.remaining = grant["calls"]
        self.deadline = grant["deadline"]
        self.stats = Counter()
        self.errors = Counter()
        self.last = 0

    def __call__(self, service, payload):
        if not self.remaining or time.time()+48 >= self.deadline:
            self.remaining = 0
            return {}
        time.sleep(max(0, .4-(time.monotonic()-self.last)))
        self.remaining -= 1
        self.stats[service] += 1
        self.last = time.monotonic()
        try:
            return fetch("https://ignav.com/api/fares/"+service, payload, {"X-Api-Key": secret("IGNAV_API_KEY")})
        except Failure as e:
            self.errors[service+" "+str(e)] += 1
            if str(e) in ("HTTP 401", "HTTP 402", "HTTP 403", "HTTP 429") or sum(self.errors.values()) >= 6:
                self.remaining = 0
            return {}


class Signals:
    def __init__(self, day, history):
        self.day = day
        self.history = history
        self.quotes = {}
        self.sources = Counter()
        self.cal = defaultdict(dict)

    def add(self, src, o, d, out, back, mad):
        if o not in BASES or d not in AEROPORTS or not 1 <= mad <= 1000000:
            return
        a, b = date.fromisoformat(out), date.fromisoformat(back)
        if not (2 <= (a-self.day).days <= 300 and 3 <= (b-a).days <= 21):
            return
        pair = (o, d, out, back)
        if pair not in self.quotes or self.quotes[pair][0] > mad:
            self.quotes[pair] = mad, src
        self.sources[src] += 1
        if src == "calendrier":
            values = self.cal[route(o, d)]
            values[out] = min(mad, values.get(out, mad))

    def ranked(self):
        def score(pair):
            p, source = self.quotes[pair]
            v = evaluate(self.history, pair, p, self.day)
            base = v["reference"] or AEROPORTS[pair[1]][1] or 2000
            return (0 if v["record"] else 1 if v["deal"] else 2,
                    p/base + (.05 if source == "cache" else 0), p, pair)
        # Conserver les retours distincts. Donner un tour à chaque axe.
        groups = defaultdict(list)
        for key in sorted(self.quotes, key=score):
            groups[key[:2]].append(key)
        return [v[i] for i in range(3) for v in groups.values() if len(v) > i]

    def updates(self):
        return {r: [round(statistics.median(v.values())), min(v.values()), len(v)]
                for r, v in self.cal.items() if len(v) >= 7}


def calendar(api, pool, o, d, start, stay):
    finish = start + timedelta(days=30)
    response = api("cheapest-dates", dict(origin=o, destination=d, adults=1, max_stops=1,
                   market="MA", stay_days=stay,
                   departure_date_range=dict(start=start.isoformat(), end=finish.isoformat())))
    if not response or response.get("origin", o) != o or response.get("destination", d) != d:
        return
    for item in response.get("dates") or []:
        try:
            if item["status"] != "priced":
                continue
            a = date.fromisoformat(item["departure_date"])
            b = date.fromisoformat(item["return_date"])
            ensure(start <= a <= finish and (b-a).days == stay)
            pool.add("calendrier", o, d, a.isoformat(), b.isoformat(),
                     convert(price(item["price"], "MAD", signal=True), "1"))
        except BAD:
            continue


def extra(pool, seq, fx, serp):
    """Les sources externes proposent des dates. Elles ne fournissent jamais de lien publié."""
    first = pool.day + timedelta(days=5)
    if os.getenv("TP_TOKEN") and fx:
        for i, origin in enumerate(BASES):
            m = (first.month-1 + (seq+i)%6)
            month = f"{first.year+m//12:04}-{m%12+1:02}"
            q = dict(origin=origin, departure_at=month, one_way="false", sorting="price",
                     unique="false", limit=1000, direct="false", currency="eur", cy="eur")
            try:
                time.sleep(.32)
                data = fetch("https://api.travelpayouts.com/aviasales/v3/prices_for_dates?"+
                             parse.urlencode(q), headers={"X-Access-Token": secret("TP_TOKEN")}, timeout=12)
                ensure(data.get("success") is True and data.get("currency", "eur").lower() == "eur")
                for item in data.get("data", []):
                    try:
                        o = item.get("origin_airport") or item["origin"]
                        d = item.get("destination_airport") or item["destination"]
                        ensure(o == origin)
                        pool.add("cache", o, d, item["departure_at"][:10], item["return_at"][:10],
                                 convert(round(float(item["price"])*100), fx[0]))
                    except BAD:
                        continue
            except (Failure, *BAD):
                pool.sources["erreurs_cache"] += 1
                if pool.sources["erreurs_cache"] >= 2:
                    break
    if serp:
        o, d = PRIORITES[(seq+11) % len(PRIORITES)].split("-")
        params = dict(engine="google_flights_calendar", departure_id=o, arrival_id=d,
                      date_range_start=first.isoformat(), date_range_end=(first+timedelta(days=60)).isoformat(),
                      type=1, round_trip_days=7, currency="MAD", gl="ma", hl="fr", api_key=secret("SERPAPI_KEY"))
        try:
            data = fetch("https://serpapi.com/search?"+parse.urlencode(params))
            for row in data["prices"]:
                try:
                    pool.add("google", o, d, row["outbound_date"], row["return_date"], round(float(row["price"])))
                except BAD:
                    continue
        except (Failure, *BAD):
            pool.sources["erreurs_google"] += 1


def scan(grant, history, fx, api, now):
    day = datetime.fromtimestamp(now, timezone.utc).date()
    seq = grant["seq"]-1
    pool = Signals(day, history)
    extra(pool, seq, fx, grant.get("serp"))
    count = min(7, max(1, grant["calls"]//6))
    # Un axe prioritaire du rapport, puis rotation et opportunités des autres sources.
    axes = [PRIORITES[seq % 4]]
    if count > 2:
        for pair in pool.ranked():
            axis = "-".join(pair[:2])
            if axis not in axes:
                axes.append(axis)
            if len(axes) >= 3:
                break
    for i in range(len(PRIORITES)):
        axis = PRIORITES[(seq*5+i+4) % len(PRIORITES)]
        if axis not in axes:
            axes.append(axis)
        if len(axes) >= count:
            break
    for i, axis in enumerate(axes[:count]):
        # Les 4 phases des axes prioritaires ne sont pas synchronisées avec les séjours.
        phase = (seq//4 if i == 0 else seq+i)
        first = day + timedelta(days=4 + 31*((phase//4) % 6))
        calendar(api, pool, *axis.split("-"), first, [7, 3, 4, 10][phase % 4])
    ranked = pool.ranked()
    active = [tuple(x) for x in grant.get("active", []) if x[0] in BASES and x[1] in AEROPORTS
              and date.fromisoformat(x[2]) >= day+timedelta(days=2)]
    # Recontrôler d'abord une offre en fin de vie puis alterner nouveauté et ancien tarif.
    queue = []
    for n in range(max(len(ranked), len(active))):
        if n < len(active):
            queue.append(active[n])
        if n < len(ranked):
            queue.append(ranked[n])
    answers, checked = [], []
    for i, pair in enumerate(dict.fromkeys(queue)):
        if api.remaining < 2:
            break
        checked.append(pair)
        item = compare(api, pair, int(time.time()), fx, split=(i == 0 and api.remaining >= (10 if fx else 7)))
        if item:
            item.update(evaluate(history, pair, item["mad"], day))
            answers.append(item)
    return dict(offers=answers, checked=checked, history=pool.updates(),
                stats=dict(sources=dict(pool.sources), calls=dict(api.stats), errors=dict(api.errors),
                           candidates=len(ranked), currency="MA+FR" if fx else "MA"))


def main(mode):
    if mode not in ("connexion", "apercu", "production"):
        raise Failure("Mode non autorisé")
    status = wordpress("status", {})
    print("Connexion V6 réussie. Public =", status["live"], "• Solde V6 du jour =", status["today"],
          "• Solde V6 du mois =", status["month"])
    if mode == "connexion":
        return
    if os.getenv("RSB_MODE") != mode:
        raise Failure("Positionner la variable RSB_MODE sur le mode choisi.")
    secret("IGNAV_API_KEY")
    if mode == "production" and not status["live"]:
        raise Failure("Activer la vitrine dans WordPress avant le mode production.")
    if not status["ready"]:
        raise Failure("Quotas non initialisés dans Outils → RSB V6.")
    if min(status["today"], status["month"]) < 3:
        raise Failure("Quota disponible insuffisant.")
    hist = json.loads(Path(__file__).with_name("historique.json").read_text())
    latest = Path(__file__).resolve().parents[1]/"data"/"etat.json"
    if latest.is_file():
        old = json.loads(latest.read_text(encoding="utf-8"))
        for key, dates in old.get("histo", {}).items():
            hist.setdefault(key, {}).update(dates)
    now = int(time.time())
    fx = get_fx(datetime.fromtimestamp(now, timezone.utc).date())
    google = bool(os.getenv("RSB6_SERPAPI_KEY")) or (mode == "production" and bool(os.getenv("SERPAPI_KEY")))
    if os.getenv("RSB6_SERPAPI_KEY"):
        os.environ["SERPAPI_KEY"] = os.environ["RSB6_SERPAPI_KEY"]
    grant = wordpress("reserve", {"mode": mode, "serp": google})
    print("Réservation Ignav", grant["calls"], "• SerpApi", int(grant["serp"]))
    if not fx:
        print("Taux EUR/MAD récent indisponible. France et cache EUR ignorés.")
    for key, vals in (grant.get("history") or {}).items():
        hist.setdefault(key, {}).update(vals)
    batch = scan(grant, hist, fx, Budget(grant), now)
    print(json.dumps(batch["stats"], ensure_ascii=False))
    for item in batch["offers"]:
        print(item["o"], item["d"], item["out"], item["back"], item["mad"], "MAD",
              item["market"], len(item["groups"]), "achat(s)", item["compared"], "plan(s) contrôlé(s)")
    outcome = wordpress("submit", dict(batch, token=grant["token"]))
    print(mode, "• Offres actives", outcome["active"], "• Contrôles", len(batch["checked"]))
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"## RSB V6 · {mode}\n\n{outcome['active']} offres actives · {len(batch['checked'])} dates contrôlées\n\n")
            f.write("| Trajet | Aller | Retour | MAD | Marché | Achats | Devis complets |\n|---|---|---|---:|---|---:|---:|\n")
            for v in batch["offers"]:
                f.write(f"|{v['o']} → {v['d']}|{v['out']}|{v['back']}|{v['mad']}|{v['market']}|{len(v['groups'])}|{v['compared']}|\n")
    if not batch["offers"]:
        raise Failure("Aucun résultat vérifiable. Consulter les compteurs sans relancer en boucle.")


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) == 2 else "")
    except Failure as e:
        print("Arrêt contrôlé —", e)
        sys.exit(1)
    except Exception as e:
        print("Arrêt technique —", type(e).__name__)
        sys.exit(1)
