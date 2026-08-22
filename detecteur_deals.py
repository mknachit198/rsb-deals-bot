"""
Détecteur de deals de vols au départ du Maroc — v3 HYBRIDE
==========================================================
Architecture en 2 couches (même logique que les grands clubs de deals) :

  COUCHE 1 — DÉTECTION (Travelpayouts, gratuit)
    L'endpoint "calendar" renvoie en 1 requête le prix minimum de CHAQUE
    JOUR d'un mois pour une route (prix en cache Aviasales, avec nombre
    d'escales et compagnie). On scanne ainsi TOUTES les dates de tous les
    mois à venir, pour 0 dirham.

  COUCHE 2 — CONFIRMATION (Ignav, payant mais minuscule)
    Quand la couche 1 repère une route avec des prix anormalement bas,
    on confirme en temps réel via Ignav uniquement la meilleure date :
    prix exact, escales détaillées, compagnie, lien de réservation.
    Coût : quelques requêtes par vrai deal → souvent < 1 $/mois.

Chaque deal publié annonce désormais une PLAGE de dates
("14 dates entre le 3 sept. et le 12 oct. dès 345 MAD"), plus une date
exemple confirmée — fini la date unique arbitraire.

Clés nécessaires :
  - Travelpayouts : token gratuit sur travelpayouts.com (Outils > API)
  - Ignav : ignav.com/signup (optionnel mais recommandé)

⚠️ Régimes de visa indicatifs — vérifiez les sources officielles.
Prérequis : pip install requests
"""

import base64
import json
import datetime as dt
import re
import sys
import time
import unicodedata

import requests

# ==========================================================
# CONFIGURATION PRINCIPALE
# ==========================================================
TP_TOKEN = "VOTRE_TOKEN_TRAVELPAYOUTS"   # gratuit
TP_DEVISE = "eur"                        # devise des prix cache (eur conseillé)

IGNAV_API_KEY = "VOTRE_CLE_IGNAV"        # pour la confirmation temps réel
IGNAV_BASE = "https://ignav.com"
CONFIRMER_AVEC_IGNAV = True              # False = publier depuis le cache seul
MAX_CONFIRMATIONS = 60   # requêtes de confirmation par scan (la durée
                         # flexible peut en coûter jusqu'à 3 par deal)
MAX_LIENS = 40           # requêtes "booking-links" par scan (compteur séparé)

WP_URL = "https://rsb.ma"
WP_USER = "admin"
WP_APP_PASSWORD = "xxxx xxxx xxxx xxxx"
PUBLIER_SUR_WP = True

PEXELS_API_KEY = ""                      # photos destinations (gratuit)

# En production (GitHub Actions), les secrets remplacent les valeurs ci-dessus
import os
TP_TOKEN = os.environ.get("TP_TOKEN", TP_TOKEN)
IGNAV_API_KEY = os.environ.get("IGNAV_API_KEY", IGNAV_API_KEY)
WP_USER = os.environ.get("WP_USER", WP_USER)
WP_APP_PASSWORD = os.environ.get("WP_APP_PASSWORD", WP_APP_PASSWORD)
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", PEXELS_API_KEY)

# ---------- DIFFUSION TELEGRAM ----------
# Canal alimenté automatiquement à chaque nouveau deal publié.
# 1. Créez un bot avec @BotFather sur Telegram -> vous obtenez un token
# 2. Créez votre canal, ajoutez le bot comme administrateur
# 3. TELEGRAM_CHAT_ID = "@nom_du_canal" (canal public) ou l'identifiant
#    numérique du canal (canal privé)
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_ACTIF = True          # False pour désactiver la diffusion

# Affiche aussi chaque deal en texte prêt à copier-coller (WhatsApp, etc.)
TEXTE_A_PARTAGER = True

# ---------- BLOG AUTO ----------
ARTICLE_HEBDO = True      # génère un brouillon d'article une fois par semaine
JOUR_ARTICLE = 0          # 0 = lundi, 6 = dimanche
ENREGISTRER_HISTORIQUE = True   # collecte les prix pour les statistiques

SEUIL_REDUCTION = 0.40                   # deal si prix <= 60 % du prix normal
MOIS_A_SCANNER = 3                       # mois courant + 2 suivants
PAUSE_ENTRE_REQUETES = 0.25              # politesse envers l'API gratuite
MAX_TP_REQUETES = 1500                   # coupe-circuit couche 1

# ---------- ALLER-RETOUR ----------
ALLER_RETOUR = True      # True = deals aller-retour, False = aller simple
SEJOUR_MIN = 3           # durée minimale acceptée (jours sur place)
SEJOUR_MAX = 21          # durée maximale acceptée
COEF_PRIX_AR = 1.8       # prix normal A/R ≈ 1,8 × le prix normal aller simple
# La durée n'est PAS imposée : le cache choisit le combiné le moins cher
# pour chaque jour de départ, et on garde la vraie date de retour.

TAUX_VERS_MAD = {"MAD": 1.0, "EUR": 10.8, "USD": 10.0, "GBP": 12.6, "RUB": 0.13}

# ---------- FILTRES ----------
FILTRE_VISA = "tous"      # "tous" | "schengen" | "sans_visa" | "visa_requis"
FILTRE_ESCALE = "tous"    # "tous" | "direct" | "avec_escale"
EXCLURE_ESCALES_RISQUEES = False
EXCLURE_SELF_TRANSFER = True

# ---------- DÉPARTS ACTIFS ----------
DEPARTS_ACTIFS = [
    "CMN",  # Casablanca
    "RAK",  # Marrakech
    "RBA",  # Rabat
    "TNG",  # Tanger
    "AGA",  # Agadir
    "FEZ",  # Fès
    "OUD",  # Oujda
    "NDR",  # Nador
    # "TTU", "ESU", "EUN", "VIL",
]

VILLES_DEPART = {
    "CMN": "Casablanca", "RAK": "Marrakech", "RBA": "Rabat",
    "TNG": "Tanger", "AGA": "Agadir", "FEZ": "Fès", "OUD": "Oujda",
    "NDR": "Nador", "TTU": "Tétouan", "ESU": "Essaouira",
    "EUN": "Laâyoune", "VIL": "Dakhla",
}

# ==========================================================
# DESTINATIONS — par régime de visa (passeport marocain)
# Format : code IATA: (ville, pays, prix_normal_aller_MAD)
# ==========================================================
DESTINATIONS_SCHENGEN = {
    # France
    "ORY": ("Paris Orly", "France", 1500), "CDG": ("Paris CDG", "France", 1500),
    "LYS": ("Lyon", "France", 1400), "MRS": ("Marseille", "France", 1200),
    "TLS": ("Toulouse", "France", 1300), "BOD": ("Bordeaux", "France", 1300),
    "NTE": ("Nantes", "France", 1400), "LIL": ("Lille", "France", 1400),
    # Espagne
    "MAD": ("Madrid", "Espagne", 1100), "BCN": ("Barcelone", "Espagne", 1100),
    "AGP": ("Malaga", "Espagne", 900), "VLC": ("Valence", "Espagne", 1000),
    "SVQ": ("Séville", "Espagne", 900), "ALC": ("Alicante", "Espagne", 1000),
    # Portugal
    "LIS": ("Lisbonne", "Portugal", 1100), "OPO": ("Porto", "Portugal", 1200),
    # Italie
    "FCO": ("Rome", "Italie", 1400), "MXP": ("Milan Malpensa", "Italie", 1300),
    "BGY": ("Milan Bergame", "Italie", 1200), "BLQ": ("Bologne", "Italie", 1300),
    "NAP": ("Naples", "Italie", 1400), "TRN": ("Turin", "Italie", 1300),
    # Belgique / Pays-Bas / Allemagne / Suisse
    "BRU": ("Bruxelles", "Belgique", 1300), "CRL": ("Charleroi", "Belgique", 1100),
    "AMS": ("Amsterdam", "Pays-Bas", 1500),
    "FRA": ("Francfort", "Allemagne", 1600), "DUS": ("Düsseldorf", "Allemagne", 1500),
    "MUC": ("Munich", "Allemagne", 1600), "BER": ("Berlin", "Allemagne", 1500),
    "CGN": ("Cologne", "Allemagne", 1400),
    "GVA": ("Genève", "Suisse", 1600), "ZRH": ("Zurich", "Suisse", 1700),
}

DESTINATIONS_SANS_VISA = {
    # Sans visa ou visa à l'arrivée pour les Marocains (à re-vérifier !)
    "IST": ("Istanbul", "Turquie", 2200), "SAW": ("Istanbul Sabiha", "Turquie", 2000),
    "TUN": ("Tunis", "Tunisie", 1800),
    "DSS": ("Dakar", "Sénégal", 3500),
    "ABJ": ("Abidjan", "Côte d'Ivoire", 4000),
    "BKO": ("Bamako", "Mali", 3500),
    "DOH": ("Doha", "Qatar", 3800),
    "KUL": ("Kuala Lumpur", "Malaisie", 6500),
    "CGK": ("Jakarta", "Indonésie", 7000),
    "HKG": ("Hong Kong", "Hong Kong", 7500),
    "GRU": ("São Paulo", "Brésil", 8000),
}

DESTINATIONS_VISA_REQUIS = {
    # Visa (ou e-visa) nécessaire pour les Marocains
    "DXB": ("Dubaï", "Émirats arabes unis", 3200),
    "AUH": ("Abou Dabi", "Émirats arabes unis", 3000),
    "LHR": ("Londres Heathrow", "Royaume-Uni", 2500),
    "LGW": ("Londres Gatwick", "Royaume-Uni", 2300),
    "MAN": ("Manchester", "Royaume-Uni", 2400),
    "JFK": ("New York", "États-Unis", 7000),
    "YUL": ("Montréal", "Canada", 7500),
    "CAI": ("Le Caire", "Égypte", 3000),
    "JED": ("Djeddah", "Arabie saoudite", 4000),
    "MED": ("Médine", "Arabie saoudite", 4200),
}


# ==========================================================
# DONNÉES DE RÉFÉRENCE
# ==========================================================
PAYS_SCHENGEN = {
    "France", "Espagne", "Portugal", "Italie", "Belgique", "Pays-Bas",
    "Allemagne", "Suisse", "Autriche", "Grèce", "Suède", "Norvège",
    "Danemark", "Pologne", "Tchéquie", "Hongrie", "Malte", "Finlande",
    "Luxembourg", "Slovénie", "Slovaquie", "Croatie",
}

TRANSIT_RISQUE = {
    "États-Unis": "visa de transit obligatoire (pas d'ESTA pour les Marocains)",
    "Canada": "visa de transit généralement requis",
    "Royaume-Uni": "vérifier si un Direct Airside Transit Visa est requis",
}

AEROPORT_PAYS = {}
for _d in (DESTINATIONS_SCHENGEN, DESTINATIONS_SANS_VISA, DESTINATIONS_VISA_REQUIS):
    for _code, (_ville, _pays, _prix) in _d.items():
        AEROPORT_PAYS[_code] = _pays
AEROPORT_PAYS.update({
    "ATH": "Grèce", "VIE": "Autriche", "WAW": "Pologne", "PRG": "Tchéquie",
    "BUD": "Hongrie", "CPH": "Danemark", "ARN": "Suède", "OSL": "Norvège",
    "HEL": "Finlande", "LUX": "Luxembourg", "MLA": "Malte",
    "ALG": "Algérie", "NKC": "Mauritanie", "LPA": "Espagne",
    "AMM": "Jordanie", "BEY": "Liban", "RUH": "Arabie saoudite",
    "KWI": "Koweït", "BAH": "Bahreïn", "MCT": "Oman",
    "ADD": "Éthiopie", "LOS": "Nigéria", "ACC": "Ghana", "NBO": "Kenya",
    "EWR": "États-Unis", "BOS": "États-Unis", "IAD": "États-Unis",
    "YYZ": "Canada", "DUB": "Irlande", "STN": "Royaume-Uni",
})

# Noms de compagnies en français (l'API peut renvoyer des noms localisés,
# parfois en arabe selon le marché — on privilégie le code IATA)
# Ville canonique par aéroport : évite "Paris Orly" / "Paris CDG" en double.
# Le nom d'aéroport reste affiché via le code IATA sur la carte.
VILLE_CANONIQUE = {
    "ORY": "Paris", "CDG": "Paris",
    "MXP": "Milan", "BGY": "Milan",
    "IST": "Istanbul", "SAW": "Istanbul",
    "LHR": "Londres", "LGW": "Londres",
    "FCO": "Rome",
    "JFK": "New York",
}


def ville_affichee(code_iata: str, ville_par_defaut: str) -> str:
    """Retourne la ville canonique (regroupée) pour l'affichage et les pages."""
    return VILLE_CANONIQUE.get(code_iata, ville_par_defaut)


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
# LOGIQUE FILTRES ET VISA
# ==========================================================
def destinations_filtrees() -> dict:
    if FILTRE_VISA == "schengen":
        return dict(DESTINATIONS_SCHENGEN)
    if FILTRE_VISA == "sans_visa":
        return dict(DESTINATIONS_SANS_VISA)
    if FILTRE_VISA == "visa_requis":
        return dict(DESTINATIONS_VISA_REQUIS)
    return {**DESTINATIONS_SCHENGEN, **DESTINATIONS_SANS_VISA, **DESTINATIONS_VISA_REQUIS}


def categorie_visa(code_dest: str) -> str:
    if code_dest in DESTINATIONS_SCHENGEN:
        return "Schengen (visa requis)"
    if code_dest in DESTINATIONS_SANS_VISA:
        return "Sans visa / visa à l'arrivée"
    return "Visa requis"


def alerte_transit(escales: list, code_dest: str) -> str | None:
    for code in escales:
        pays = AEROPORT_PAYS.get(code)
        if pays is None:
            return f"escale via {code} : pays non identifié, vérifiez les règles de transit"
        if pays in TRANSIT_RISQUE:
            return f"escale à {code} ({pays}) : {TRANSIT_RISQUE[pays]}"
        if pays in PAYS_SCHENGEN and code_dest not in DESTINATIONS_SCHENGEN:
            return (f"escale à {code} ({pays}, espace Schengen) : "
                    "vérifiez si un visa de transit aéroportuaire est nécessaire")
    return None


# ==========================================================
# COUCHE 1 — DÉTECTION VIA TRAVELPAYOUTS (gratuit)
# ==========================================================
compteur_tp = 0
compteur_ignav = 0
compteur_liens = 0


def calendrier_route(depart: str, code_dest: str, mois: str) -> dict:
    """1 requête = les prix min de chaque jour du mois pour cette route.
    Retourne { 'YYYY-MM-DD': {'prix_mad', 'escales', 'compagnie'} }."""
    global compteur_tp
    compteur_tp += 1
    params = {
        "origin": depart,
        "destination": code_dest,
        "depart_date": mois,          # format YYYY-MM
        "calendar_type": "departure_date",
        "currency": TP_DEVISE,
    }
    if ALLER_RETOUR:
        params["return_date"] = mois  # prix aller-retour, durée libre
    try:
        r = requests.get(
            "https://api.travelpayouts.com/v1/prices/calendar",
            headers={"x-access-token": TP_TOKEN, "Accept-Encoding": "gzip"},
            params=params,
            timeout=30,
        )
        if r.status_code != 200:
            return {}
        corps = r.json()
        if not corps.get("success"):
            return {}
        taux = TAUX_VERS_MAD.get(TP_DEVISE.upper(), 1.0)
        aujourd_hui = dt.date.today().isoformat()
        jours = {}
        for jour, info in (corps.get("data") or {}).items():
            if jour <= aujourd_hui:
                continue
            # prix périmé dans le cache ? on l'ignore
            expire = info.get("expires_at", "")
            if expire and expire[:10] < aujourd_hui:
                continue
            retour = (info.get("return_at") or "")[:10]
            if ALLER_RETOUR and retour:
                duree = (dt.date.fromisoformat(retour)
                         - dt.date.fromisoformat(jour)).days
                if duree < SEJOUR_MIN or duree > SEJOUR_MAX:
                    continue  # séjour trop court ou trop long
            jours[jour] = {
                "prix_mad": round(float(info["price"]) * taux),
                "escales": int(info.get("transfers", 0)),
                "compagnie": COMPAGNIES.get(info.get("airline", ""), info.get("airline", "")),
                "retour": retour,
            }
        return jours
    except (requests.RequestException, ValueError):
        return {}


def detecter_candidats() -> list:
    """Scanne toutes les routes sur MOIS_A_SCANNER mois.
    Retourne la liste des routes-candidates avec leurs jours en promo."""
    dests = destinations_filtrees()
    premier = dt.date.today().replace(day=1)
    mois_list = []
    for i in range(MOIS_A_SCANNER):
        m = premier.month + i
        annee = premier.year + (m - 1) // 12
        mois_list.append(f"{annee}-{((m - 1) % 12) + 1:02d}")

    candidats = []
    for depart in DEPARTS_ACTIFS:
        for code_dest, (ville_dest, pays, prix_normal_as) in dests.items():
            if depart == code_dest or compteur_tp >= MAX_TP_REQUETES:
                continue
            prix_normal = round(prix_normal_as * COEF_PRIX_AR) if ALLER_RETOUR else prix_normal_as
            seuil_prix = prix_normal * (1 - SEUIL_REDUCTION)
            jours_promo = {}
            for mois in mois_list:
                if compteur_tp >= MAX_TP_REQUETES:
                    break
                for jour, info in calendrier_route(depart, code_dest, mois).items():
                    if info["prix_mad"] > seuil_prix:
                        continue
                    if FILTRE_ESCALE == "direct" and info["escales"] > 0:
                        continue
                    if FILTRE_ESCALE == "avec_escale" and info["escales"] == 0:
                        continue
                    jours_promo[jour] = info
                time.sleep(PAUSE_ENTRE_REQUETES)
            if jours_promo:
                meilleur_jour = min(jours_promo, key=lambda j: jours_promo[j]["prix_mad"])
                candidats.append({
                    "depart": depart,
                    "code_dest": code_dest,
                    "ville_dest": ville_dest,
                    "pays": pays,
                    "prix_normal": prix_normal,
                    "jours": jours_promo,
                    "meilleur_jour": meilleur_jour,
                    "meilleur_retour": jours_promo[meilleur_jour].get("retour", ""),
                    "meilleur_prix": jours_promo[meilleur_jour]["prix_mad"],
                })
                print(f"  🔎 {depart} → {code_dest} : {len(jours_promo)} jour(s) en promo, "
                      f"dès {candidats[-1]['meilleur_prix']} MAD le {meilleur_jour}")
    return candidats


# ==========================================================
# COUCHE 2 — CONFIRMATION VIA IGNAV (temps réel)
# ==========================================================
def entetes_ignav() -> dict:
    return {"X-Api-Key": IGNAV_API_KEY, "Content-Type": "application/json"}


def confirmer_ignav(c: dict) -> dict | None:
    """Vérifie la meilleure date en temps réel. Retourne les détails
    confirmés (prix, escales précises, compagnie, ignav_id) ou None."""
    global compteur_ignav
    if compteur_ignav >= MAX_CONFIRMATIONS:
        return None
    corps = {
        "origin": c["depart"],
        "destination": c["code_dest"],
        "departure_date": c["meilleur_jour"],
        "adults": 1,
        "market": "FR",
    }
    endpoint = "one-way"
    if ALLER_RETOUR:
        endpoint = "round-trip"
        if c.get("meilleur_retour"):
            # le cache connaît le combiné exact : 1 seule vérification
            corps["return_date"] = c["meilleur_retour"]
        else:
            # durée inconnue : on testera 3 durées et on garde la moins chère
            corps["return_date"] = None
    if FILTRE_ESCALE == "direct":
        corps["max_stops"] = 0
    if EXCLURE_SELF_TRANSFER:
        corps["allow_self_transfer"] = False
    # une requête par date de retour à tester
    if not ALLER_RETOUR:
        retours_a_tester = [None]
    elif corps.get("return_date"):
        retours_a_tester = [corps["return_date"]]
    else:
        base = dt.date.fromisoformat(c["meilleur_jour"])
        retours_a_tester = [(base + dt.timedelta(days=d)).isoformat()
                            for d in (5, 7, 10)]

    itineraires = []
    for retour_test in retours_a_tester:
        if compteur_ignav >= MAX_CONFIRMATIONS:
            break
        if retour_test:
            corps["return_date"] = retour_test
        compteur_ignav += 1
        try:
            r = requests.post(f"{IGNAV_BASE}/api/fares/{endpoint}",
                              headers=entetes_ignav(), json=corps, timeout=45)
            if r.status_code == 200:
                for iti in r.json().get("itineraries", []):
                    iti["_retour"] = retour_test or ""
                    itineraires.append(iti)
        except requests.RequestException:
            continue
    if not itineraires:
        return None

    meilleur = None
    for iti in itineraires:
        segments = iti["outbound"]["segments"]
        segments_retour = (iti.get("inbound") or {}).get("segments", [])
        code_aller = segments[0].get("marketing_carrier_code") or ""
        code_retour = (segments_retour[0].get("marketing_carrier_code")
                       if segments_retour else "") or ""
        comp_aller = COMPAGNIES.get(code_aller, code_aller)
        comp_retour = COMPAGNIES.get(code_retour, code_retour)
        nb_escales = len(segments) - 1
        if FILTRE_ESCALE == "avec_escale" and nb_escales == 0:
            continue
        # escales des deux trajets pour l'analyse visa de transit
        escales = [s["arrival_airport"] for s in segments[:-1]]
        escales += [s["arrival_airport"] for s in segments_retour[:-1]]
        avertissement = alerte_transit(escales, c["code_dest"])
        if EXCLURE_ESCALES_RISQUEES and avertissement:
            continue
        devise = iti["price"]["currency"]
        prix_mad = round(float(iti["price"]["amount"]) * TAUX_VERS_MAD.get(devise, 10.8))
        if meilleur is None or prix_mad < meilleur["prix_mad"]:
            compagnie = comp_aller
            if comp_retour and comp_retour != comp_aller:
                compagnie = f"{comp_aller} + {comp_retour}"
            meilleur = {
                "prix_mad": prix_mad,
                "nb_escales": nb_escales,
                "nb_escales_retour": max(0, len(segments_retour) - 1),
                "escales": escales,
                "compagnie": compagnie,
                "comp_aller": comp_aller,
                "comp_retour": comp_retour,
                "ignav_id": iti.get("ignav_id"),
                "retour": iti.get("_retour", ""),
                "avertissement": avertissement,
            }
    # le prix réel doit rester un vrai deal (tolérance de 25 % vs le cache)
    if meilleur and meilleur["prix_mad"] <= c["prix_normal"] * (1 - SEUIL_REDUCTION * 0.75):
        return meilleur
    return None


def liens_reservation(ignav_id, depart, code_dest, date_vol) -> list:
    """Retourne la liste des liens de réservation [{'nom','url'},…] :
    compagnie(s) directe(s) en premier, puis agences, max 4.
    Repli : lien Google Flights."""
    global compteur_liens
    liens = []
    if ignav_id and compteur_liens < MAX_LIENS:
        compteur_liens += 1
        try:
            r = requests.post(f"{IGNAV_BASE}/api/fares/booking-links",
                              headers=entetes_ignav(),
                              json={"ignav_id": ignav_id}, timeout=30)
            if r.status_code == 200:
                bruts = []
                for opt in (r.json() or {}).get("booking_options", []):
                    bruts.extend(opt.get("links", []))
                # compagnies d'abord, puis agences ; dédoublonnage par nom
                bruts.sort(key=lambda l: 0 if l.get("provider_type") == "airline" else 1)
                vus = set()
                for l in bruts:
                    url = l.get("url") or ""
                    nom = l.get("provider_name") or ""
                    if not url or nom.lower() in vus:
                        continue
                    if not url.startswith("http"):
                        url = "https://" + url
                    liens.append({"nom": nom, "url": url})
                    vus.add(nom.lower())
                    if len(liens) >= 4:
                        break
        except requests.RequestException:
            pass
    if not liens:
        liens = [{"nom": "Google Flights",
                  "url": ("https://www.google.com/travel/flights?q="
                          f"Flights%20from%20{depart}%20to%20{code_dest}"
                          f"%20on%20{date_vol}")}]
    return liens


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


def message_deal(d_ville, ville_dest, depart, code_dest, prix, prix_normal,
                 reduction, escale_txt, compagnie, date_vol, date_retour,
                 nb_dates, visa, alerte, lien) -> str:
    """Message court et lisible, réutilisé pour Telegram et le copier-coller."""
    fleche = "⇄" if ALLER_RETOUR else "→"
    suffixe = " A/R" if ALLER_RETOUR else ""
    lignes = [
        f"✈️ <b>{d_ville} {fleche} {ville_dest}</b>",
        "",
        f"💰 <b>{prix} MAD{suffixe}</b> au lieu de ~{prix_normal} MAD "
        f"(<b>-{reduction}%</b>)",
        f"🛫 {escale_txt} · {compagnie}",
    ]
    if date_vol:
        ligne_dates = f"📅 Départ {date_fr(date_vol)}"
        if date_retour:
            ligne_dates += f", retour {date_fr(date_retour)}"
        if nb_dates > 1:
            ligne_dates += f" · {nb_dates} dates disponibles"
        lignes.append(ligne_dates)
    if visa:
        lignes.append(f"🛂 {visa}")
    if alerte:
        lignes.append(f"⚠️ {alerte}")
    lignes += [
        "",
        f"👉 <a href=\"{lien}\">Voir le deal</a>",
        "",
        "<i>Prix constaté au moment de la détection, à vérifier avant "
        "réservation. Infos visa indicatives.</i>",
    ]
    return "\n".join(lignes)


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


def diffuser_deal(c, confirme, prix, reduction, escale_txt, compagnie,
                  date_retour, nb_dates, lien, photo_url):
    """Diffuse le deal sur Telegram et prépare le texte pour WhatsApp."""
    d_ville = VILLES_DEPART.get(c["depart"], c["depart"])
    ville_pub = ville_affichee(c["code_dest"], c["ville_dest"])
    texte = message_deal(
        d_ville, ville_pub, c["depart"], c["code_dest"], prix,
        c["prix_normal"], reduction, escale_txt, compagnie,
        c["meilleur_jour"], date_retour, nb_dates,
        categorie_visa(c["code_dest"]),
        (confirme.get("avertissement") or "") if confirme else "",
        lien,
    )
    if envoyer_telegram(texte, photo_url, lien):
        print("     📣 diffusé sur Telegram")
    if TEXTE_A_PARTAGER:
        print("     ---- à copier (WhatsApp) ----")
        for ligne in texte_partage(texte).split("\n"):
            print("     " + ligne)
        print("     -----------------------------")


def publier_deal(c: dict, confirme: dict | None):
    """Publie un deal : plage de dates du cache + détails confirmés Ignav."""
    d_ville = VILLES_DEPART.get(c["depart"], c["depart"])
    jours_tries = sorted(c["jours"])
    prix = confirme["prix_mad"] if confirme else c["meilleur_prix"]
    reduction = round((1 - prix / c["prix_normal"]) * 100)

    if confirme:
        escale_txt = "direct" if confirme["nb_escales"] == 0 else (
            f"{confirme['nb_escales']} escale"
            + ("s" if confirme["nb_escales"] > 1 else "")
            + f" ({', '.join(confirme['escales'])})")
        compagnie = confirme["compagnie"]
    else:
        e = c["jours"][c["meilleur_jour"]]["escales"]
        escale_txt = "direct" if e == 0 else f"{e} escale" + ("s" if e > 1 else "")
        compagnie = c["jours"][c["meilleur_jour"]]["compagnie"]

    # --- ANTI-DOUBLONS : un seul deal vivant par route ---
    existant = deal_actif_sur_route(c["depart"], c["code_dest"])
    id_a_mettre_a_jour = None
    if existant:
        if existant["prix"] and prix >= existant["prix"] * 0.9:
            print(f"  ↩ deal déjà actif sur cette route "
                  f"({existant['prix']:.0f} MAD) — ignoré")
            return
        # nouveau prix nettement meilleur : on met à jour le deal existant
        # (les votes 🔥 accumulés sont conservés)
        id_a_mettre_a_jour = existant["id"]

    enregistrer_historique(c["depart"], c["code_dest"], prix)

    fleche = "⇄" if ALLER_RETOUR else "→"
    suffixe_ar = " A/R" if ALLER_RETOUR else ""
    ville_pub = ville_affichee(c["code_dest"], c["ville_dest"])
    titre = (f"{d_ville} {fleche} {ville_pub} dès {prix} MAD{suffixe_ar} "
             f"(-{reduction}%, {escale_txt})")
    exemples = ", ".join(date_fr(j) for j in jours_tries[:6])
    if len(jours_tries) > 6:
        exemples += "…"

    date_retour = ""
    if ALLER_RETOUR:
        date_retour = (confirme.get("retour") if confirme else "") \
            or c.get("meilleur_retour", "")
    duree_txt = ""
    if date_retour:
        duree = (dt.date.fromisoformat(date_retour)
                 - dt.date.fromisoformat(c["meilleur_jour"])).days
        duree_txt = (f"<p>Meilleur combiné : départ le {date_fr(c['meilleur_jour'])}, "
                     f"retour le {date_fr(date_retour)} "
                     f"(<strong>{duree} jours sur place</strong>).</p>")

    contenu = (
        f"<p><strong>{d_ville} ({c['depart']}) {fleche} {c['ville_dest']} "
        f"({c['code_dest']})</strong>"
        + (" en <strong>aller-retour</strong>" if ALLER_RETOUR else "")
        + f" : <strong>{len(jours_tries)} date"
        f"{'s' if len(jours_tries) > 1 else ''}</strong> repérée"
        f"{'s' if len(jours_tries) > 1 else ''} entre le "
        f"{date_fr(jours_tries[0])} et le {date_fr(jours_tries[-1])}, "
        f"dès <strong>{prix} MAD{suffixe_ar}</strong> au lieu de "
        f"~{c['prix_normal']} MAD habituellement.</p>"
        f"<p>Dates de départ en promo : {exemples}</p>"
        + duree_txt
        + f"<ul>"
        + (
            (f"<li><strong>Aller</strong> : {date_fr(c['meilleur_jour'])} — "
             f"{confirme['comp_aller']}"
             + (" (direct)" if confirme['nb_escales'] == 0
                else f" ({confirme['nb_escales']} escale"
                     + ("s" if confirme['nb_escales'] > 1 else "") + ")")
             + "</li>"
             + f"<li><strong>Retour</strong> : {date_fr(date_retour)} — "
             f"{confirme['comp_retour'] or confirme['comp_aller']}"
             + (" (direct)" if confirme.get('nb_escales_retour', 0) == 0
                else f" ({confirme['nb_escales_retour']} escale"
                     + ("s" if confirme['nb_escales_retour'] > 1 else "") + ")")
             + "</li>")
            if (confirme and ALLER_RETOUR and date_retour)
            else f"<li>Vol : {escale_txt}</li>"
        )
        + f"<li>Compagnie : {compagnie}</li>"
        f"<li>Visa destination : {categorie_visa(c['code_dest'])}</li>"
        + (f"<li>⚠️ {confirme['avertissement']}</li>"
           if confirme and confirme.get("avertissement") else "")
        + (f"<li>Prix vérifié en temps réel le "
           f"{dt.date.today().strftime('%d/%m/%Y')} ✅</li>" if confirme else
           "<li>Prix issu du cache — vérifiez au moment de réserver</li>")
        + "</ul>"
        f"<p>Les prix bougent vite — vérifiez et réservez rapidement. "
        f"Les informations visa sont indicatives : vérifiez toujours auprès "
        f"des sources officielles.</p>"
    )

    liens = liens_reservation(confirme.get("ignav_id") if confirme else None,
                              c["depart"], c["code_dest"], c["meilleur_jour"])
    lien = liens[0]["url"]
    photo_url = photo_destination(c["ville_dest"], c["pays"])

    url_publication = f"{WP_URL}/wp-json/wp/v2/tmd_deal"
    if id_a_mettre_a_jour:
        url_publication += f"/{id_a_mettre_a_jour}"
    r = requests.post(
        url_publication,
        headers=entetes_wp(),
        json={
            "title": titre,
            "slug": slug_propre(f"{d_ville} {ville_pub} {prix} mad"),
            "content": contenu,
            "status": "publish",
            "meta": {
                "tmd_depart": c["depart"],
                "tmd_depart_ville": d_ville,
                "tmd_arrivee": c["code_dest"],
                "tmd_arrivee_ville": ville_affichee(c["code_dest"], c["ville_dest"]),
                "tmd_arrivee_aeroport": c["ville_dest"],
                "tmd_prix": prix,
                "tmd_prix_normal": c["prix_normal"],
                "tmd_compagnie": compagnie,
                "tmd_lien": lien,
                "tmd_liens": json.dumps(liens, ensure_ascii=False),
                "tmd_type": "AR" if ALLER_RETOUR else "AS",
                "tmd_image": photo_url,
                "tmd_visa": categorie_visa(c["code_dest"]),
                "tmd_alerte": (confirme.get("avertissement") or "") if confirme else "",
                "tmd_nb_escales": (confirme["nb_escales"] if confirme
                                   else c["jours"][c["meilleur_jour"]]["escales"]),
                "tmd_date_vol": c["meilleur_jour"],
                "tmd_date_retour": date_retour,
                "tmd_nb_dates": len(jours_tries),
                "tmd_expire": (dt.date.today() + dt.timedelta(days=4)).isoformat(),
            },
        },
        timeout=30,
    )
    if r.status_code in (200, 201):
        # vérification anti-échec silencieux : WordPress doit renvoyer les meta
        meta_retour = (r.json() or {}).get("meta", {})
        if not meta_retour.get("tmd_depart"):
            print(f"  ⚠️ PUBLIÉ MAIS META IGNORÉES : {titre}")
            print("     → Le plugin RSB Deals v1.2+ n'est pas installé/activé "
                  "sur le site. Réinstallez le zip puis relancez.")
        elif id_a_mettre_a_jour:
            print(f"  ♻️ mis à jour (meilleur prix) : {titre}")
            diffuser_deal(c, confirme, prix, reduction, escale_txt, compagnie,
                          date_retour, len(jours_tries), lien, photo_url)
        else:
            print(f"  ✅ publié : {titre}")
            diffuser_deal(c, confirme, prix, reduction, escale_txt, compagnie,
                          date_retour, len(jours_tries), lien, photo_url)
    else:
        print(f"  ❌ échec ({r.status_code}) : {r.text[:200]}")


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
# PROGRAMME PRINCIPAL
# ==========================================================
def main():
    dests = destinations_filtrees()
    nb_routes = len(DEPARTS_ACTIFS) * len(dests)
    print("=" * 62)
    print(f"Scan du {dt.date.today()} — architecture hybride")
    print(f"Couche 1 (Travelpayouts, gratuit) : {nb_routes} routes × "
          f"{MOIS_A_SCANNER} mois = ~{nb_routes * MOIS_A_SCANNER} requêtes")
    print(f"Couche 2 (Ignav) : max {MAX_CONFIRMATIONS} confirmations "
          f"(~{MAX_CONFIRMATIONS * 30 * 2 / 1000:.1f} $/mois au pire)"
          if CONFIRMER_AVEC_IGNAV else "Couche 2 : désactivée (cache seul)")
    print(f"Filtres : visa={FILTRE_VISA}, escale={FILTRE_ESCALE}")
    print("=" * 62 + "\n")

    if not TP_TOKEN or TP_TOKEN == "VOTRE_TOKEN_TRAVELPAYOUTS":
        sys.exit("Renseignez TP_TOKEN (gratuit sur travelpayouts.com)")

    print("— Couche 1 : détection sur le cache…")
    candidats = detecter_candidats()
    print(f"\n{len(candidats)} route(s) candidate(s), "
          f"{compteur_tp} requêtes gratuites utilisées.\n")

    if not candidats:
        print("Aucun deal aujourd'hui — c'est normal certains jours.")
        return

    # les plus grosses réductions d'abord (priorité aux confirmations)
    candidats.sort(key=lambda c: c["meilleur_prix"] / c["prix_normal"])

    print("— Couche 2 : confirmation et publication…")
    for c in candidats:
        d_ville = VILLES_DEPART.get(c["depart"], c["depart"])
        print(f"{d_ville} → {c['ville_dest']} "
              f"(dès {c['meilleur_prix']} MAD, {len(c['jours'])} dates)")
        confirme = None
        if CONFIRMER_AVEC_IGNAV and IGNAV_API_KEY and \
                IGNAV_API_KEY != "VOTRE_CLE_IGNAV":
            confirme = confirmer_ignav(c)
            if confirme:
                print(f"  ✔ confirmé en temps réel : {confirme['prix_mad']} MAD "
                      f"({confirme['nb_escales']} escale(s), {confirme['compagnie']})")
            elif compteur_ignav >= MAX_CONFIRMATIONS:
                print("  ⏸ plafond Ignav atteint — deal reporté au prochain "
                      "scan (augmentez MAX_CONFIRMATIONS si fréquent)")
                continue
            else:
                print("  ✖ prix du cache non confirmé en temps réel — "
                      "deal ignoré (le tarif a probablement expiré)")
                continue
        if PUBLIER_SUR_WP:
            publier_deal(c, confirme)
        else:
            print("  💡 deal détecté (publication WP désactivée)")

    if ARTICLE_HEBDO:
        print("\n— Blog : génération du récapitulatif hebdomadaire…")
        generer_article_hebdo()

    print(f"\nScan terminé — Travelpayouts : {compteur_tp} req (gratuit) · "
          f"Ignav : {compteur_ignav} confirmations + {compteur_liens} liens.")


if __name__ == "__main__":
    main()
