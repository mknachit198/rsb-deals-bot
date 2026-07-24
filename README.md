# RSB Deals Bot 🤖

Robot de détection de deals de vols au départ du Maroc pour **rsb.ma**.

Architecture en 2 couches : détection gratuite sur le cache Travelpayouts
(tous les jours de 3 mois, toutes les routes), puis confirmation en temps
réel via Ignav (prix exact, escales, compagnies, liens de réservation).
Publication automatique sur WordPress (plugin RSB Deals requis, v1.8+).

## Anti-doublons

Le bot garantit **un seul deal vivant par route** :
- Un deal actif (non expiré) existe déjà sur la route au même prix (±10 %)
  → le nouveau est ignoré.
- Un prix nettement meilleur est trouvé → le deal existant est **mis à
  jour** (prix, dates, liens) au lieu d'en créer un doublon ; les votes 🔥
  des visiteurs sont conservés.
- Le deal précédent est expiré → une nouvelle publication est légitime.

## Installation

1. **Créez un dépôt GitHub privé** et poussez ces fichiers :
   ```bash
   git init && git add . && git commit -m "RSB deals bot"
   git remote add origin git@github.com:VOTRE_COMPTE/rsb-deals-bot.git
   git push -u origin main
   ```

2. **Ajoutez les secrets** dans GitHub :
   *Settings → Secrets and variables → Actions → New repository secret*

   | Secret | Où l'obtenir |
   |---|---|
   | `TP_TOKEN` | travelpayouts.com → Outils → API (gratuit) |
   | `IGNAV_API_KEY` | ignav.com/signup (1 000 req gratuites/mois) |
   | `WP_USER` | votre identifiant WordPress |
   | `WP_APP_PASSWORD` | WP → Utilisateurs → Profil → Mots de passe d'application |
   | `PEXELS_API_KEY` | pexels.com/api (photos, optionnel) |

3. **Testez** : onglet *Actions* → "Scan quotidien RSB" → *Run workflow*.
   Le log montre chaque route, les deals détectés, confirmés, publiés,
   ignorés (doublon) ou mis à jour.

4. C'est tout : le scan tourne ensuite **tous les jours à 7h** (heure
   marocaine). Changez l'horaire dans `.github/workflows/scan.yml` (cron).

## Réglages principaux (en haut de `detecteur_deals.py`)

- `SEUIL_REDUCTION` : -40 % minimum pour publier
- `ALLER_RETOUR`, `SEJOUR_MIN`, `SEJOUR_MAX` : A/R, séjours de 3 à 21 jours
- `FILTRE_VISA`, `FILTRE_ESCALE` : périmètre du scan
- `DEPARTS_ACTIFS`, destinations et prix "normaux" : vos routes
- `MAX_CONFIRMATIONS`, `MAX_LIENS` : plafonds de coût Ignav

## Coût mensuel estimé

- Travelpayouts : **0 MAD** (cache gratuit)
- Ignav à 1 scan/jour : confirmations + liens uniquement pour les vrais
  deals → généralement **1 à 5 $/mois**

## Test en local

```bash
pip install -r requirements.txt
# renseignez les clés en haut du fichier, mettez PUBLIER_SUR_WP = False
python detecteur_deals.py
```

⚠️ Les informations visa générées sont indicatives — vérifiez les sources
officielles avant de communiquer aux utilisateurs.
