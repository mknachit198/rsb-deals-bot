"""
Détecteur de deals de vols au départ du Maroc — v5.5 « CHASSEUR »
================================================================
Le gain vient de la MÉTHODE DE RECHERCHE, pas des filtres.

  1. RADAR GRATUIT « N'IMPORTE OÙ » (Travelpayouts)
     Pour chaque aéroport marocain et chaque mois : tous les billets les
     moins chers vers PARTOUT (aller simple, retour vers le Maroc,
     aller-retour). Pas de liste de destinations figée.

  2. GOOGLE FLIGHTS (SerpApi, offre gratuite)
     Calendrier des prix sur une quinzaine d'axes clés, à tour de rôle,
     là où le radar gratuit risque d'être aveugle.

  3. ASSEMBLAGE DES COMBINAISONS (gratuit, dans le robot)
     - aller-retour classique ;
     - 2 billets (aller et retour de compagnies différentes) ;
     - retour vers un autre aéroport marocain de la même région ;
     - escale fabriquée via un hub (2 billets, même aéroport, 4 h mini).

  4. FOUILLE EN DIRECT (Ignav, payant, budget plafonné)
     Seulement sur les meilleures pistes : confirmation trajet par trajet,
     date suivante si la première a disparu, comparaison des pays de
     vente, liens de réservation. Plus une petite « chasse » sur les axes
     clés où aucune source gratuite n'a de prix.

  5. CLASSEMENT
     Prix comparé au prix habituel appris (historique 90 jours) + grille
     de prix indicative par zone (bonus, jamais bloquante).

Modes :
  python detecteur_deals.py                 scan normal
  python detecteur_deals.py --simulation    ne publie rien, ne dépense rien
  python detecteur_deals.py --diagnostic    teste ce que renvoient les API

⚠️ Informations visa indicatives — vérifiez les sources officielles.
Prérequis : pip install requests
"""

import base64
import datetime as dt
import json
import math
import os
import random
import re
import statistics
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import requests

# ==========================================================
# CLÉS (en production : secrets GitHub)
# ==========================================================
TP_TOKEN = os.environ.get("TP_TOKEN", "")
TP_MARKER = os.environ.get("TP_MARKER", "")          # identifiant partenaire (option)
IGNAV_API_KEY = os.environ.get("IGNAV_API_KEY", "")
IGNAV_BASE = "https://ignav.com"
SERPAPI_KEY = os.environ.get("SERPAPI_KEY", "")

WP_URL = "https://rsb.ma"
WP_USER = os.environ.get("WP_USER", "admin")
WP_APP_PASSWORD = os.environ.get("WP_APP_PASSWORD", "")
PUBLIER_SUR_WP = True

PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")              # canal public
TELEGRAM_ADMIN_CHAT_ID = os.environ.get("TELEGRAM_ADMIN_CHAT_ID", "")  # vous seul
TELEGRAM_ACTIF = True
TEXTE_A_PARTAGER = True        # texte prêt à coller dans WhatsApp (dans le log)

ARTICLE_HEBDO = True
JOUR_ARTICLE = 0               # 0 = lundi
ENREGISTRER_HISTORIQUE = True
ALLER_RETOUR = True            # la v5 publie des deals aller-retour

# ==========================================================
# DÉPARTS ET RÉGIONS
# Le retour peut se faire vers n'importe quel aéroport de la même région.
# ==========================================================
DEPARTS_ACTIFS = ["CMN", "RAK", "RBA", "TNG", "AGA", "FEZ", "OUD", "NDR"]
REGIONS = {
    "Nord": ["TNG", "TTU", "NDR", "OUD", "FEZ"],
    "Centre": ["CMN", "RBA"],
    "Sud": ["RAK", "AGA", "ESU"],
}
RETOUR_AUTRE_AEROPORT = True

# Aéroports et villes du Maroc : jamais des destinations (pas de vol intérieur)
MAROC = {"CMN", "CAS", "RBA", "RAK", "TNG", "AGA", "FEZ", "OUD", "NDR",
         "TTU", "ESU", "EUN", "VIL", "ERH", "OZZ", "AHU", "GLN", "BEM",
         "SMW", "TTA", "UAR", "MEK"}

# ==========================================================
# ESCALE FABRIQUÉE
# ==========================================================
ESCALE_FABRIQUEE = True
HUBS = ["IST", "MAD", "BCN", "PAR", "LIS", "BRU", "MIL"]   # codes ville
ESCALE_MIN_H = 4               # correspondance minimale (heures)
ESCALE_MAX_H = 20              # correspondance maximale (heures)
# Pénalités de comparaison : une option complexe n'est retenue que si elle
# bat l'aller-retour classique d'au moins ce pourcentage.
PENALITE = {"AR": 0.0, "2B": 0.03, "OJ": 0.03, "HUB": 0.20}

# ==========================================================
# RADAR
# ==========================================================
MOIS_A_SCANNER = 6
SEJOUR_MIN = 3
SEJOUR_MAX = 21
MAX_ESCALES_PAR_BILLET = 1
TP_DEVISE = "eur"
TP_MARCHE = ""                 # "" = automatique (voir --diagnostic)
REQUETES_PAR_SECONDE = 4
TRAVAILLEURS = 6
MAX_TP_REQUETES = 4000
BUDGET_TEMPS_RADAR = 12 * 60   # secondes max pour le radar gratuit (le workflow
                               # coupe à 20 min) : au-delà, la suite au scan suivant
SAUTER_MOIS_EN_COURS_APRES = 20  # après le 20, le mois en cours est ignoré
                                 # (dernière minute = rarement des deals)
# Les allers simples se cherchent route par route (la recherche « n'importe
# où » n'en renvoie qu'un par jour). Destinations : les moins chères trouvées
# en aller-retour + cette liste de villes clés (codes ville).
TOP_DESTS_PAR_DEPART = 20
DESTS_CLES = ["IST", "PAR", "MAD", "BCN", "JED", "LON", "MIL", "BRU", "LIS",
              "AMS", "ROM", "DXB", "CAI", "TUN", "DOH", "AGP", "MRS", "LYS",
              "SVQ", "VLC", "BER", "FRA", "VCE", "NAP", "MED", "AUH"]
MOIS_ALLERS_SIMPLES_PAR_SCAN = 3   # mois couverts par scan, à tour de rôle
# L'escale fabriquée ne sert que vers les destinations hors d'Europe
EUROPE_CC = {"AT", "BE", "BG", "CH", "CZ", "DE", "DK", "EE", "ES", "FI", "FR",
             "GR", "HR", "HU", "IE", "IS", "IT", "LI", "LT", "LU", "LV", "MT",
             "NL", "NO", "PL", "PT", "RO", "SE", "SI", "SK", "GB", "CY", "AL",
             "BA", "ME", "MK", "RS"}

# Google Flights via SerpApi : axes clés, interrogés à tour de rôle
AXES_CLES = [
    ("CMN", "JED"), ("CMN", "IST"), ("CMN", "ORY"), ("RAK", "ORY"),
    ("CMN", "MAD"), ("CMN", "BCN"), ("TNG", "BCN"), ("RAK", "STN"),
    ("CMN", "DXB"), ("CMN", "CAI"), ("CMN", "TUN"), ("CMN", "DOH"),
    ("RAK", "BVA"), ("AGA", "ORY"), ("FEZ", "BVA"),
]
BUDGET_SERPAPI_MOIS = 240      # offre gratuite : 250 recherches/mois
SERPAPI_DUREE = 7              # séjour du calendrier Google (jours)

# ==========================================================
# SÉLECTION
# ==========================================================
SEUIL_REDUCTION = 0.40         # deal si prix <= 60 % du prix habituel…
# … OU si prix sous la grille indicative de la zone (A/R, MAD)
GRILLE_ZONES = {
    "ES": 700, "PT": 700,
    "FR": 900, "IT": 900, "BE": 900, "NL": 900, "DE": 900, "CH": 900, "LU": 900,
    "TR": 1000,
    "AT": 1200, "CZ": 1200, "HU": 1200, "PL": 1200, "GR": 1200, "HR": 1200,
    "DK": 1200, "SE": 1200, "NO": 1200, "FI": 1200, "SK": 1200, "SI": 1200,
    "MT": 1200, "GB": 1200, "IE": 1200, "RO": 1200, "BG": 1200,
    "EG": 1500, "TN": 1500,
    "SA": 2000,
    "AE": 2500, "QA": 2500,
    "SN": 2500, "CI": 2500, "ML": 2500, "GN": 2500, "BF": 2500, "MR": 2500,
}
SEUIL_PRIX_FOU = 0.70          # « Prix fou » : 30 % sous la grille
MIN_JOURS_HISTO = 7
MIN_DATES_REF = 8
JOURS_HISTO = 90
MAX_DEALS_PAR_SCAN = 10
FICHIER_ETAT = "data/etat.json"

# ==========================================================
# IGNAV — budget
# ==========================================================
BUDGET_IGNAV_MOIS = 5000       # 2 $ / 1 000 requêtes  => 10 $ / mois
BUDGET_IGNAV_JOUR = 160
SCANS_PAR_JOUR = 3             # doit correspondre au cron du workflow
CHASSE_PAR_SCAN = 25           # requêtes réservées aux angles morts
MARCHES_IGNAV = ["MA", "FR"]   # pays de vente comparés (le 1er = principal)
DATES_A_VERIFIER = 3
ALERTE_BUDGET = 0.80           # alerte privée à 80 % du budget mensuel

TAUX_VERS_MAD = {"MAD": 1.0, "EUR": 10.8, "USD": 10.0, "GBP": 12.6,
                 "SAR": 2.7, "AED": 2.7, "TRY": 0.3, "RUB": 0.13}

# ==========================================================
# VISA (indicatif) — par code pays
# ==========================================================
SCHENGEN_CC = {"AT", "BE", "BG", "CH", "CZ", "DE", "DK", "EE", "ES", "FI",
               "FR", "GR", "HR", "HU", "IS", "IT", "LI", "LT", "LU", "LV",
               "MT", "NL", "NO", "PL", "PT", "RO", "SE", "SI", "SK"}
SANS_VISA_CC = {"TR", "TN", "SN", "CI", "ML", "QA", "MY", "ID", "HK", "BR"}

# ==========================================================
# MODES
# ==========================================================
MODE = os.environ.get("MODE", "").lower()
SIMULATION = "--simulation" in sys.argv or MODE == "simulation"
DIAGNOSTIC = "--diagnostic" in sys.argv or MODE == "diagnostic"

VILLES_DEPART = {
    "CMN": "Casablanca", "RAK": "Marrakech", "RBA": "Rabat",
    "TNG": "Tanger", "AGA": "Agadir", "FEZ": "Fès", "OUD": "Oujda",
    "NDR": "Nador", "TTU": "Tétouan", "ESU": "Essaouira",
    "EUN": "Laâyoune", "VIL": "Dakhla",
}
COMPAGNIES = {
    "AT": "Royal Air Maroc", "3O": "Air Arabia Maroc", "G9": "Air Arabia",
    "FR": "Ryanair", "RK": "Ryanair UK", "U2": "easyJet", "EJU": "easyJet",
    "TO": "Transavia France", "HV": "Transavia", "VY": "Vueling",
    "IB": "Iberia", "I2": "Iberia Express", "UX": "Air Europa",
    "AF": "Air France", "TP": "TAP Portugal", "LH": "Lufthansa",
    "SN": "Brussels Airlines", "KL": "KLM", "AZ": "ITA Airways",
    "TK": "Turkish Airlines", "PC": "Pegasus", "QR": "Qatar Airways",
    "EK": "Emirates", "EY": "Etihad", "MS": "EgyptAir", "SV": "Saudia",
    "TU": "Tunisair", "BA": "British Airways", "W6": "Wizz Air",
    "W4": "Wizz Air Malta", "LX": "Swiss", "HC": "Air Sénégal",
    "XY": "flynas", "F3": "flyadeal", "6E": "IndiGo",
}


# ==========================================================
# RÉFÉRENTIEL : noms de villes, pays, aéroports (fichiers gratuits)
# ==========================================================
REF = {"aeroports": {}, "villes": {}, "pays": {}}


def charger_referentiel():
    """Charge les fichiers de données publics de Travelpayouts (3 requêtes)."""
    base = "https://api.travelpayouts.com/data/fr/"
    for fichier, cle in (("airports.json", "aeroports"), ("cities.json", "villes"),
                         ("countries.json", "pays")):
        try:
            r = requests.get(base + fichier, timeout=60)
            if r.status_code == 200:
                for e in r.json() or []:
                    if isinstance(e, dict) and e.get("code"):
                        REF[cle][e["code"]] = e
        except (requests.RequestException, ValueError):
            pass
    print(f"  référentiel : {len(REF['aeroports'])} aéroports, "
          f"{len(REF['villes'])} villes")


def ville_de(code: str) -> str:
    """Code ville d'un aéroport (CDG -> PAR). Le code lui-même si inconnu."""
    a = REF["aeroports"].get(code)
    return (a or {}).get("city_code") or code


def pays_de(code: str) -> str:
    """Code pays d'un aéroport ou d'une ville ('' si inconnu)."""
    e = REF["aeroports"].get(code) or REF["villes"].get(code) or {}
    return e.get("country_code") or ""


def _nettoyer_nom(nom: str) -> str:
    """'Ville de Madrid' -> 'Madrid' (noms administratifs du référentiel)."""
    nom = re.sub(r"^(Ville|Cité|Municipalité|Métropole|Commune)\s+(de\s+|d['’]\s*)",
                 "", (nom or "").strip(), flags=re.I)
    return nom[:1].upper() + nom[1:] if nom else nom


def nom_ville(code: str) -> str:
    v = REF["villes"].get(ville_de(code)) or {}
    return _nettoyer_nom(v.get("name") or "") or VILLES_DEPART.get(code) or code


def nom_pays(code_pays: str) -> str:
    return (REF["pays"].get(code_pays) or {}).get("name") or code_pays


def est_marocain(code: str) -> bool:
    return code in MAROC or ville_de(code) in MAROC or pays_de(code) == "MA"


def categorie_visa(code_dest: str) -> str:
    cc = pays_de(code_dest)
    if cc in SCHENGEN_CC:
        return "Schengen (visa requis)"
    if cc in SANS_VISA_CC:
        return "Sans visa ou visa à l'arrivée (indicatif, à vérifier)"
    return "Visa : conditions à vérifier"


def alerte_escale(code_hub: str) -> str:
    """Escale fabriquée = 2 billets : il faut souvent entrer dans le pays."""
    cc = pays_de(code_hub)
    ville = nom_ville(code_hub)
    if cc in SCHENGEN_CC:
        return (f"Escale à {ville} avec 2 billets séparés : il faut en général "
                "récupérer ses bagages et entrer dans l'espace Schengen "
                "(visa Schengen nécessaire).")
    return (f"Escale à {ville} avec 2 billets séparés : vérifiez les "
            "conditions d'entrée du pays, vous devrez sans doute sortir de "
            "l'aéroport pour reprendre l'autre vol.")


def region_de(code: str) -> list:
    for aeroports in REGIONS.values():
        if code in aeroports:
            return aeroports if RETOUR_AUTRE_AEROPORT else [code]
    return [code]


def nom_compagnie(code) -> str:
    code = code or ""
    return COMPAGNIES.get(code, code)


# ==========================================================
# ÉTAT PERSISTANT (data/etat.json, commité par l'Action)
# ==========================================================
def charger_etat() -> dict:
    etat = {}
    try:
        with open(FICHIER_ETAT, encoding="utf-8") as f:
            etat = json.load(f)
    except (OSError, ValueError):
        pass
    if not isinstance(etat, dict):
        etat = {}
    for cle, defaut in (("histo", {}), ("ignav", {}), ("ignav_jour", {}),
                        ("serpapi", {}), ("serp_curseur", 0),
                        ("chasse_curseur", 0), ("marches_ko", []),
                        ("dernier_article", ""), ("alerte_budget", "")):
        etat.setdefault(cle, defaut)
    return etat


def sauver_etat(etat: dict):
    limite = (dt.date.today() - dt.timedelta(days=JOURS_HISTO + 30)).isoformat()
    for route in list(etat["histo"]):
        etat["histo"][route] = {j: v for j, v in etat["histo"][route].items()
                                if j >= limite}
        if not etat["histo"][route]:
            del etat["histo"][route]
    for cle in ("ignav", "serpapi"):
        etat[cle] = {m: etat[cle][m] for m in sorted(etat[cle])[-3:]}
    etat["ignav_jour"] = {j: etat["ignav_jour"][j]
                          for j in sorted(etat["ignav_jour"])[-10:]}
    try:
        dossier = os.path.dirname(FICHIER_ETAT)
        if dossier:
            os.makedirs(dossier, exist_ok=True)
        with open(FICHIER_ETAT, "w", encoding="utf-8") as f:
            json.dump(etat, f, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True)
    except OSError as e:
        print(f"  ⚠ impossible d'enregistrer {FICHIER_ETAT} : {e}")


# ==========================================================
# TRAVELPAYOUTS (gratuit)
# ==========================================================
compteur_tp = 0
_debut_radar = [None]
_verrou = threading.Lock()
_prochain_creneau = [0.0]


def _attendre_creneau():
    with _verrou:
        maintenant = time.monotonic()
        depart = max(maintenant, _prochain_creneau[0])
        _prochain_creneau[0] = depart + 1.0 / REQUETES_PAR_SECONDE
    attente = depart - time.monotonic()
    if attente > 0:
        time.sleep(attente)


def tp_get(chemin: str, params: dict, marche=None):
    """Appel à l'API de données Travelpayouts. Retourne `data` ou None."""
    global compteur_tp
    if compteur_tp >= MAX_TP_REQUETES:
        return None
    if _debut_radar[0] and time.monotonic() - _debut_radar[0] > BUDGET_TEMPS_RADAR:
        return None
    params = dict(params, currency=TP_DEVISE, token=TP_TOKEN)
    marche = TP_MARCHE if marche is None else marche
    if marche:
        params["market"] = marche
    for essai in range(2):
        _attendre_creneau()
        with _verrou:
            compteur_tp += 1
        try:
            r = requests.get("https://api.travelpayouts.com" + chemin,
                             headers={"x-access-token": TP_TOKEN,
                                      "Accept-Encoding": "gzip"},
                             params=params, timeout=40)
        except requests.RequestException:
            return None
        if r.status_code == 429 and essai == 0:
            try:
                pause = float(r.headers.get("X-Rate-Limit-Reset", 5))
            except ValueError:
                pause = 5.0
            time.sleep(min(max(pause, 1.0), 20.0))
            continue
        if r.status_code != 200:
            return None
        try:
            corps = r.json()
        except ValueError:
            return None
        if not isinstance(corps, dict) or not corps.get("success", True):
            return None
        return corps.get("data")
    return None


def prix_mad(montant, devise="EUR") -> int | None:
    try:
        v = float(montant)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return round(v * TAUX_VERS_MAD.get((devise or "EUR").upper(), 10.8))


def decalage_mois() -> int:
    """1 si le mois en cours doit être ignoré (fin de mois), sinon 0."""
    return 1 if dt.date.today().day > SAUTER_MOIS_EN_COURS_APRES else 0


def liste_mois(nb: int, decalage: int = 0) -> list:
    premier = dt.date.today().replace(day=1)
    mois = []
    for i in range(decalage, decalage + nb):
        m = premier.month + i
        annee = premier.year + (m - 1) // 12
        mois.append(f"{annee}-{((m - 1) % 12) + 1:02d}")
    return mois


def _heure(iso: str):
    """datetime à partir d'une date ISO avec heure, sinon None."""
    if not iso or len(iso) < 16:
        return None
    try:
        return dt.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None


# ----------------------------------------------------------
# Magasin de prix du scan
#   OW[(orig_aeroport, dest_aeroport)][date] = billet aller simple
#   RT[(orig_aeroport, dest_aeroport)][date] = aller-retour
# ----------------------------------------------------------
OW: dict = {}
RT: dict = {}


def _garder(magasin: dict, cle: tuple, jour: str, billet: dict):
    actuel = magasin.setdefault(cle, {}).get(jour)
    if actuel is None or billet["prix"] < actuel["prix"]:
        magasin[cle][jour] = billet


def ajouter_billet(info: dict, source: str, aller_retour: bool):
    """Normalise un billet Travelpayouts / Google / Ignav et le range."""
    o = info.get("origin_airport") or info.get("origin")
    d = info.get("destination_airport") or info.get("destination")
    depart = info.get("departure_at") or ""
    jour = depart[:10]
    prix = info.get("prix") or prix_mad(info.get("price"), info.get("currency")
                                        or TP_DEVISE)
    if not (o and d and len(jour) == 10 and prix):
        return
    if jour <= dt.date.today().isoformat():
        return
    escales = int(info.get("transfers") or 0)
    if escales > MAX_ESCALES_PAR_BILLET:
        return
    billet = {
        "o": o, "d": d, "jour": jour, "prix": prix,
        "escales": escales,
        "compagnie": info.get("compagnie") or nom_compagnie(info.get("airline")),
        "depart": depart,
        "duree": int(info.get("duration_to") or info.get("duration") or 0),
        "source": source,
        "lien": info.get("link") or "",
        "ignav_id": info.get("ignav_id") or "",
    }
    if aller_retour:
        retour = (info.get("return_at") or "")[:10]
        if len(retour) != 10:
            return
        try:
            n = (dt.date.fromisoformat(retour) - dt.date.fromisoformat(jour)).days
        except ValueError:
            return
        if not SEJOUR_MIN <= n <= SEJOUR_MAX:
            return
        if int(info.get("return_transfers") or 0) > MAX_ESCALES_PAR_BILLET:
            return
        billet["retour"] = retour
        billet["escales_retour"] = int(info.get("return_transfers") or 0)
        _garder(RT, (o, d), jour, billet)
    else:
        _garder(OW, (o, d), jour, billet)


def radar_requete(tache: tuple) -> int:
    """Une requête au cache. tache = (origine, destination, mois, aller_retour)
    origine ou destination peut être None (recherche « n'importe où »)."""
    o, d, mois, ar = tache
    params = {"departure_at": mois, "one_way": "false" if ar else "true",
              "sorting": "price", "unique": "false", "limit": 1000,
              "direct": "false"}
    if o:
        params["origin"] = o
    if d:
        params["destination"] = d
    data = tp_get("/aviasales/v3/prices_for_dates", params)
    if not isinstance(data, list):
        return 0
    n = 0
    with _verrou:
        for info in data:
            if isinstance(info, dict):
                ajouter_billet(info, "radar", ar)
                n += 1
    return n


def _lancer(taches: list) -> int:
    with ThreadPoolExecutor(max_workers=TRAVAILLEURS) as pool:
        return sum(pool.map(radar_requete, taches))


def destinations_decouvertes() -> dict:
    """{départ: [villes]} : les moins chères en aller-retour + villes clés."""
    par_depart = {}
    for (o, d), jours in RT.items():
        v = ville_de(d)
        if est_marocain(v):
            continue
        mini = min(b["prix"] for b in jours.values())
        actuel = par_depart.setdefault(o, {}).get(v)
        if actuel is None or mini < actuel:
            par_depart[o][v] = mini
    res = {}
    for x in DEPARTS_ACTIFS:
        tri = sorted(par_depart.get(x, {}), key=par_depart.get(x, {}).get)
        res[x] = list(dict.fromkeys(tri[:TOP_DESTS_PAR_DEPART] + DESTS_CLES))
    return res


def radar_gratuit(etat: dict) -> int:
    """1. Aller-retour « n'importe où » sur 6 mois : prix A/R + découverte
       des destinations.
    2. Allers simples route par route (aller, retours vers la région, hubs)
       sur 2 mois par scan, à tour de rôle."""
    _debut_radar[0] = time.monotonic()
    mois_tous = liste_mois(MOIS_A_SCANNER, decalage_mois())
    total = _lancer([(x, None, m, True) for m in mois_tous for x in DEPARTS_ACTIFS])
    print(f"  aller-retour « n'importe où » : {total} billets")

    dests = destinations_decouvertes()
    debut = etat.get("mois_curseur", 0) % MOIS_A_SCANNER
    mois_ow = [mois_tous[(debut + i) % MOIS_A_SCANNER]
               for i in range(min(MOIS_ALLERS_SIMPLES_PAR_SCAN, MOIS_A_SCANNER))]
    etat["mois_curseur"] = (debut + len(mois_ow)) % MOIS_A_SCANNER

    routes = set()
    for x in DEPARTS_ACTIFS:
        for v in dests[x]:
            routes.add((x, v))                         # aller
            for y in region_de(x):
                routes.add((v, y))                     # retour (même région)
    if ESCALE_FABRIQUEE:
        lointaines = {v for lst in dests.values() for v in lst
                      if pays_de(v) and pays_de(v) not in EUROPE_CC
                      and v not in HUBS}
        maroc = {y for r in REGIONS.values() for y in r}
        for h in HUBS:
            for x in DEPARTS_ACTIFS:
                routes.add((x, h))
            for y in maroc:
                routes.add((h, y))
            for v in lointaines:
                routes.add((h, v))
                routes.add((v, h))
    taches = [(o, d, m, False) for m in mois_ow for (o, d) in sorted(routes)]
    # ordre mélangé : si le temps manque, ce qui saute est tiré au hasard
    # (et pas toujours les mêmes routes ou le même mois)
    random.shuffle(taches)
    n = _lancer(taches)
    total += n
    print(f"  allers simples : {n} billets sur {len(routes)} routes "
          f"({', '.join(mois_ow)}) — {compteur_tp} requêtes gratuites au total")
    if compteur_tp >= MAX_TP_REQUETES or \
            time.monotonic() - _debut_radar[0] > BUDGET_TEMPS_RADAR:
        print("  ⚠ temps ou plafond du radar atteint : scan partiel, la suite au prochain")
    _debut_radar[0] = None
    return total


# ==========================================================
# GOOGLE FLIGHTS (SerpApi) — axes clés, à tour de rôle
# ==========================================================
compteur_serp = 0


def serpapi_par_scan(etat: dict) -> int:
    mois = dt.date.today().strftime("%Y-%m")
    reste = BUDGET_SERPAPI_MOIS - etat["serpapi"].get(mois, 0)
    jours = (dt.date(dt.date.today().year + dt.date.today().month // 12,
                     dt.date.today().month % 12 + 1, 1) - dt.date.today()).days
    scans = max(1, jours * SCANS_PAR_JOUR)
    return max(0, min(len(AXES_CLES), math.ceil(reste / scans)))


def google_flights(etat: dict) -> int:
    global compteur_serp
    if not SERPAPI_KEY or SIMULATION:
        return 0
    n_axes = serpapi_par_scan(etat)
    if not n_axes:
        return 0
    mois = dt.date.today().strftime("%Y-%m")
    debut = dt.date.today() + dt.timedelta(days=7)
    if decalage_mois():
        debut = max(debut, dt.date.fromisoformat(liste_mois(1, 1)[0] + "-01"))
    fin = debut + dt.timedelta(days=75)
    lus = 0
    for _ in range(n_axes):
        o, d = AXES_CLES[etat["serp_curseur"] % len(AXES_CLES)]
        etat["serp_curseur"] = (etat["serp_curseur"] + 1) % len(AXES_CLES)
        compteur_serp += 1
        etat["serpapi"][mois] = etat["serpapi"].get(mois, 0) + 1
        try:
            r = requests.get("https://serpapi.com/search", params={
                "engine": "google_flights_calendar",
                "departure_id": o, "arrival_id": d,
                "date_range_start": debut.isoformat(),
                "date_range_end": fin.isoformat(),
                "type": 1, "round_trip_days": SERPAPI_DUREE,
                "currency": "EUR", "gl": "ma", "hl": "fr",
                "api_key": SERPAPI_KEY}, timeout=60)
            prix = (r.json() or {}).get("prices") or []
        except (requests.RequestException, ValueError):
            continue
        for p in prix:
            if not isinstance(p, dict) or not p.get("price"):
                continue
            aller = p.get("outbound_date") or ""
            retour = p.get("return_date") or ""
            if not retour and aller:
                retour = (dt.date.fromisoformat(aller)
                          + dt.timedelta(days=SERPAPI_DUREE)).isoformat()
            ajouter_billet({"origin": o, "destination": d,
                            "departure_at": aller, "return_at": retour,
                            "prix": prix_mad(p["price"], "EUR"),
                            "compagnie": "selon date"}, "google", True)
            lus += 1
    print(f"  Google Flights : {compteur_serp} calendrier(s), {lus} prix")
    return lus


# ==========================================================
# ASSEMBLAGE DES COMBINAISONS
# ==========================================================
def _arrivee(billet: dict):
    h = _heure(billet.get("depart"))
    if h is None or not billet.get("duree"):
        return None
    return h + dt.timedelta(minutes=billet["duree"])


def _correspondance_ok(premier: dict, second: dict) -> bool:
    arrivee, depart = _arrivee(premier), _heure(second.get("depart"))
    if arrivee is None or depart is None:
        return False
    ecart = (depart - arrivee).total_seconds() / 3600
    return ESCALE_MIN_H <= ecart <= ESCALE_MAX_H


def _cout(legs: list) -> float:
    """Prix de comparaison : une escale fabriquée est pénalisée."""
    return sum(b["prix"] for b in legs) * (1 + (PENALITE["HUB"] if len(legs) > 1 else 0))


def trajets_simples() -> dict:
    """Meilleur trajet aller simple par (aéroport de départ, ville d'arrivée,
    jour), direct ou via un hub (escale fabriquée).
    Retourne {(o, ville_d): {jour: [billets]}}."""
    trajets = {}

    def garder(o, ville_d, jour, legs):
        actuel = trajets.setdefault((o, ville_d), {}).get(jour)
        if actuel is None or _cout(legs) < _cout(actuel):
            trajets[(o, ville_d)][jour] = legs

    for (o, d), jours in OW.items():
        for jour, b in jours.items():
            garder(o, ville_de(d), jour, [b])

    if ESCALE_FABRIQUEE:
        hubs = set(HUBS)
        # billets au départ de chaque aéroport-hub, par jour, triés selon
        # que l'arrivée est au Maroc ou à l'étranger
        idx = {}
        for (o, d), jours in OW.items():
            if ville_de(o) not in hubs:
                continue
            cote = "ma" if est_marocain(d) else "etr"
            for jour, b in jours.items():
                idx.setdefault((o, cote, jour), []).append(b)
        for (o, h), jours in OW.items():
            if ville_de(h) not in hubs or ville_de(o) in hubs:
                continue
            o_ma = est_marocain(o)
            cote = "etr" if o_ma else "ma"     # on ne garde que Maroc <-> étranger
            for jour, b1 in jours.items():
                lendemain = (dt.date.fromisoformat(jour)
                             + dt.timedelta(days=1)).isoformat()
                for b2 in idx.get((h, cote, jour), []) + idx.get((h, cote, lendemain), []):
                    ville_d = ville_de(b2["d"])
                    if ville_d == ville_de(o):
                        continue
                    if _correspondance_ok(b1, b2):
                        garder(o, ville_d, jour, [b1, b2])
    return trajets


def assembler() -> dict:
    """Pour chaque (départ marocain, ville de destination) : meilleure option
    par jour de départ, toutes combinaisons confondues.
    Retourne {(x, ville_d): {jour: option}}."""
    simples = trajets_simples()
    options = {}

    def proposer(x, ville_d, jour, opt):
        eff = opt["prix"] * (1 + PENALITE[opt["type"]])
        actuel = options.setdefault((x, ville_d), {}).get(jour)
        if actuel is None or eff < actuel["_eff"]:
            opt["_eff"] = eff
            options[(x, ville_d)][jour] = opt

    # 1. allers-retours classiques
    for (o, d), jours in RT.items():
        if o not in DEPARTS_ACTIFS or est_marocain(d):
            continue
        for jour, b in jours.items():
            proposer(o, ville_de(d), jour, {
                "type": "AR", "prix": b["prix"], "jour": jour,
                "retour": b["retour"], "legs": [b], "n_aller": 1,
                "retour_vers": o})

    # 2. retours possibles : (ville étrangère, aéroport marocain) -> jour -> billets
    retours = {}
    for (o2, ville_z), jours in simples.items():
        if est_marocain(o2) or not est_marocain(ville_z):
            continue
        v2 = ville_de(o2)
        for jour, legs in jours.items():
            cle = (v2, legs[-1]["d"])
            actuel = retours.setdefault(cle, {}).get(jour)
            if actuel is None or _cout(legs) < _cout(actuel):
                retours[cle][jour] = legs

    # 3. allers simples + retour séparé (même aéroport ou même région)
    for (x, ville_d), jours in simples.items():
        if x not in DEPARTS_ACTIFS or est_marocain(ville_d):
            continue
        dispo = {}
        for z in region_de(x):
            for jour_r, legs in retours.get((ville_d, z), {}).items():
                if jour_r not in dispo or _cout(legs) < _cout(dispo[jour_r]):
                    dispo[jour_r] = legs
        if not dispo:
            continue
        for jour, aller in jours.items():
            base = dt.date.fromisoformat(jour)
            meilleur = None
            for n in range(SEJOUR_MIN, SEJOUR_MAX + 1):
                jr = (base + dt.timedelta(days=n)).isoformat()
                legs_r = dispo.get(jr)
                if legs_r and (meilleur is None or _cout(legs_r) < _cout(meilleur[1])):
                    meilleur = (jr, legs_r)
            if not meilleur:
                continue
            jr, legs_r = meilleur
            legs = aller + legs_r
            if len(aller) > 1 or len(legs_r) > 1:
                typ = "HUB"
            elif legs_r[-1]["d"] != x:
                typ = "OJ"
            else:
                typ = "2B"
            proposer(x, ville_d, jour, {
                "type": typ, "prix": sum(b["prix"] for b in legs),
                "jour": jour, "retour": jr, "legs": legs,
                "n_aller": len(aller), "retour_vers": legs_r[-1]["d"]})
    return options


# ==========================================================
# PRIX DE RÉFÉRENCE, GRILLE ET SCORE
# ==========================================================
def grille(ville_d: str):
    return GRILLE_ZONES.get(pays_de(ville_d))


def reference(histo_route: dict, prix_du_jour: list):
    aujourd_hui = dt.date.today().isoformat()
    debut = (dt.date.today() - dt.timedelta(days=JOURS_HISTO)).isoformat()
    passe = [v for j, v in histo_route.items() if debut <= j < aujourd_hui]
    plus_bas = min((v[1] for v in passe), default=None)
    if len(passe) >= MIN_JOURS_HISTO:
        return round(statistics.median(v[0] for v in passe)), "historique", plus_bas
    if len(prix_du_jour) >= MIN_DATES_REF:
        return round(statistics.median(prix_du_jour)), "scan du jour", plus_bas
    return None, "inconnu", plus_bas


def selectionner(options: dict, etat: dict) -> list:
    """Met à jour l'historique et retourne les candidats classés."""
    aujourd_hui = dt.date.today().isoformat()
    candidats = []
    for (x, ville_d), jours in options.items():
        prix_jours = [o["prix"] for o in jours.values()]
        cle = f"{x}-{ville_d}"
        histo = etat["histo"].setdefault(cle, {})
        ref, source, plus_bas = reference(histo, prix_jours)
        if len(prix_jours) >= 3:
            mini = min(prix_jours)
            ancien = histo.get(aujourd_hui)
            if ancien:
                mini = min(mini, ancien[1])
            histo[aujourd_hui] = [round(statistics.median(prix_jours)), mini,
                                  len(prix_jours)]
        g = grille(ville_d)
        ordre = sorted(jours, key=lambda j: (jours[j]["_eff"], j))
        meilleur = jours[ordre[0]]
        prix = meilleur["prix"]
        sous_ref = ref is not None and prix <= ref * (1 - SEUIL_REDUCTION)
        sous_grille = g is not None and prix <= g
        if not (sous_ref or sous_grille):
            continue
        # dates « en promo » : même critère que la meilleure
        seuil = max(ref * (1 - SEUIL_REDUCTION) if ref else 0, g or 0)
        promos = [j for j in ordre if jours[j]["prix"] <= seuil]
        reduction = (1 - prix / ref) if ref else 0
        record = plus_bas is not None and source == "historique" and prix <= plus_bas
        score = (reduction * 100
                 + (10 if sous_grille else 0)
                 + (12 if g and prix <= g * SEUIL_PRIX_FOU else 0)
                 + (8 if record else 0)
                 + min(len(promos), 12) * 0.5
                 + (5 if all(b["escales"] == 0 for b in meilleur["legs"]) else 0)
                 - {"AR": 0, "2B": 2, "OJ": 3, "HUB": 8}[meilleur["type"]])
        candidats.append({
            "x": x, "ville_d": ville_d, "ref": ref, "source_ref": source,
            "grille": g, "record": record, "score": round(score, 1),
            "jours": {j: jours[j] for j in promos}, "ordre": promos,
            "meilleur": meilleur,
        })
    candidats.sort(key=lambda c: c["score"], reverse=True)
    return candidats

# ==========================================================
# PHOTOS DE DESTINATION (Pexels, gratuit)
# ==========================================================
_cache_photos: dict[str, str] = {}


def photo_destination(ville: str, pays: str) -> str:
    """Retourne l'URL d'une photo de la ville de destination via Pexels.
    Une seule requête par ville et par scan (cache). Vide si pas de clé.
    Ces requêtes Pexels sont gratuites et ne comptent pas dans le quota Ignav."""
    if not PEXELS_API_KEY:
        return ""
    # nettoie "Paris Orly" -> "Paris", "Milan Bergame" -> "Milan"
    ville_simple = ville.split()[0] if ville else ""
    if ville_simple in _cache_photos:
        return _cache_photos[ville_simple]
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={
                "query": f"{ville_simple} {pays} city",
                "orientation": "landscape",
                "per_page": 1,
            },
            timeout=20,
        )
        if r.status_code == 200:
            photos = r.json().get("photos", [])
            if photos:
                url = photos[0]["src"].get("large") or photos[0]["src"].get("medium", "")
                _cache_photos[ville_simple] = url
                return url
    except requests.RequestException:
        pass
    _cache_photos[ville_simple] = ""
    return ""


# ==========================================================
# WORDPRESS
# ==========================================================
def entetes_wp() -> dict:
    jeton = base64.b64encode(f"{WP_USER}:{WP_APP_PASSWORD}".encode()).decode()
    return {"Authorization": f"Basic {jeton}", "Content-Type": "application/json"}


_cache_deals_actifs = None


def deals_actifs() -> list:
    """Liste les deals publiés non expirés (1 requête par scan, mise en cache)."""
    global _cache_deals_actifs
    if _cache_deals_actifs is not None:
        return _cache_deals_actifs
    actifs = []
    try:
        r = requests.get(
            f"{WP_URL}/wp-json/wp/v2/tmd_deal",
            headers=entetes_wp(),
            params={"per_page": 100, "status": "publish",
                    "_fields": "id,meta"},
            timeout=30,
        )
        if r.status_code == 200:
            auj = dt.date.today().isoformat()
            for p in r.json():
                m = p.get("meta", {}) or {}
                exp = m.get("tmd_expire") or ""
                if exp and exp < auj:
                    continue  # expiré : la route est libre
                actifs.append({
                    "id": p["id"],
                    "prix": float(m.get("tmd_prix") or 0),
                    "depart": m.get("tmd_depart", ""),
                    "arrivee": m.get("tmd_arrivee", ""),
                    "type": m.get("tmd_type", ""),
                })
    except requests.RequestException:
        pass
    _cache_deals_actifs = actifs
    return actifs


def deal_actif_sur_route(depart: str, arrivee: str) -> dict | None:
    """Retourne le deal actif existant sur cette route (même type), ou None."""
    t = "AR" if ALLER_RETOUR else "AS"
    for d in deals_actifs():
        if d["depart"] == depart and d["arrivee"] == arrivee \
                and (d["type"] or t) == t:
            return d
    return None


def deal_deja_publie(titre: str) -> bool:
    try:
        r = requests.get(f"{WP_URL}/wp-json/wp/v2/tmd_deal",
                         headers=entetes_wp(),
                         params={"search": titre, "per_page": 5}, timeout=30)
        return r.status_code == 200 and any(
            p["title"]["rendered"] == titre for p in r.json())
    except requests.RequestException:
        return False


def slug_propre(texte: str) -> str:
    t = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-zA-Z0-9]+", "-", t.lower()).strip("-")


def date_fr(iso: str) -> str:
    mois = ["janv.", "févr.", "mars", "avr.", "mai", "juin",
            "juil.", "août", "sept.", "oct.", "nov.", "déc."]
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {mois[d.month - 1]}"


def enregistrer_historique(depart, arrivee, prix):
    """Envoie le prix observé à WordPress pour construire les statistiques."""
    if not ENREGISTRER_HISTORIQUE:
        return
    route = f"{depart}-{arrivee}-{'AR' if ALLER_RETOUR else 'AS'}"
    try:
        requests.post(
            f"{WP_URL}/wp-json/rsb/v1/historique",
            headers=entetes_wp(),
            json={"route": route, "prix": prix},
            timeout=20,
        )
    except requests.RequestException:
        pass

def envoyer_telegram(texte: str, photo: str = "", lien: str = "") -> bool:
    """Publie le deal sur le canal Telegram. Retourne True si envoyé."""
    if not (TELEGRAM_ACTIF and TELEGRAM_TOKEN and TELEGRAM_CHAT_ID):
        return False

    base = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
    clavier = None
    if lien:
        clavier = {"inline_keyboard": [[{"text": "🔗 Voir le deal", "url": lien}]]}

    try:
        if photo:
            # légende limitée à 1024 caractères côté Telegram
            r = requests.post(
                f"{base}/sendPhoto",
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "photo": photo,
                    "caption": texte[:1024],
                    "parse_mode": "HTML",
                    **({"reply_markup": clavier} if clavier else {}),
                },
                timeout=30,
            )
            if r.status_code == 200:
                return True
            # si la photo est refusée (URL invalide), on retombe sur le texte
        r = requests.post(
            f"{base}/sendMessage",
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": texte[:4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": False,
                **({"reply_markup": clavier} if clavier else {}),
            },
            timeout=30,
        )
        if r.status_code == 200:
            return True
        print(f"  ⚠ Telegram {r.status_code} : {r.text[:150]}")
    except requests.RequestException as e:
        print(f"  ⚠ Telegram injoignable : {e}")
    return False


def texte_partage(texte_html: str) -> str:
    """Version sans balises, prête à coller dans WhatsApp."""
    import re as _re
    t = _re.sub(r"<a href=\"([^\"]+)\">([^<]+)</a>", r"\2 : \1", texte_html)
    t = _re.sub(r"</?b>|</?i>", "", t)
    return t



# ==========================================================
# IGNAV — fouille en direct, budget plafonné
# ==========================================================
compteur_ignav = 0
budget_scan = [0]


def ignav_actif() -> bool:
    return bool(IGNAV_API_KEY) and not SIMULATION


def preparer_budget_ignav(etat: dict):
    """Budget du scan = reste du jour réparti sur les scans restants."""
    auj = dt.date.today().isoformat()
    mois = auj[:7]
    reste_mois = BUDGET_IGNAV_MOIS - etat["ignav"].get(mois, 0)
    reste_jour = BUDGET_IGNAV_JOUR - etat["ignav_jour"].get(auj, 0)
    heure = dt.datetime.now(dt.timezone.utc).hour
    scans_restants = max(1, math.ceil((24 - heure) / (24 / SCANS_PAR_JOUR)))
    budget_scan[0] = max(0, min(reste_mois, math.ceil(reste_jour / scans_restants)))
    return budget_scan[0]


def ignav_restant() -> int:
    return max(0, budget_scan[0] - compteur_ignav)


def _compter(etat: dict):
    global compteur_ignav
    compteur_ignav += 1
    auj = dt.date.today().isoformat()
    etat["ignav"][auj[:7]] = etat["ignav"].get(auj[:7], 0) + 1
    etat["ignav_jour"][auj] = etat["ignav_jour"].get(auj, 0) + 1


def _champ_heure(segment: dict, sens: str):
    for cle in (f"{sens}_time", f"{sens}_at", f"{sens}_datetime",
                f"{sens}_time_local", sens):
        v = segment.get(cle)
        if isinstance(v, str) and len(v) >= 16:
            return v
    return ""


def ignav_post(etat, chemin: str, corps: dict):
    """Appel Ignav compté dans le budget. Retourne le JSON ou None."""
    if not ignav_actif() or ignav_restant() <= 0:
        return None
    _compter(etat)
    try:
        r = requests.post(f"{IGNAV_BASE}/api/fares/{chemin}",
                          headers={"X-Api-Key": IGNAV_API_KEY,
                                   "Content-Type": "application/json"},
                          json=corps, timeout=45)
    except requests.RequestException:
        return None
    if r.status_code == 200:
        try:
            return r.json() or {}
        except ValueError:
            return None
    if r.status_code in (400, 422) and corps.get("market"):
        # marché probablement non pris en charge : on s'en souviendra
        if corps["market"] not in etat["marches_ko"]:
            etat["marches_ko"].append(corps["market"])
            print(f"  ℹ Ignav refuse le marché {corps['market']} — ignoré désormais")
    return None


def marches_utilisables(etat) -> list:
    return [m for m in MARCHES_IGNAV if m not in etat["marches_ko"]] or ["FR"]


def _lire(iti: dict):
    """Itinéraire Ignav -> dict normalisé, ou None s'il ne convient pas."""
    try:
        segs = iti["outbound"]["segments"]
        segs_r = (iti.get("inbound") or {}).get("segments", []) or []
        prix = prix_mad(iti["price"]["amount"], iti["price"]["currency"])
    except (KeyError, IndexError, TypeError):
        return None
    if not segs or prix is None:
        return None
    if max(len(segs), len(segs_r) or 1) - 1 > MAX_ESCALES_PAR_BILLET:
        return None
    return {
        "prix": prix,
        "escales": len(segs) - 1,
        "escales_retour": max(0, len(segs_r) - 1),
        "via": [s.get("arrival_airport") for s in segs[:-1]],
        "compagnie": nom_compagnie(segs[0].get("marketing_carrier_code")),
        "compagnie_retour": nom_compagnie(segs_r[0].get("marketing_carrier_code"))
        if segs_r else "",
        "depart": _champ_heure(segs[0], "departure"),
        "arrivee": _champ_heure(segs[-1], "arrival"),
        "ignav_id": iti.get("ignav_id") or "",
    }


def ignav_cherche(etat, o, d, jour, retour=None, marche=None):
    """Moins cher itinéraire Ignav (aller simple ou aller-retour)."""
    corps = {"origin": o, "destination": d, "departure_date": jour,
             "adults": 1, "market": marche or marches_utilisables(etat)[0],
             "allow_self_transfer": False}
    if retour:
        corps["return_date"] = retour
    rep = ignav_post(etat, "round-trip" if retour else "one-way", corps)
    if not rep:
        return None
    meilleur = None
    for iti in rep.get("itineraries", []) or []:
        lu = _lire(iti)
        if lu and (meilleur is None or lu["prix"] < meilleur["prix"]):
            meilleur = lu
    if meilleur:
        meilleur["marche"] = corps["market"]
    return meilleur


def _ecart_ok(arrivee: str, depart: str) -> bool | None:
    a, d = _heure(arrivee), _heure(depart)
    if a is None or d is None:
        return None                        # horaires non fournis
    h = (d - a).total_seconds() / 3600
    return ESCALE_MIN_H <= h <= ESCALE_MAX_H


def confirmer_option(etat, opt: dict, plafond: float):
    """Vérifie une option trajet par trajet. Retourne l'option confirmée
    (prix réels) ou None. S'arrête dès que le prix dépasse le plafond."""
    if opt["type"] == "AR":
        b = opt["legs"][0]
        m = ignav_cherche(etat, b["o"], b["d"], opt["jour"], opt["retour"])
        if not m or m["prix"] > plafond:
            return None
        legs = [dict(b, prix=m["prix"], escales=m["escales"],
                     escales_retour=m["escales_retour"], compagnie=m["compagnie"],
                     compagnie_retour=m["compagnie_retour"] or m["compagnie"],
                     ignav_id=m["ignav_id"], via=m["via"])]
        return dict(opt, prix=m["prix"], legs=legs, marche=m["marche"],
                    horaires_verifies=True)
    # billets séparés : un appel par billet, arrêt dès que ça dépasse
    total, legs, horaires = 0, [], True
    if ignav_restant() < len(opt["legs"]):
        return None
    for i, b in enumerate(opt["legs"]):
        jour_b = b["jour"]
        m = ignav_cherche(etat, b["o"], b["d"], jour_b)
        if not m:
            return None
        total += m["prix"]
        if total > plafond:
            return None
        legs.append(dict(b, prix=m["prix"], escales=m["escales"],
                         compagnie=m["compagnie"], ignav_id=m["ignav_id"],
                         depart=m["depart"] or b.get("depart", ""),
                         arrivee=m["arrivee"], via=m["via"]))
    # correspondances des escales fabriquées
    n_aller = opt.get("n_aller", 1)
    paires = []
    if n_aller == 2:
        paires.append((legs[0], legs[1]))
    if len(legs) - n_aller == 2:
        paires.append((legs[-2], legs[-1]))
    for l1, l2 in paires:
        ok = _ecart_ok(l1.get("arrivee", ""), l2.get("depart", ""))
        if ok is False:
            return None
        if ok is None:
            horaires = False
    return dict(opt, prix=total, legs=legs,
                marche=marches_utilisables(etat)[0], horaires_verifies=horaires)


def comparer_marches(etat, conf: dict) -> dict:
    """Pour un aller-retour classique confirmé, teste les autres pays de
    vente (1 requête chacun) et garde le moins cher."""
    if conf["type"] != "AR":
        return conf
    b = conf["legs"][0]
    for marche in marches_utilisables(etat)[1:]:
        if ignav_restant() < 3:
            break
        m = ignav_cherche(etat, b["o"], b["d"], conf["jour"], conf["retour"], marche)
        if m and m["prix"] < conf["prix"] * 0.97:
            print(f"     🌍 moins cher acheté en {marche} : {m['prix']} MAD "
                  f"(au lieu de {conf['prix']})")
            conf = dict(conf, prix=m["prix"], marche=marche,
                        legs=[dict(b, prix=m["prix"], ignav_id=m["ignav_id"])])
    return conf


def fouiller(etat, c: dict):
    """Fouille d'un candidat : meilleure date, puis date suivante si besoin."""
    plafond = max(c["ref"] * (1 - SEUIL_REDUCTION) if c["ref"] else 0,
                  c["grille"] or 0) * 1.05
    for jour in c["ordre"][:DATES_A_VERIFIER]:
        opt = c["jours"][jour]
        if ignav_restant() < len(opt["legs"]):
            return None
        conf = confirmer_option(etat, opt, plafond)
        if conf:
            return comparer_marches(etat, conf)
    return None


def chasse_angles_morts(etat):
    """Teste en direct quelques axes clés sans aucun prix gratuit, à une
    date de milieu de semaine dans 3 à 8 semaines. Les prix trouvés
    rejoignent le magasin RT comme n'importe quel autre billet."""
    if not ignav_actif():
        return 0
    trouves, essais = 0, 0
    for _ in range(len(AXES_CLES)):
        if essais >= CHASSE_PAR_SCAN or ignav_restant() <= 0:
            break
        o, d = AXES_CLES[etat["chasse_curseur"] % len(AXES_CLES)]
        etat["chasse_curseur"] = (etat["chasse_curseur"] + 1) % len(AXES_CLES)
        if RT.get((o, d)) or any(k[0] == o and ville_de(k[1]) == ville_de(d)
                                 for k in RT):
            continue
        semaines = 3 + (etat["chasse_curseur"] % 6)
        jour = dt.date.today() + dt.timedelta(weeks=semaines)
        jour += dt.timedelta(days=(1 - jour.weekday()) % 7)      # un mardi
        retour = jour + dt.timedelta(days=7)
        essais += 1
        m = ignav_cherche(etat, o, d, jour.isoformat(), retour.isoformat())
        if m:
            ajouter_billet({"origin": o, "destination": d,
                            "departure_at": jour.isoformat(),
                            "return_at": retour.isoformat(), "prix": m["prix"],
                            "compagnie": m["compagnie"], "ignav_id": m["ignav_id"],
                            "transfers": m["escales"],
                            "return_transfers": m["escales_retour"]},
                           "chasse", True)
            trouves += 1
    if essais:
        print(f"  chasse : {essais} axe(s) sans prix testé(s) en direct, "
              f"{trouves} prix trouvé(s)")
    return trouves


def liens_billet(etat, b: dict, prefixe: str = "") -> list:
    """Liens de réservation d'un billet : affilié Aviasales si possible,
    puis compagnie/agence via Ignav, sinon Google Flights."""
    liens = []
    if TP_MARKER and b.get("lien", "").startswith("/"):
        sep = "&" if "?" in b["lien"] else "?"
        liens.append({"nom": prefixe + "Aviasales",
                      "url": f"https://www.aviasales.com{b['lien']}{sep}marker={TP_MARKER}"})
    if b.get("ignav_id") and ignav_restant() > 0:
        rep = ignav_post(etat, "booking-links", {"ignav_id": b["ignav_id"]})
        bruts = []
        for opt in (rep or {}).get("booking_options", []) or []:
            bruts.extend(opt.get("links", []) or [])
        bruts.sort(key=lambda l: 0 if l.get("provider_type") == "airline" else 1)
        vus = set()
        for l in bruts:
            url, nom = l.get("url") or "", l.get("provider_name") or ""
            if not url or nom.lower() in vus:
                continue
            liens.append({"nom": prefixe + nom,
                          "url": url if url.startswith("http") else "https://" + url})
            vus.add(nom.lower())
            if len(liens) >= 2:
                break
    if not liens:
        liens.append({"nom": prefixe + "Google Flights",
                      "url": ("https://www.google.com/travel/flights?q="
                              f"Flights%20from%20{b['o']}%20to%20{b['d']}"
                              f"%20on%20{b['jour']}")})
    return liens


def alerte_admin(texte: str):
    """Message privé (erreurs, budget). Silencieux si non configuré."""
    if not (TELEGRAM_TOKEN and TELEGRAM_ADMIN_CHAT_ID):
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      json={"chat_id": TELEGRAM_ADMIN_CHAT_ID,
                            "text": "🤖 RSB : " + texte[:3500]}, timeout=20)
    except requests.RequestException:
        pass



# ==========================================================
# PUBLICATION
# ==========================================================
TYPES = {"AR": "aller-retour", "2B": "2 billets", "OJ": "retour par un autre aéroport",
         "HUB": "escale fabriquée"}


def texte_escales(n: int) -> str:
    return "direct" if n == 0 else f"{n} escale" + ("s" if n > 1 else "")


def hubs_de(opt: dict) -> list:
    legs, n = opt["legs"], opt.get("n_aller", 1)
    hubs = []
    if n == 2:
        hubs.append(legs[0]["d"])
    if len(legs) - n == 2:
        hubs.append(legs[-2]["d"])
    return hubs


def decrire(c: dict, opt: dict) -> dict:
    """Textes communs au site, à Telegram et à WhatsApp."""
    x = c["x"]
    d_ville = VILLES_DEPART.get(x, nom_ville(x))
    arrivee = opt["legs"][opt.get("n_aller", 1) - 1]["d"]
    a_ville = nom_ville(arrivee)
    prix = opt["prix"]
    ref = c["ref"]
    reduction = round((1 - prix / ref) * 100) if ref else None
    g = c["grille"]
    if g and prix <= g * SEUIL_PRIX_FOU:
        niveau = "🔥 Prix fou"
    elif c.get("record"):
        niveau = "📉 Plus bas prix observé"
    else:
        niveau = "✅ Bon plan"
    hubs = hubs_de(opt)
    # précision courte : direct / 2 billets / retour Rabat / via Istanbul
    if hubs:
        precision = f"via {nom_ville(hubs[0])}"
    elif opt["retour_vers"] != x:
        precision = ("retour "
                     + VILLES_DEPART.get(opt["retour_vers"], nom_ville(opt["retour_vers"])))
    elif opt["type"] == "2B":
        precision = "2 billets"
    else:
        b0 = opt["legs"][0]
        precision = texte_escales(max(b0["escales"], b0.get("escales_retour", 0)))
    reduc = f"-{reduction}%, " if reduction and reduction > 0 else ""
    titre = f"{d_ville} ⇄ {a_ville} dès {prix} MAD A/R ({reduc}{precision})"
    return {"d_ville": d_ville, "a_ville": a_ville, "arrivee": arrivee,
            "prix": prix, "reduction": reduction, "niveau": niveau,
            "hubs": hubs, "titre": titre}


def lignes_trajets(opt: dict) -> list:
    """Une ligne par billet : 'Aller 12 déc. · CMN → IST · Pegasus · 420 MAD'."""
    lignes, n = [], opt.get("n_aller", 1)
    if opt["type"] == "AR":
        b = opt["legs"][0]
        ret = b.get("compagnie_retour") or b["compagnie"]
        return [f"Aller {date_fr(opt['jour'])} · {b['o']} → {b['d']} · "
                f"{b['compagnie']} ({texte_escales(b['escales'])})",
                f"Retour {date_fr(opt['retour'])} · {b['d']} → {b['o']} · "
                f"{ret} ({texte_escales(b.get('escales_retour', 0))})"]
    for i, b in enumerate(opt["legs"]):
        sens = "Aller" if i < n else "Retour"
        lignes.append(f"{sens} {date_fr(b['jour'])} · {b['o']} → {b['d']} · "
                      f"{b['compagnie']} ({texte_escales(b['escales'])}) · "
                      f"{b['prix']} MAD")
    return lignes


def avertissements(c: dict, opt: dict, confirme: bool) -> list:
    av = []
    if opt["type"] != "AR":
        av.append(f"{len(opt['legs'])} billets séparés : réservez-les à la suite. "
                  "Si un vol est retardé ou annulé, les autres billets ne sont "
                  "pas protégés.")
    for h in dict.fromkeys(hubs_de(opt)):
        av.append(alerte_escale(h))
    if opt["type"] == "HUB" and not opt.get("horaires_verifies", False):
        av.append(f"Vérifiez les horaires : il faut au moins {ESCALE_MIN_H} h "
                  "entre les deux vols, dans le même aéroport.")
    if opt["type"] == "OJ" or opt["retour_vers"] != c["x"]:
        av.append("Le retour arrive dans un autre aéroport que celui du départ.")
    if not confirme:
        av.append("Prix issu du cache, non vérifié en temps réel.")
    return av


def message_deal(c, opt, txt, lien, av) -> str:
    lignes = [f"<b>{txt['niveau']}</b>", "",
              f"✈️ <b>{txt['d_ville']} ⇄ {txt['a_ville']}</b>", "",
              f"💰 <b>{txt['prix']} MAD A/R</b>"
              + (f" au lieu de ~{c['ref']} MAD (<b>-{txt['reduction']}%</b>)"
                 if txt["reduction"] and txt["reduction"] > 0 else "")]
    lignes += ["🛫 " + l for l in lignes_trajets(opt)]
    if len(c["ordre"]) > 1:
        lignes.append(f"📅 {len(c['ordre'])} dates de départ à ce niveau de prix")
    lignes.append(f"🛂 {categorie_visa(txt['arrivee'])}")
    lignes += ["⚠️ " + a for a in av]
    lignes += ["", f"👉 <a href=\"{lien}\">Voir le deal</a>", "",
               "<i>Prix constaté au moment de la détection, à vérifier avant "
               "réservation. Infos visa indicatives.</i>"]
    return "\n".join(lignes)


def publier(etat, c: dict, opt: dict, confirme: bool) -> bool:
    txt = decrire(c, opt)
    existant = deal_actif_sur_route(c["x"], txt["arrivee"])
    id_maj = None
    if existant:
        if existant["prix"] and txt["prix"] >= existant["prix"] * 0.9:
            print(f"  ↩ deal déjà actif ({existant['prix']:.0f} MAD) — ignoré")
            return False
        id_maj = existant["id"]

    # liens : un jeu par billet (2 max chacun)
    liens = []
    if opt["type"] == "AR":
        liens = liens_billet(etat, opt["legs"][0])
    else:
        for i, b in enumerate(opt["legs"]):
            sens = "Aller" if i < opt.get("n_aller", 1) else "Retour"
            liens += liens_billet(etat, b, prefixe=f"{sens} {b['o']}→{b['d']} · ")[:1]
    lien = liens[0]["url"]
    av = avertissements(c, opt, confirme)
    jours = sorted(c["ordre"])
    exemples = ", ".join(date_fr(j) for j in jours[:6]) + ("…" if len(jours) > 6 else "")
    duree = (dt.date.fromisoformat(opt["retour"])
             - dt.date.fromisoformat(opt["jour"])).days
    contenu = (
        f"<p><strong>{txt['niveau']}</strong></p>"
        f"<p><strong>{txt['d_ville']} ⇄ {txt['a_ville']}</strong> "
        f"({TYPES[opt['type']]}) : <strong>{txt['prix']} MAD aller-retour</strong>"
        + (f" au lieu de ~{c['ref']} MAD habituellement (-{txt['reduction']} %)"
           if txt["reduction"] and txt["reduction"] > 0 else "")
        + f", {duree} jours sur place.</p>"
        + (f"<p>Autres dates de départ à ce prix : {exemples}</p>" if len(jours) > 1 else "")
        + "<ul>" + "".join(f"<li>{l}</li>" for l in lignes_trajets(opt)) + "</ul>"
        + "<ul>"
        + f"<li>Visa destination : {categorie_visa(txt['arrivee'])}</li>"
        + "".join(f"<li>⚠️ {a}</li>" for a in av)
        + (f"<li>Prix vérifié en temps réel le {dt.date.today().strftime('%d/%m/%Y')}"
           + (f" (achat {opt['marche']})" if opt.get("marche") else "") + " ✅</li>"
           if confirme else "")
        + "</ul>"
        + "<p>Le prix habituel est la médiane des tarifs que nous observons "
          "sur cette route ces dernières semaines.</p>"
        + "<p>Les prix bougent vite : vérifiez et réservez rapidement. Les "
          "informations visa sont indicatives, vérifiez toujours auprès des "
          "sources officielles.</p>")

    photo = photo_destination(txt["a_ville"], nom_pays(pays_de(txt["arrivee"])))
    url = f"{WP_URL}/wp-json/wp/v2/tmd_deal" + (f"/{id_maj}" if id_maj else "")
    meta = {
        "tmd_depart": c["x"], "tmd_depart_ville": txt["d_ville"],
        "tmd_arrivee": txt["arrivee"], "tmd_arrivee_ville": txt["a_ville"],
        "tmd_arrivee_aeroport": txt["arrivee"],
        "tmd_prix": txt["prix"], "tmd_prix_normal": c["ref"] or c["grille"] or 0,
        "tmd_compagnie": " + ".join(dict.fromkeys(b["compagnie"] for b in opt["legs"])),
        "tmd_lien": lien, "tmd_liens": json.dumps(liens, ensure_ascii=False),
        "tmd_type": "AR", "tmd_image": photo,
        "tmd_visa": categorie_visa(txt["arrivee"]),
        "tmd_alerte": " ".join(av[:2]),
        "tmd_nb_escales": opt["legs"][0]["escales"] + (1 if txt["hubs"] else 0),
        "tmd_date_vol": opt["jour"], "tmd_date_retour": opt["retour"],
        "tmd_nb_dates": len(jours),
        "tmd_expire": (dt.date.today() + dt.timedelta(days=4)).isoformat(),
        # v5.1 : affichés en badges par le plugin RSB Deals 3.0
        "tmd_combinaison": opt["type"],
        "tmd_hub_ville": nom_ville(txt["hubs"][0]) if txt["hubs"] else "",
        "tmd_retour_ville": (VILLES_DEPART.get(opt["retour_vers"], nom_ville(opt["retour_vers"]))
                             if opt["retour_vers"] != c["x"] else ""),
    }
    corps = {
        "title": txt["titre"],
        "slug": slug_propre(f"{txt['d_ville']} {txt['a_ville']} {txt['prix']} mad"),
        "content": contenu, "status": "publish", "meta": meta}
    if id_maj:
        # deal existant devenu moins cher : il remonte en tête de liste
        corps["date_gmt"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        r = requests.post(url, headers=entetes_wp(), timeout=30, json=corps)
    except requests.RequestException as e:
        print(f"  ❌ WordPress injoignable : {e}")
        return False
    if r.status_code not in (200, 201):
        print(f"  ❌ échec WordPress ({r.status_code}) : {r.text[:200]}")
        return False
    try:
        rep_wp = r.json() or {}
    except ValueError:
        rep_wp = {}
    if not isinstance(rep_wp, dict) or not rep_wp.get("id"):
        print("  ❌ WordPress n'a pas renvoyé de deal (API REST inaccessible ?) — "
              "vérifiez WP_URL et l'identifiant WordPress")
        alerte_admin("publication impossible : l'API WordPress ne répond pas comme prévu.")
        return False
    if not (rep_wp.get("meta") or {}).get("tmd_depart"):
        print("  ⚠️ PUBLIÉ MAIS CHAMPS IGNORÉS : le plugin RSB Deals n'est pas actif sur le site")
    enregistrer_historique(c["x"], txt["arrivee"], txt["prix"])
    print(f"  {'♻️ mis à jour' if id_maj else '✅ publié'} : {txt['titre']}")
    texte = message_deal(c, opt, txt, lien, av)
    if envoyer_telegram(texte, photo, lien):
        print("     📣 diffusé sur Telegram")
    if TEXTE_A_PARTAGER:
        print("     ---- à copier (WhatsApp) ----")
        for l in texte_partage(texte).split("\n"):
            print("     " + l)
        print("     -----------------------------")
    return True

# ==========================================================
# BLOG — BROUILLON D'ARTICLE HEBDOMADAIRE
# ==========================================================
def generer_article_hebdo():
    """Crée un brouillon d'article récapitulant les meilleurs deals
    publiés cette semaine. Basé uniquement sur des données réelles.
    L'article reste en brouillon : vous le relisez avant publication."""
    if not ARTICLE_HEBDO or dt.date.today().weekday() != JOUR_ARTICLE:
        return

    # récupérer les deals publiés ces 7 derniers jours
    depuis = (dt.datetime.utcnow() - dt.timedelta(days=7)).isoformat()
    try:
        r = requests.get(
            f"{WP_URL}/wp-json/wp/v2/tmd_deal",
            headers=entetes_wp(),
            params={"per_page": 50, "status": "publish", "after": depuis,
                    "_fields": "id,title,link,meta"},
            timeout=30,
        )
        if r.status_code != 200:
            return
        deals = r.json()
    except requests.RequestException:
        return

    if len(deals) < 3:
        print("  ℹ pas assez de deals cette semaine pour un article")
        return

    # trier par réduction décroissante
    def reduction(d):
        m = d.get("meta", {}) or {}
        p, n_ = float(m.get("tmd_prix") or 0), float(m.get("tmd_prix_normal") or 0)
        return (1 - p / n_) if p and n_ else 0

    deals.sort(key=reduction, reverse=True)
    top = deals[:8]

    aujourd_hui = dt.date.today()
    titre = (f"Les meilleurs bons plans vols de la semaine "
             f"({date_fr((aujourd_hui - dt.timedelta(days=7)).isoformat())} – "
             f"{date_fr(aujourd_hui.isoformat())})")

    lignes = []
    for d in top:
        m = d.get("meta", {}) or {}
        dv = m.get("tmd_depart_ville", "")
        av = m.get("tmd_arrivee_ville", "")
        prix = int(float(m.get("tmd_prix") or 0))
        normal = int(float(m.get("tmd_prix_normal") or 0))
        red = round(reduction(d) * 100)
        esc = m.get("tmd_nb_escales")
        vol = "direct" if str(esc) == "0" else "avec escale"
        if not (dv and av and prix):
            continue
        lignes.append(
            f'<li><strong><a href="{d.get("link", "#")}">{dv} → {av}</a></strong> : '
            f'à partir de <strong>{prix} MAD</strong>'
            + (f" au lieu de ~{normal} MAD (-{red}%)" if normal else "")
            + f", vol {vol}.</li>"
        )

    if len(lignes) < 3:
        return

    contenu = (
        f"<p>Chaque jour, nous surveillons les prix des vols au départ des "
        f"aéroports marocains. Voici les meilleures baisses repérées cette "
        f"semaine, du plus gros rabais au plus petit.</p>"
        f"<h2>Les bons plans de la semaine</h2>"
        f"<ul>{''.join(lignes)}</ul>"
        f"<p>Les prix indiqués sont ceux observés au moment de la détection et "
        f"peuvent avoir changé depuis. Vérifiez toujours le tarif avant de "
        f"réserver, et pensez aux conditions de visa pour votre destination.</p>"
        f"<h2>Ne ratez plus les prochaines baisses</h2>"
        f"<p>Les meilleures offres partent vite, souvent en quelques heures. "
        f"Inscrivez-vous aux alertes pour être prévenu dès qu'un vol chute "
        f"fortement au départ de votre ville.</p>"
    )

    try:
        rep = requests.post(
            f"{WP_URL}/wp-json/wp/v2/posts",
            headers=entetes_wp(),
            json={
                "title": titre,
                "slug": slug_propre(f"bons-plans-vols-semaine-{aujourd_hui.isoformat()}"),
                "content": contenu,
                "excerpt": "Les meilleures baisses de prix repérées cette semaine "
                           "sur les vols au départ du Maroc.",
                "status": "draft",   # brouillon : à relire avant publication
                "meta": {"rsb_cover_kw": "avion voyage promotion"},
            },
            timeout=30,
        )
        if rep.status_code in (200, 201):
            print(f"  📝 brouillon d'article créé : {titre}")
        else:
            print(f"  ⚠ échec création article ({rep.status_code})")
    except requests.RequestException as e:
        print(f"  ⚠ erreur article hebdo : {e}")



# ==========================================================
# DIAGNOSTIC — que renvoient vraiment les API ?
# ==========================================================
def diagnostic(etat):
    args = [a for a in sys.argv[1:] if not a.startswith("--") and len(a) == 3]
    x = (args[0] if args else os.environ.get("DIAG_DEPART") or "CMN").upper()
    mois = liste_mois(1, 1)[0]
    print(f"Diagnostic radar « n'importe où » depuis {x}, mois {mois}\n")
    print(f"{'marché':<8}{'allers':>8}{'retours':>9}{'A/R':>7}{'dest. A/R':>11}")
    exemples = []
    for marche in ["", "fr", "ma", "es", "ru"]:
        res = {}
        for sens, ar in (("depuis", False), ("vers", False), ("depuis", True)):
            params = {"departure_at": mois, "one_way": "false" if ar else "true",
                      "sorting": "price", "unique": "false", "limit": 1000}
            params["origin" if sens == "depuis" else "destination"] = x
            data = tp_get("/aviasales/v3/prices_for_dates", params, marche)
            res[(sens, ar)] = data if isinstance(data, list) else []
        dests = {e.get("destination") for e in res[("depuis", True)]
                 if not est_marocain(e.get("destination") or "")}
        print(f"{(marche or 'auto'):<8}{len(res[('depuis', False)]):>8}"
              f"{len(res[('vers', False)]):>9}{len(res[('depuis', True)]):>7}"
              f"{len(dests):>11}")
        if not exemples:
            exemples = sorted([e for e in res[("depuis", True)]
                               if not est_marocain(e.get("destination") or "")],
                              key=lambda e: e.get("price") or 1e9)[:5]
    if exemples:
        print("\nExemples d'allers-retours les moins chers :")
    for e in exemples:
        print(f"  {x} ⇄ {nom_ville(e.get('destination', ''))} : "
              f"{prix_mad(e.get('price'))} MAD, départ {str(e.get('departure_at'))[:10]}")
    print("\nAllers simples route par route (ce que le robot utilise) :")
    for o, d in ((x, "IST"), ("IST", x), (x, "PAR"), ("PAR", x), (x, "JED")):
        data = tp_get("/aviasales/v3/prices_for_dates", {
            "origin": o, "destination": d, "departure_at": mois,
            "one_way": "true", "sorting": "price", "unique": "false", "limit": 1000})
        data = data if isinstance(data, list) else []
        mini = min((prix_mad(e.get("price")) or 10**9 for e in data), default=None)
        print(f"  {o} → {d} : {len(data)} jours avec prix"
              + (f", dès {mini} MAD" if data else ""))
    if IGNAV_API_KEY and "--ignav" in sys.argv + [os.environ.get("DIAG_IGNAV", "")]:
        print("\nIgnav (2 à 3 requêtes payantes) :")
        budget_scan[0] = 5
        jour = (dt.date.today() + dt.timedelta(days=30)).isoformat()
        for marche in MARCHES_IGNAV:
            m = ignav_cherche(etat, x, "IST", jour, None, marche)
            print(f"  marché {marche} : {m['prix'] if m else 'aucun résultat / refusé'}")
    if SERPAPI_KEY:
        print("\nGoogle Flights (1 recherche SerpApi) :")
        avant = len(RT)
        AXES_CLES[:] = [(x, "IST")]
        google_flights(dict(etat, serp_curseur=0))
        print(f"  {sum(len(v) for v in RT.values())} prix reçus" if len(RT) > avant
              else "  aucun prix reçu")
    print(f"\n{compteur_tp} requêtes gratuites utilisées.")
    print("Lecture : choisissez dans TP_MARCHE le marché qui renvoie le plus de "
          "billets (laissez \"\" si « auto » est le meilleur).")


# ==========================================================
# ALERTES EMAIL (plugin RSB Deals 3.0)
# ==========================================================
def envoyer_alertes():
    """Demande au site d'envoyer les alertes email des deals publiés.
    Le site envoie par lots et respecte sa limite quotidienne ; le reste
    part aux scans suivants. Sans plugin 3.0, l'appel échoue sans gêne."""
    total = 0
    for _ in range(15):
        try:
            r = requests.post(f"{WP_URL}/wp-json/rsb/v1/alertes",
                              headers=entetes_wp(), timeout=60)
        except requests.RequestException:
            return
        if r.status_code != 200:
            if r.status_code == 404:
                print("  ℹ alertes email : plugin RSB Deals 3.0 non installé")
            return
        try:
            rep = r.json() or {}
        except ValueError:
            return
        total += int(rep.get("envoyes") or 0)
        if not rep.get("reste") or rep.get("limite_atteinte") or not rep.get("envoyes"):
            break
    print(f"  📧 alertes email envoyées : {total}")


# ==========================================================
# PROGRAMME PRINCIPAL
# ==========================================================
def main():
    if not TP_TOKEN:
        sys.exit("Renseignez TP_TOKEN (secret GitHub).")
    etat = charger_etat()
    charger_referentiel()
    if DIAGNOSTIC:
        diagnostic(etat)
        sauver_etat(etat)
        return

    mois = dt.date.today().strftime("%Y-%m")
    print("=" * 62)
    print(f"Scan du {dt.date.today()} — v5"
          + (" — SIMULATION (rien n'est publié ni dépensé)" if SIMULATION else ""))
    print(f"Départs : {', '.join(DEPARTS_ACTIFS)} · hubs : {', '.join(HUBS)}")
    print("=" * 62)

    print("\n— 1. Radar gratuit « n'importe où »")
    nb = radar_gratuit(etat)
    print("\n— 2. Google Flights (axes clés)")
    google_flights(etat)
    print("\n— 3. Chasse en direct dans les angles morts")
    preparer_budget_ignav(etat)
    print(f"  budget Ignav de ce scan : {budget_scan[0]} requêtes "
          f"({etat['ignav'].get(mois, 0)}/{BUDGET_IGNAV_MOIS} ce mois)")
    budget_chasse = min(CHASSE_PAR_SCAN, budget_scan[0] // 3)
    if budget_chasse:
        reserve = budget_scan[0]
        budget_scan[0] = compteur_ignav + budget_chasse
        chasse_angles_morts(etat)
        budget_scan[0] = reserve

    print("\n— 4. Assemblage et classement")
    options = assembler()
    candidats = selectionner(options, etat)
    types = {}
    for c in candidats:
        types[c["meilleur"]["type"]] = types.get(c["meilleur"]["type"], 0) + 1
    print(f"  {len(options)} routes, {len(candidats)} candidat(s) "
          + (str({TYPES[k]: v for k, v in types.items()}) if types else ""))

    print("\n— 5. Fouille en direct et publication")
    publies, villes_faites = 0, set()
    for c in candidats:
        if publies >= MAX_DEALS_PAR_SCAN:
            break
        if c["ville_d"] in villes_faites:
            continue
        opt = c["meilleur"]
        d_ville = VILLES_DEPART.get(c["x"], c["x"])
        print(f"{d_ville} → {nom_ville(c['ville_d'])} : {opt['prix']} MAD "
              f"({TYPES[opt['type']]}, réf. {c['ref'] or '?'}, "
              f"grille {c['grille'] or '-'}, score {c['score']})")
        if SIMULATION:
            for l in lignes_trajets(opt):
                print("     " + l)
            villes_faites.add(c["ville_d"])
            publies += 1
            continue
        arrivee = opt["legs"][opt.get("n_aller", 1) - 1]["d"]
        existant = deal_actif_sur_route(c["x"], arrivee) if PUBLIER_SUR_WP else None
        if existant and existant["prix"] and opt["prix"] >= existant["prix"] * 0.9:
            print("  ↩ deal équivalent déjà en ligne — pas de dépense")
            continue
        confirme = False
        if ignav_actif():
            if ignav_restant() < len(opt["legs"]) + 1:
                print("  ⏸ budget Ignav du scan atteint — suite au prochain scan")
                break
            conf = fouiller(etat, c)
            if not conf:
                print("  ✖ non confirmé en temps réel — ignoré")
                continue
            print(f"  ✔ confirmé : {conf['prix']} MAD")
            opt, confirme = conf, True
        elif opt["type"] != "AR" and opt["type"] != "2B":
            print("  ✖ combinaison complexe non vérifiable sans Ignav — ignorée")
            continue
        if not PUBLIER_SUR_WP:
            print("  💡 deal retenu (publication désactivée)")
            publies += 1
            villes_faites.add(c["ville_d"])
            continue
        if publier(etat, c, opt, confirme):
            publies += 1
            villes_faites.add(c["ville_d"])

    if not candidats:
        print("Aucun deal sur ce scan — normal : seuls les prix vraiment bas passent.")

    if publies and PUBLIER_SUR_WP and not SIMULATION:
        envoyer_alertes()

    auj = dt.date.today()
    if (ARTICLE_HEBDO and not SIMULATION and PUBLIER_SUR_WP
            and auj.weekday() == JOUR_ARTICLE and etat["dernier_article"] != auj.isoformat()):
        print("\n— Blog : récapitulatif hebdomadaire…")
        generer_article_hebdo()
        etat["dernier_article"] = auj.isoformat()

    conso = etat["ignav"].get(mois, 0)
    if conso >= BUDGET_IGNAV_MOIS * ALERTE_BUDGET and etat["alerte_budget"] != mois:
        alerte_admin(f"budget Ignav à {conso}/{BUDGET_IGNAV_MOIS} requêtes ce mois "
                     f"(~{conso * 2 / 1000:.2f} $).")
        etat["alerte_budget"] = mois
    if nb == 0 and not SIMULATION:
        alerte_admin("le radar n'a reçu aucun prix. Vérifiez TP_TOKEN ou lancez "
                     "le mode diagnostic.")

    sauver_etat(etat)
    print(f"\nScan terminé — {publies} deal(s) "
          f"{'retenu(s)' if SIMULATION else 'publié(s)'} · Travelpayouts {compteur_tp} req · "
          f"Google {compteur_serp} · Ignav {compteur_ignav} ce scan, "
          f"{conso}/{BUDGET_IGNAV_MOIS} ce mois (~{conso * 2 / 1000:.2f} $).")


if __name__ == "__main__":
    main()
