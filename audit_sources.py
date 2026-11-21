"""
Audit des sources de prix — RSB
================================
Question : la source gratuite (cache Travelpayouts) voit-elle vraiment les
prix les plus bas au départ du Maroc ?

Pour chaque route testée, le script compare automatiquement :

  1. GOOGLE FLIGHTS (via SerpApi, calendrier) — le prix A/R 7 jours le plus
     bas sur les ~60 prochains jours, et la date correspondante.
     Optionnel : clé SERPAPI_KEY (offre gratuite : 250 recherches/mois).
  2. CACHE TRAVELPAYOUTS (ce que voit le robot aujourd'hui)
     - le prix le plus bas sur la même fenêtre ;
     - le prix pour EXACTEMENT la même date (souvent vide = trou du cache).
  3. IGNAV EN DIRECT, sur la même date, dans plusieurs pays de vente
     (France, Maroc, Espagne…) : le même vol peut coûter moins cher selon
     le pays où on l'achète.

Résultat : audit_sources.csv + un résumé qui dit quelle source trouve les
prix les plus bas, et à quel point le cache se trompe.

Coût d'un audit de 20 routes : ~20 recherches SerpApi (gratuites),
~60 requêtes Ignav (~0,12 $), Travelpayouts gratuit.

Lancement : python audit_sources.py
(ou GitHub Actions → Run workflow → mode = audit)
"""

import csv
import datetime as dt
import os
import statistics
import sys
import time

import requests

TP_TOKEN = os.environ.get("TP_TOKEN", "")
IGNAV_API_KEY = os.environ.get("IGNAV_API_KEY", "")
SERPAPI_KEY = os.environ.get("SERPAPI_KEY", "")

# Routes testées : grands axes + low-cost + aéroports secondaires
ROUTES = [
    ("CMN", "ORY"), ("CMN", "BCN"), ("CMN", "MAD"), ("CMN", "IST"),
    ("CMN", "LIS"), ("CMN", "BRU"), ("CMN", "FCO"), ("CMN", "DXB"),
    ("RAK", "ORY"), ("RAK", "BVA"), ("RAK", "STN"), ("RAK", "MAD"),
    ("RAK", "BGY"), ("RAK", "CRL"), ("AGA", "ORY"), ("TNG", "BCN"),
    ("TNG", "AGP"), ("FEZ", "BVA"), ("NDR", "EIN"), ("RBA", "ORY"),
]
DUREE = 7                    # séjour comparé (jours)
FENETRE_JOURS = 60           # fenêtre de recherche
MARCHES_IGNAV = ["FR", "MA", "ES"]
TP_MARCHE = os.environ.get("TP_MARCHE", "")

TAUX = {"MAD": 1.0, "EUR": 10.8, "USD": 10.0, "GBP": 12.6}
FICHIER = "audit_sources.csv"


def mad(montant, devise):
    try:
        return round(float(montant) * TAUX.get((devise or "EUR").upper(), 10.8))
    except (TypeError, ValueError):
        return None


# ---------------- Google Flights (SerpApi) ----------------
def google_calendrier(o, d, debut, fin):
    """Retourne (date_aller, prix_MAD) le moins cher pour un A/R de DUREE jours."""
    if not SERPAPI_KEY:
        return None, None
    try:
        r = requests.get("https://serpapi.com/search", params={
            "engine": "google_flights_calendar",
            "departure_id": o, "arrival_id": d,
            "date_range_start": debut, "date_range_end": fin,
            "type": 1, "round_trip_days": DUREE,
            "currency": "EUR", "gl": "ma", "hl": "fr",
            "api_key": SERPAPI_KEY,
        }, timeout=60)
        prix = (r.json() or {}).get("prices") or []
    except (requests.RequestException, ValueError):
        return None, None
    prix = [p for p in prix if p.get("price")]
    if not prix:
        return None, None
    m = min(prix, key=lambda p: p["price"])
    return m.get("outbound_date"), mad(m["price"], "EUR")


# ---------------- Travelpayouts (cache) ----------------
def tp(chemin, params):
    params = dict(params, currency="eur", token=TP_TOKEN)
    if TP_MARCHE:
        params["market"] = TP_MARCHE
    try:
        r = requests.get("https://api.travelpayouts.com" + chemin,
                         headers={"x-access-token": TP_TOKEN}, params=params,
                         timeout=30)
        time.sleep(0.3)
        if r.status_code != 200:
            return None
        return (r.json() or {}).get("data")
    except (requests.RequestException, ValueError):
        return None


def tp_min_fenetre(o, d, debut, fin):
    """Prix A/R le plus bas du cache sur la fenêtre (séjour 3 à 21 jours)."""
    meilleur = None
    mois, j = [], dt.date.fromisoformat(debut).replace(day=1)
    while j.isoformat()[:7] <= fin[:7]:
        mois.append(j.isoformat()[:7])
        j = (j + dt.timedelta(days=32)).replace(day=1)
    for m in mois:
        data = tp("/v1/prices/calendar", {
            "origin": o, "destination": d, "depart_date": m,
            "return_date": m, "calendar_type": "departure_date"}) or {}
        for jour, info in (data.items() if isinstance(data, dict) else []):
            if not (debut <= jour[:10] <= fin) or not info.get("return_at"):
                continue
            n = (dt.date.fromisoformat(info["return_at"][:10])
                 - dt.date.fromisoformat(jour[:10])).days
            if 3 <= n <= 21:
                p = mad(info.get("price"), "EUR")
                if p and (meilleur is None or p < meilleur):
                    meilleur = p
    return meilleur


def tp_date_exacte(o, d, aller, retour):
    data = tp("/aviasales/v3/prices_for_dates", {
        "origin": o, "destination": d, "departure_at": aller,
        "return_at": retour, "one_way": "false", "sorting": "price",
        "limit": 5})
    if not isinstance(data, list) or not data:
        return None
    return min(filter(None, (mad(x.get("price"), "EUR") for x in data)),
               default=None)


# ---------------- Ignav (temps réel) ----------------
def ignav(o, d, aller, retour, marche):
    if not IGNAV_API_KEY:
        return None, ""
    try:
        r = requests.post("https://ignav.com/api/fares/round-trip",
                          headers={"X-Api-Key": IGNAV_API_KEY},
                          json={"origin": o, "destination": d,
                                "departure_date": aller, "return_date": retour,
                                "adults": 1, "market": marche}, timeout=60)
        if r.status_code != 200:
            return None, f"HTTP {r.status_code}"
        itis = (r.json() or {}).get("itineraries") or []
    except (requests.RequestException, ValueError) as e:
        return None, str(e)[:40]
    meilleur, comp = None, ""
    for it in itis:
        p = mad((it.get("price") or {}).get("amount"),
                (it.get("price") or {}).get("currency"))
        if p and (meilleur is None or p < meilleur):
            meilleur = p
            try:
                comp = it["outbound"]["segments"][0].get("marketing_carrier_code", "")
            except (KeyError, IndexError, TypeError):
                comp = ""
    return meilleur, comp


# ---------------- Audit ----------------
def ecart(a, b):
    """Écart en % de a par rapport à b (positif = a plus cher)."""
    if a is None or b is None or b == 0:
        return None
    return round((a - b) / b * 100)


def main():
    if not TP_TOKEN:
        sys.exit("TP_TOKEN manquant.")
    if not SERPAPI_KEY:
        print("ℹ Pas de SERPAPI_KEY : la date testée sera la moins chère du "
              "cache (comparaison cache ↔ Ignav uniquement).\n")
    auj = dt.date.today()
    debut = (auj + dt.timedelta(days=14)).isoformat()
    fin = (auj + dt.timedelta(days=14 + FENETRE_JOURS)).isoformat()
    lignes = []
    print(f"Audit {len(ROUTES)} routes — A/R {DUREE} jours, départs entre "
          f"{debut} et {fin}\n")
    for o, d in ROUTES:
        date_g, prix_g = google_calendrier(o, d, debut, fin)
        tp_min = tp_min_fenetre(o, d, debut, fin)
        aller = date_g
        if not aller:
            # sans Google : on prend la date la moins chère du cache à 7 jours
            data = tp("/aviasales/v3/grouped_prices", {
                "origin": o, "destination": d, "departure_at": debut[:7],
                "min_trip_duration": DUREE, "max_trip_duration": DUREE,
                "return_at": fin[:7]}) or {}
            if isinstance(data, dict) and data:
                aller = min(data, key=lambda k: data[k].get("price") or 1e9)[:10]
        if not aller:
            print(f"{o}-{d} : aucune donnée exploitable")
            lignes.append({"route": f"{o}-{d}"})
            continue
        retour = (dt.date.fromisoformat(aller) + dt.timedelta(days=DUREE)).isoformat()
        tp_exact = tp_date_exacte(o, d, aller, retour)
        live = {}
        for m in MARCHES_IGNAV:
            live[m] = ignav(o, d, aller, retour, m)
        prix_live = {m: v[0] for m, v in live.items() if v[0]}
        meilleur_marche = min(prix_live, key=prix_live.get) if prix_live else ""
        ligne = {
            "route": f"{o}-{d}", "aller": aller, "retour": retour,
            "google_min_fenetre": prix_g, "cache_min_fenetre": tp_min,
            "cache_meme_date": tp_exact,
            **{f"ignav_{m}": live[m][0] for m in MARCHES_IGNAV},
            "compagnie_live": live.get(meilleur_marche, (None, ""))[1]
                              if meilleur_marche else "",
            "meilleur_pays_vente": meilleur_marche,
            "ecart_cache_vs_google_%": ecart(tp_min, prix_g),
            "ecart_cache_date_vs_live_%": ecart(
                tp_exact, prix_live.get(meilleur_marche)),
        }
        lignes.append(ligne)
        print(f"{o}-{d} {aller} : Google {prix_g or '-'} · cache fenêtre "
              f"{tp_min or '-'} · cache même date {tp_exact or '-'} · live "
              + " / ".join(f"{m} {prix_live.get(m, '-')}" for m in MARCHES_IGNAV))

    champs = sorted({k for l in lignes for k in l}, key=lambda k: (k != "route", k))
    with open(FICHIER, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=champs, delimiter=";")
        w.writeheader()
        w.writerows(lignes)

    # -------- Résumé --------
    print("\n================ RÉSUMÉ ================")
    n = len(ROUTES)
    trous = sum(1 for l in lignes if l.get("aller") and l.get("cache_meme_date") is None)
    print(f"Cache vide pour la date la moins chère : {trous}/{n} routes "
          "(= deals que le robot ne peut pas voir)")
    e1 = [l["ecart_cache_vs_google_%"] for l in lignes
          if l.get("ecart_cache_vs_google_%") is not None]
    if e1:
        plus_cher = sum(1 for e in e1 if e > 10)
        print(f"Prix le plus bas du cache vs Google : écart médian "
              f"{statistics.median(e1):+}% ; cache plus cher de >10 % sur "
              f"{plus_cher}/{len(e1)} routes")
    e2 = [l["ecart_cache_date_vs_live_%"] for l in lignes
          if l.get("ecart_cache_date_vs_live_%") is not None]
    if e2:
        print(f"Prix du cache vs prix réel (même date) : écart médian "
              f"{statistics.median(e2):+}%")
    pays = [l.get("meilleur_pays_vente") for l in lignes if l.get("meilleur_pays_vente")]
    if pays:
        print("Pays de vente le moins cher : "
              + ", ".join(f"{m} {pays.count(m)}×" for m in MARCHES_IGNAV))
    print(f"\nDétail complet : {FICHIER}")
    print("\nLecture :")
    print("- beaucoup de trous ou un cache nettement plus cher que Google → la "
          "source gratuite rate les vrais prix bas : il faut détecter avec "
          "Google Flights ou Ignav.")
    print("- un pays de vente souvent gagnant → l'utiliser pour les "
          "vérifications et les liens de réservation.")


if __name__ == "__main__":
    main()
