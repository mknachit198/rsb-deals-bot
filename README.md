# RSB Deals Bot v5.1 « chasseur » 🤖

Robot de détection de vols vraiment pas chers au départ du Maroc, pour **rsb.ma**.
Le gain vient de la **méthode de recherche** : on cherche plus large, plus
malin, et là où personne ne cherche.

## Comment il cherche

1. **Radar gratuit « n'importe où »** (Travelpayouts) : pour chaque aéroport
   marocain et chaque mois, les billets les moins chers vers **partout**
   (allers simples, retours vers le Maroc, allers-retours). Plus de liste de
   destinations figée.
2. **Google Flights** (SerpApi, offre gratuite) : calendrier des prix sur
   15 axes clés, à tour de rôle (`AXES_CLES`).
3. **Assemblage** des combinaisons :
   - aller-retour classique ;
   - **2 billets** (aller et retour de compagnies différentes) ;
   - **retour par un autre aéroport marocain** de la même région
     (Nord, Centre, Sud : `REGIONS`) ;
   - **escale fabriquée** via un hub (`HUBS`), même aéroport, 4 h minimum
     entre les vols, retenue seulement si elle bat de 20 % le meilleur
     trajet sans escale fabriquée.
4. **Fouille en direct** (Ignav) sur les meilleures pistes uniquement :
   confirmation billet par billet (arrêt dès que le prix dépasse), date
   suivante si la première a disparu, comparaison des pays de vente
   (`MARCHES_IGNAV`), liens de réservation. Plus une petite **chasse** sur
   les axes clés sans aucun prix gratuit.
5. **Classement** : prix comparé au prix habituel appris (historique de
   90 jours dans `data/etat.json`) et à la **grille indicative**
   (`GRILLE_ZONES`). La grille donne un bonus et le badge « 🔥 Prix fou »,
   elle ne bloque jamais une recherche.

6. **Publication** sur rsb.ma, puis **alertes email** : après chaque
   publication, le robot demande au site d'envoyer les alertes aux abonnés
   concernés (aéroport de départ et budget choisis à l'inscription).
   Nécessite le plugin **RSB Deals 3.0** sur le site.

## Budget (10 $ par mois maximum)

| Outil | Rôle | Coût |
|---|---|---|
| Travelpayouts | radar | gratuit |
| SerpApi | Google Flights, 240 recherches/mois | gratuit (offre 250/mois) |
| Ignav | fouille en direct | 2 $ les 1 000 requêtes : 5 000/mois max = 10 $ |
| GitHub Actions | 3 scans par jour | quota gratuit |
| Brevo (sur le site) | alertes email | gratuit jusqu'à 300 emails/jour |

Le budget Ignav est réparti automatiquement : 160 requêtes par jour au plus,
partagées entre les scans restants de la journée. Les 1 000 premières
requêtes Ignav sont offertes une seule fois, à l'inscription.

## Secrets GitHub

| Secret | Obligatoire | Où le trouver |
|---|---|---|
| `TP_TOKEN` | oui | travelpayouts.com → Outils → API |
| `IGNAV_API_KEY` | conseillé | ignav.com → tableau de bord |
| `SERPAPI_KEY` | conseillé | serpapi.com (compte gratuit) |
| `WP_USER`, `WP_APP_PASSWORD` | oui | WordPress → Profil → Mots de passe d'application |
| `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` | option | canal public des deals |
| `TELEGRAM_ADMIN_CHAT_ID` | option | votre propre identifiant Telegram (alertes privées) |
| `TP_MARKER` | option | identifiant partenaire Travelpayouts (liens affiliés) |
| `PEXELS_API_KEY` | option | pexels.com/api |

## Mise en route

1. Remplacez les fichiers du dépôt par ceux-ci. Gardez `data/etat.json` s'il
   existe.
2. *Actions → Scan RSB → Run workflow → mode = **diagnostic*** : vérifie que
   le radar « n'importe où » renvoie bien des billets, et quel marché en
   renvoie le plus (à mettre dans `TP_MARCHE`). Cochez « tester Ignav » pour
   savoir si Ignav accepte le Maroc comme pays de vente.
3. Mode **simulation** : affiche les deals que le robot retiendrait, sans
   rien publier ni dépenser.
4. Laissez tourner : 3 scans par jour.

## Ce qui reste à vérifier sur les vraies API

Le code a été testé hors ligne avec des API simulées. Trois points ne
peuvent être confirmés qu'avec vos clés, d'où le mode diagnostic :

- le volume de billets renvoyés par la recherche « n'importe où » ;
- la présence des horaires dans les billets (indispensable à l'escale
  fabriquée ; sinon le deal porte la mention « vérifiez les horaires ») ;
- le pays de vente Maroc chez Ignav (s'il est refusé, le robot le retire
  tout seul et passe au suivant).

## Fichiers

- `detecteur_deals.py` : le robot.
- `audit_sources.py` : audit ponctuel des sources (mode **audit**).
- `data/etat.json` : historique des prix et compteurs de budget (créé et
  commité automatiquement).

⚠️ Informations visa indicatives : vérifiez toujours les sources officielles.
Les deals en plusieurs billets et les escales fabriquées sont signalés comme
tels, avec leurs risques.
