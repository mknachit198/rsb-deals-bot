"""RSB V6. Python 3.11+, bibliothèque standard. Aucune dépense sans réservation WordPress."""
import base64
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import statistics
import sys
import threading
import time
import traceback
import uuid
from urllib import parse

import prix
from prix import BAD, anomaly, ceiling, compare, convert, ensure, evaluate, price, usual
from reseau import Failure, NetError, fetch_json, request_json
from routes import AEROPORTS, BASES, PRIORITES, route

PAID = ("apercu", "production")
# Une écriture déjà transmise ne doit pas être répétée. En cas de
# réponse perdue, le reçu peut être relu avec /status.
WP_POLICY = {"status": dict(retries=2, unsent_only=False),
             "reserve": dict(retries=1, unsent_only=True),
             "submit": dict(retries=1, unsent_only=True)}


def fetch(url, data=None, headers=None, timeout=42):
    """Un seul essai, pour les fournisseurs payants. Lève NetError détaillé."""
    return request_json(url, data, headers, timeout=(min(10, timeout), timeout))[0]


def secret(name):
    v = os.environ.get(name, "").strip()
    if not v:
        raise Failure("Configuration manquante " + name)
    return v


def wp_root():
    root = secret("WP_URL").rstrip("/")
    if not re.fullmatch(r'https://[A-Za-z0-9.-]+(?:/[\w.-]+)*', root):
        raise Failure("WP_URL doit être une adresse HTTPS sans wp-admin.")
    return root


def wordpress(endpoint, data):
    root = wp_root()
    token = base64.b64encode((secret("WP_USER")+":"+secret("WP_APP_PASSWORD")).encode()).decode()
    try:
        result, meta = fetch_json(root+"/wp-json/rsb/v6/"+endpoint, data,
                                  {"Authorization": "Basic "+token}, timeout=(10, 40),
                                  log=print, **WP_POLICY[endpoint])
    except NetError as e:
        hint = HINTS.get(e.status) or HINTS.get(e.category, "")
        if endpoint == "reserve" and e.sent and e.category != "http":
            hint += " La réservation a peut-être été enregistrée : attendre 20 min avant de relancer."
        if endpoint == "submit":
            hint += " Le quota du lot a déjà été réservé. Vérifier « Dernier lot » dans Outils → RSB V6."
        raise Failure(f"WordPress /{endpoint} — {e}" + (" → " + hint.strip() if hint.strip() else "")) from e
    print(f"  WordPress /{endpoint} : HTTP {meta['status']} en {meta['elapsed']:.1f} s via {meta['ip']}")
    if result.get("protocol") != 6:
        raise Failure("Connecteur WordPress V6 manquant")
    if endpoint == "status":
        if not (all(type(result.get(k)) is bool for k in ("live", "ready"))
                and all(type(result.get(k)) is int and result[k]>=0 for k in ("today", "month"))):
            raise Failure("Réponse /status incomplète. Aucun appel tarifaire.")
    return result


HINTS = {
    "connect_timeout": "Connexion TCP sans réponse. Le réseau, un pare-feu ou le serveur peuvent être en cause. "
                       "Consulter les journaux de l’hébergeur à l’heure UTC indiquée.",
    "connect_refused": "Port 443 fermé ou service web arrêté.",
    "unreachable": "Aucune route vers le serveur depuis ce runner.",
    "dns": "Nom de domaine introuvable : vérifier RSB6_WP_URL et le DNS.",
    "tls_certificate": "Certificat HTTPS invalide ou expiré.",
    "tls": "Échec de la négociation HTTPS.",
    "tls_timeout": "Négociation HTTPS sans réponse.",
    "read_timeout": "Connexion établie mais WordPress n'a pas répondu à temps (PHP lent ou bloqué).",
    "reset": "Connexion coupée par le serveur ou un intermédiaire.",
    "redirect": "Redirection : RSB6_WP_URL doit être l'adresse finale exacte (https, avec ou sans www).",
    "not_json": "Réponse non JSON : page de cache, de protection ou erreur PHP.",
    401: "Identifiant ou mot de passe d'application refusé, ou en-tête Authorization retiré par le serveur.",
    403: "Accès refusé : rôle Robot RSB V6, is_ssl() côté WordPress ou pare-feu/CDN.",
    404: "Route absente : extension RSB V6 désactivée ou permaliens.",
    409: "Une autre opération RSB V6 est en cours.",
    422: "Lot ou réservation refusés par WordPress (quotas, mode ou données).",
    429: "Limitation de débit de l'hébergeur ou du CDN.",
}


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
            status = getattr(e, "status", None)
            label = (f"HTTP {status} {getattr(e, 'code', '')}".strip() if status
                     else getattr(e, "category", str(e)))
            self.errors[service+" "+label] += 1
            if status in (401, 402, 403, 429) or str(e) in ("HTTP 401", "HTTP 402", "HTTP 403", "HTTP 429") \
                    or sum(self.errors.values()) >= 6:
                self.remaining = 0
            return {}


class Signals:
    def __init__(self, day, history):
        self.day = day
        self.history = history
        self.quotes = {}
        self.sources = Counter()
        self.cal = defaultdict(dict)
        self.alerts = 0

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
        values = self.cal[route(o, d)]
        values[out] = min(mad, values.get(out, mad))

    def ranked(self, seq=0):
        """Une piste par liaison : anomalies d'abord, puis les moins chères, en alternant
        les villes de départ. Un tiers différent des autres pistes passe devant à chaque lot."""
        best = {}
        for pair, (p, _) in self.quotes.items():
            base = usual(self.history, pair, self.day)
            limit = ceiling(base, pair)
            if limit and p <= limit:
                tier = 0 if anomaly(base, p) else 1
                row = (tier, p/(base["reference"] or limit) + p/2000, p, pair)
                key = route(*pair[:2])
                best[key] = min(row, best.get(key, row))
        rows = sorted(best.values())
        self.alerts = sum(r[0] == 0 for r in rows)
        rank, turn = Counter(), []
        for r in rows:
            n = rank[r[0], r[3][0]]
            rank[r[0], r[3][0]] += 1
            turn.append(((r[0], (n+seq) % 3 if r[0] else 0, n), r))
        return [r[3] for _, r in sorted(turn)]

    def updates(self):
        """Relevé du jour par liaison : [médiane, minimum, nombre de dates]."""
        return {r: [round(statistics.median(v.values())), min(v.values()), len(v)]
                for r, v in self.cal.items() if len(v) >= 3}


def calendar(api, pool, o, d, start, stay):
    """Un appel : 31 départs consécutifs. Renvoie [(prix, trajet)] du moins cher au plus cher."""
    finish = start + timedelta(days=30)
    response = api("cheapest-dates", dict(origin=o, destination=d, adults=1, max_stops=1,
                   market="MA", stay_days=stay,
                   departure_date_range=dict(start=start.isoformat(), end=finish.isoformat())))
    if not response or response.get("origin", o) != o or response.get("destination", d) != d:
        return []
    found = []
    for item in response.get("dates") or []:
        try:
            if item["status"] != "priced":
                continue
            a = date.fromisoformat(item["departure_date"])
            b = date.fromisoformat(item["return_date"])
            ensure(start <= a <= finish and (b-a).days == stay)
            mad = convert(price(item["price"], "MAD", signal=True), "1")
            pool.add("calendrier", o, d, a.isoformat(), b.isoformat(), mad)
            found.append((mad, (o, d, a.isoformat(), b.isoformat())))
        except BAD:
            continue
    return sorted(found)


CACHE = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates?"


class Radar:
    """Relevé large du cache Travelpayouts, sans appel Ignav. Ne fournit jamais de prix publié."""
    MONTHS, LIMIT, SECONDS, ERRORS = 6, 1800, 600, 40

    def __init__(self, pool, rate):
        self.pool, self.rate = pool, rate
        self.lock = threading.Lock()
        self.next = time.monotonic()
        self.stop = self.next + self.SECONDS
        self.calls = self.errors = 0
        self.ways = defaultdict(dict)

    def get(self, origin, dest, month, one_way):
        with self.lock:
            if self.calls >= self.LIMIT or self.errors >= self.ERRORS or time.monotonic() > self.stop:
                return []
            self.calls += 1
            self.next = max(self.next, time.monotonic()) + .25
            wait = self.next - time.monotonic()
        time.sleep(max(0, wait))
        q = dict(departure_at=month, one_way=str(one_way).lower(), sorting="price", unique="false",
                 limit=1000, direct="false", currency="eur", cy="eur")
        q.update({k: v for k, v in (("origin", origin), ("destination", dest)) if v})
        try:
            data = fetch(CACHE+parse.urlencode(q), headers={"X-Access-Token": secret("TP_TOKEN")}, timeout=20)
            ensure(data.get("success") is True and data.get("currency", "eur").lower() == "eur")
            return data.get("data") or []
        except (Failure, *BAD):
            with self.lock:
                self.errors += 1
            return []

    def read(self, task):
        origin, dest, month, one_way = task
        for item in self.get(*task):
            try:
                ensure(int(item.get("transfers") or 0) <= 1 and int(item.get("return_transfers") or 0) <= 1)
                o = item.get("origin_airport") or item["origin"]
                d = item.get("destination_airport") or item["destination"]
                out = item["departure_at"][:10]
                mad = convert(round(float(item["price"])*100), self.rate)
                with self.lock:
                    if one_way:
                        day = self.ways[o, d]
                        day[out] = min(mad, day.get(out, mad))
                    else:
                        self.pool.add("cache", o, d, out, item["return_at"][:10], mad)
            except BAD:
                continue

    def combine(self):
        """Deux allers simples du même aéroport : meilleur retour 3 à 21 jours après."""
        for (o, d), go in list(self.ways.items()):
            back = self.ways.get((d, o))
            if o not in BASES or not back:
                continue
            for out, a in go.items():
                start = date.fromisoformat(out)
                choices = [(back[k], k) for k in ((start+timedelta(days=n)).isoformat() for n in range(3, 22)) if k in back]
                if choices:
                    b, ret = min(choices)
                    self.pool.add("combine", o, d, out, ret, a+b)

    def run(self):
        first = self.pool.day.replace(day=1)
        skip = 1 if self.pool.day.day > 20 else 0
        months = []
        for i in range(skip, skip+self.MONTHS):
            m = first.month-1+i
            months.append(f"{first.year+m//12:04}-{m%12+1:02}")
        with ThreadPoolExecutor(6) as workers:
            list(workers.map(self.read, [(o, None, m, False) for m in months for o in BASES]))
            # « Vers partout » renvoie peu de prix par mois. Compléter liaison par liaison,
            # deux mois par passage à tour de rôle : aller-retour, puis chaque aller simple.
            turn = int(self.pool.day.toordinal()*4 + datetime.now(timezone.utc).hour//6)
            pair = [months[(turn*2+i) % self.MONTHS] for i in range(2)]
            served = {route("CMN", d)[4:] for d in AEROPORTS}
            known = sorted((k for k, v in self.pool.history.items()
                            if len(v) >= 7 and k[:3] in BASES and k[4:] in served),
                           key=lambda k: min(v[1] for v in self.pool.history[k].values()))
            tasks = [t for k in known for m in pair for t in ((k[:3], k[4:], m, False), (k[:3], k[4:], m, True), (k[4:], k[:3], m, True))]
            list(workers.map(self.read, tasks))
        self.combine()
        if self.errors:
            self.pool.sources["erreurs_cache"] = self.errors
        print("Radar sans appel Ignav ·", self.calls, "lectures ·", self.errors, "erreurs ·",
              len(self.pool.quotes), "trajets datés ·", len(self.pool.updates()), "liaisons relevées")


def gather(day, history, fx):
    pool = Signals(day, history)
    if os.getenv("TP_TOKEN") and fx:
        Radar(pool, fx[0]).run()
    return pool


def fallback(api, pool, seq, calls):
    """Secours si le cache ne répond pas : calendriers Ignav à tour de rôle."""
    count = min(7, max(1, calls//6))
    axes = [PRIORITES[seq % 4]]
    if count == 2:
        axes.append(["CMN-MAD","RAK-ORY","TNG-BCN","RBA-MAD","FEZ-BVA","AGA-BGY","NDR-CRL","OUD-ORY"][seq % 8])
    for i in range(len(PRIORITES)):
        axis = PRIORITES[(seq*5+i+4) % len(PRIORITES)]
        if axis not in axes:
            axes.append(axis)
        if len(axes) >= count:
            break
    for i, axis in enumerate(axes[:count]):
        phase = (seq//4 if i == 0 else seq+i)
        first = pool.day + timedelta(days=4 + 31*((phase//4) % 6))
        calendar(api, pool, *axis.split("-"), first, [7, 3, 4, 10][phase % 4])


def scan(grant, history, fx, api, now, pool=None):
    """Le cache dit quelle liaison regarder, le calendrier quelle date, le lien confirme le prix."""
    day = datetime.fromtimestamp(now, timezone.utc).date()
    prix.REJETS.clear()
    pool = pool or Signals(day, history)
    if not pool.quotes:
        fallback(api, pool, grant["seq"]-1, grant["calls"])
    ranked = pool.ranked(grant["seq"])
    alerts = pool.alerts
    shown = grant.get("prices") or {}
    active = [tuple(x) for x in grant.get("active", []) if x[0] in BASES and x[1] in AEROPORTS
              and date.fromisoformat(x[2]) >= day+timedelta(days=2)]
    known = {route(*p[:2]) for p in active}
    fresh = [p for p in ranked if route(*p[:2]) not in known]
    answers, checked, tally = {}, [], Counter()

    def check(pair, target):
        """Contrôle complet d'une date. Vrai si une offre est retenue."""
        before = sum(api.errors.values())
        base = usual(history, pair, day)
        limit = ceiling(base, pair) or 2000
        item = compare(api, pair, int(time.time()), fx, cap=limit, target=target,
                       allow_undated=grant.get("mode") == "apercu" and grant.get("dated_preview",False))
        if item and item["mad"] > limit:
            item = None
        if not item and (sum(api.errors.values()) != before or api.remaining < 1):
            # Une panne ou une recherche incomplète ne prouve pas la disparition du vol.
            tally["incomplet"] += 1
            return False
        checked.append(pair)
        if item:
            item.update(evaluate(history, pair, item["mad"], day))
            if not item["dated"]:
                item.update(deal=False,record=False)
            answers[pair] = item
        return bool(item)

    def explore(pair):
        """Deux dates au plus pour une liaison."""
        signal, source = pool.quotes[pair]
        if source == "calendrier":
            dates = [(signal, pair)]
        else:
            out, back = (date.fromisoformat(x) for x in pair[2:])
            start = max(day+timedelta(days=4), out-timedelta(days=15))
            dates = calendar(api, pool, *pair[:2], start, (back-out).days)
            tally["liaison_lue"] += 1
        limit = ceiling(usual(history, pair, day), pair)
        dates = [row for row in dates if row[0] <= limit][:2]
        tally["liaison_retenue"] += bool(dates)
        for mad, choice in dates:
            if api.remaining < 2:
                return
            tally["date_testee"] += 1
            if check(choice, mad):
                tally["date_confirmee"] += answers[choice]["mad"] <= 1.1*mad
                return

    # Recontrôler d'abord une offre en fin de vie puis alterner nouveauté et ancien tarif.
    for n in range(max(len(fresh), len(active))):
        if n < len(active) and api.remaining >= 2:
            check(active[n], shown.get("_".join(active[n])))
        if n < len(fresh) and api.remaining >= 3:
            explore(fresh[n])
        if api.remaining < 2:
            break
    return dict(offers=list(answers.values()), checked=checked, history=pool.updates(),
                stats=dict(sources=dict(pool.sources), calls=dict(api.stats), errors=dict(api.errors),
                           candidates=len(ranked), anomalies=alerts, currency="MA+FR" if fx else "MA",
                           confirmation=dict(tally), rejets={k:v for k,v in prix.REJETS.items() if v}))


def summary(text):
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)


def diagnostic():
    """Contrôle sans fournisseur de vols, sans réservation, sans collecte d'IP externe."""
    root = wp_root()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print("Diagnostic RSB 6.1.0 ·",now, "· Python", sys.version.split()[0])
    rows = ["## Diagnostic RSB · "+now+"\n\n"]
    public = None
    try:
        public, meta = fetch_json(root+f"/wp-json/rsb/v6/vols?t={int(time.time())}", timeout=(7, 15), log=print)
        if type(public.get("live")) is not bool or not isinstance(public.get("offers"), list):
            public = None
            raise Failure("forme JSON incorrecte")
        text = f"GET /vols · HTTP {meta['status']} en {meta['elapsed']:.1f} s"
        print(text)
        rows.append("- "+text+"\n")
    except Failure as e:
        print("GET /vols indisponible —", e)
        rows.append("- GET /vols en échec. Voir le journal.\n")
    try:
        status = wordpress("status", {})
    except Failure as e:
        category = getattr(e.__cause__, "category", "configuration ou format")
        summary("".join(rows)+f"- POST /status en échec ({category}). Aucune réservation.\n")
        raise
    version = status.get("version", "")
    version = version if isinstance(version,str) and re.fullmatch(r"\d+\.\d+\.\d+",version) else "antérieure à 6.0.3"
    print("Connexion V6 réussie. Extension",version,"· Public =",status["live"],"· Prêt =",status["ready"],
          "· Solde V6 du jour =",status["today"],"· du mois =",status["month"])
    rows += [f"- POST /status réussi · extension {version}\n",
             f"- Soldes applicatifs du jour et du mois · {status['today']} / {status['month']}\n"]
    if not public or status["live"] != public["live"]:
        summary("".join(rows)+"- Contrôler le flux public et le cache avant le prochain aperçu.\n")
        raise Failure("Flux public inaccessible ou incohérent avec /status. Vérifier le cache et le connecteur.")
    if status.get("first_preview") is True:
        print("Aperçu exceptionnel actif. Vérifier le solde réel Ignav avant toute confirmation.")
        rows.append("- Aperçu exceptionnel actif pour cette journée UTC. Aucun appel SerpApi prévu.\n")
    if not status.get("receipts"):
        print("Mettez à jour le connecteur WordPress pour les modes payants.")
        rows.append("- Extension à mettre à jour avant un mode payant.\n")
    elif not status["ready"] or min(status["today"],status["month"]) < 3 or status.get("busy"):
        rows.append("- Connexion opérationnelle. Réservation indisponible, vérifier Outils → RSB V6.\n")
        print("Réservation indisponible. Contrôler les compteurs ou le lot en cours dans WordPress.")
    else:
        rows.append("- Connexion et compteurs disponibles. Aucun fournisseur tarifaire interrogé.\n")
    summary("".join(rows))
    return status


def submit_batch(batch, grant):
    """Une seule transmission du lot. Un accusé perdu se vérifie par lecture."""
    receipt = uuid.uuid4().hex
    try:
        ack = wordpress("submit", dict(batch, token=grant["token"], receipt=receipt))
        if os.getenv("RSB_REQUIRE_603") == "1" and ack.get("receipt") != receipt:
            raise Failure("Reçu du lot non concordant. Vérifier le dernier lot dans WordPress sans relancer.")
        return ack
    except Failure as failure:
        err = failure.__cause__
        if not (isinstance(err, NetError) and err.sent and
                (err.category in ("read_timeout", "reset", "not_json", "bad_shape") or err.status in (502,503,504))):
            raise
        try:
            ack = wordpress("status", {}).get("ack", {})
        except Failure:
            raise failure
        if not isinstance(ack, dict) or ack.get("receipt") != receipt:
            raise failure
        print("Lot reçu par WordPress. Confirmation retrouvée sans renvoi.")
        return ack


def report_batch(batch, outcome, mode):
    rejected = int(outcome.get("rejected", 0))
    count = int(outcome.get("confirmed", len(batch["offers"])-rejected))
    print(mode, "· Offres acceptées dans ce lot",count,"· Actives",outcome["active"],
          "· Contrôles",len(batch["checked"]),"· Écartées par WordPress",rejected)
    rows = [f"## RSB V6 · {mode}\n\n{count} offres acceptées, {rejected} écartées par WordPress, "
            f"{outcome['active']} actives au total.\n\n"]
    ids = outcome.get("accepted_ids", [])
    if count and mode == "apercu":
        dated = sum(1 for v in batch["offers"] if v.get("dated")
                    and "_".join(v[k] for k in ("o","d","out","back")) in ids)
        rows.append(f"{dated} offre(s) datée(s) dans ce lot. Voir Outils → RSB V6 → Ouvrir mon aperçu privé.\n")
    elif count:
        rows.append("| Trajet | Aller | Retour | MAD | Marché | Achats | Relevé daté |\n|---|---|---|---:|---|---:|---|\n")
        for v in batch["offers"]:
            key = "_".join(v[k] for k in ("o","d","out","back"))
            if (ids or rejected) and key not in ids:
                continue
            dated = "oui" if v.get("dated") else "non, privé"
            rows.append(f"|{v['o']} → {v['d']}|{v['out']}|{v['back']}|{v['mad']}|{v['market']}|{len(v['groups'])}|{dated}|\n")
    for key in ("calls","confirmation","errors","rejets"):
        stats = batch["stats"].get(key,{})
        if stats:
            rows.append("\n"+key+" · "+", ".join(f"{k} {n}" for k,n in sorted(stats.items()))+"\n")
    summary("".join(rows))
    if count <= 0 or not batch["offers"]:
        raise Failure("Aucun tarif accepté dans ce lot. Consulter les erreurs et rejets avant un nouvel essai.")


# GitHub retarde ou saute des passages planifiés. Le workflow essaie donc souvent, et le
# robot ne cherche que si le dernier relevé public a au moins 5 h 40 (offres valables 8 h).
INTERVALLE = 20400


def too_soon(status):
    """Passage planifié inutile : relevé récent, lot en cours ou quota du jour épuisé."""
    if os.getenv("GITHUB_EVENT_NAME") != "schedule":
        return ""
    if status.get("busy"):
        return "un lot est déjà en cours"
    if min(status["today"], status["month"]) < 6:
        return "quota Ignav épuisé pour cette période"
    public, _ = fetch_json(wp_root()+f"/wp-json/rsb/v6/vols?t={int(time.time())}", timeout=(10, 20), log=print, retries=2)
    seen = [f["observed"] for f in public.get("offers", []) if type(f.get("observed")) is int]
    age = time.time()-max(seen, default=0)
    return f"dernier relevé il y a {age/3600:.1f} h" if age < INTERVALLE else ""


def main(mode):
    if mode not in ("connexion", "diagnostic") + PAID:
        raise Failure("Mode non autorisé")
    if mode == "diagnostic":
        diagnostic()
        return
    status = wordpress("status", {})
    print("Connexion V6 réussie. Public =", status["live"], "• Solde V6 du jour =", status["today"],
          "• Solde V6 du mois =", status["month"])
    if mode == "connexion":
        return
    # Seul le workflow unifié transmet la confirmation. Un ancien cron ne peut pas suffire.
    if os.getenv("RSB_CONFIRM") != mode:
        raise Failure("Mode payant non confirmé : lancer le workflow avec la confirmation "
                      f"{mode.upper()} (variable RSB_CONFIRM={mode}).")
    if os.getenv("RSB_REQUIRE_603") == "1" and not status.get("receipts"):
        raise Failure("Installer le connecteur WordPress 6.0.3 avant la recherche. Aucune réservation.")
    secret("IGNAV_API_KEY")
    if mode == "production" and not status["live"]:
        raise Failure("Activer la vitrine dans WordPress avant le mode production.")
    reason = too_soon(status)
    if reason:
        print("Aucune recherche, aucun appel Ignav :", reason+".")
        summary("## RSB V6\n\nAucune recherche, "+reason+".\n")
        return
    if status.get("busy"):
        raise Failure("Un lot est encore réservé dans WordPress. Vérifier Outils → RSB V6.")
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
    if not fx:
        print("Taux EUR/MAD récent indisponible. France et cache EUR ignorés.")
    day = datetime.fromtimestamp(now,timezone.utc).date()
    # Le relevé large passe avant la réservation : il n'entame ni le quota ni le délai du lot.
    pool = gather(day, hist, fx)
    grant = wordpress("reserve", {"mode": mode, "serp": False})
    if (type(grant.get("calls")) is not int
        or not 3 <= grant["calls"] <= min(status["today"], status["month"], 12 if mode=="apercu" else 38)
        or grant.get("serp") is not False
        or not isinstance(grant.get("token"),str) or not grant["token"]
        or not isinstance(grant.get("deadline"),(int,float)) or grant["deadline"] <= time.time()
        or type(grant.get("seq")) is not int or grant["seq"] < 1):
        raise Failure("Réservation incohérente. Aucun fournisseur tarifaire interrogé. Vérifier les compteurs WordPress.")
    print("Réservation Ignav", grant["calls"])
    grant.update(mode=mode, dated_preview=status.get("receipts") is True)
    # Même source que la V5 : les relevés WordPress prolongent l'historique du dépôt.
    for key, vals in (grant.get("history") or {}).items():
        hist.setdefault(key, {}).update(vals)
    batch = scan(grant, hist, fx, Budget(grant), max(now, int(time.time())), pool)
    if status.get("wide_history") is not True:
        batch["history"] = {}
    print(json.dumps(batch["stats"], ensure_ascii=False))
    # Le rapport technique ne conserve ni le jeton, ni les liens de réservation.
    keep = os.getenv("RUNNER_TEMP")
    if keep:
        try:
            redacted = dict(stats=batch["stats"], checked=len(batch["checked"]), offers=len(batch["offers"]))
            Path(keep, "rsb-v6-lot.json").write_text(json.dumps(redacted,ensure_ascii=False),encoding="utf-8")
        except OSError:
            print("Rapport local indisponible.")
    outcome = submit_batch(batch, grant)
    if os.getenv("RSB_REQUIRE_603") == "1":
        ids = outcome.get("accepted_ids")
        sent = {"_".join(v[k] for k in ("o","d","out","back")) for v in batch["offers"]}
        if (not isinstance(ids,list) or not all(isinstance(i,str) for i in ids)
                or len(set(ids)) != len(ids) or not set(ids) <= sent
                or outcome.get("confirmed") != len(ids)
                or outcome.get("rejected") != len(batch["offers"])-len(ids)
                or type(outcome.get("active")) is not int or outcome["active"] < len(ids)):
            raise Failure("Bilan WordPress incohérent. Vérifier le dernier lot sans nouvelle réservation.")
    report_batch(batch, outcome, mode)


if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv) == 2 else "")
    except Failure as e:
        print("Arrêt contrôlé —", e)
        sys.exit(1)
    except Exception as e:
        # Type et emplacement seulement : un message brut pourrait contenir une URL avec clé.
        where = traceback.extract_tb(e.__traceback__)[-1]
        print("Arrêt technique —", type(e).__name__, f"{Path(where.filename).name}:{where.lineno}")
        sys.exit(1)
