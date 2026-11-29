# Patrimoine — tableau de bord financier (v0.1)

Tableau de bord de ta vie financière, en local : comptes, dépenses classées automatiquement,
budgets, abonnements, placements, objectifs et indépendance financière. Thème sombre
« Améthyste ».

> **Tes données ne quittent pas l'ordinateur.** L'application n'écoute que sur l'ordinateur
> (127.0.0.1), les polices sont incluses (aucune requête externe) et la base de données est
> rangée dans `~/.local/share/patrimoine`, hors du dossier du code : un `git pull` ou un
> `git add -A` ne peut ni l'effacer ni la publier.

## Installation

**En une commande (Chromebook avec Linux activé, Debian, Ubuntu)** : installe Patrimoine dans
`~/Patrimoine` (dossier séparé : l'installation de Tennis Value n'est pas touchée), ajoute
l'icône **Patrimoine** au lanceur et ouvre l'application. La même commande sert à mettre à jour.

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/clementdeguerre-beep/Paris-sportif/claude/magical-cray-hh3qpu/patrimoine/scripts/install_chromebook.sh)
```

**À la main** (Python 3.11 ou plus récent) :

```bash
cd patrimoine
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
patrimoine dashboard          # http://localhost:8502
```

Au premier lancement, la page d'accueil propose d'importer un relevé ou de **découvrir
l'application avec des données de démonstration** (un an de vie financière fictive).

## Les pages

| Page | Contenu |
|---|---|
| **Vue d'ensemble** | Patrimoine net et son évolution mois par mois, répartition par classe d'actifs, taux d'épargne, dépenses du mois face au budget, solde du mois, fonds d'urgence (en mois de dépenses), budgets, dernières opérations, **analyse du mois** (catégorie en hausse, budgets dépassés, objectif d'épargne, abonnements qui augmentent), bilan des paris sportifs sur 12 mois, abonnements détectés. Le sélecteur de mois change toute la page. |
| **Dépenses** | Revenus et dépenses sur 12 mois (clic sur un mois pour l'afficher), dépenses par catégorie comparées à la moyenne des 3 mois précédents et au budget, budgets, liste des opérations (recherche, filtres, correction de catégorie, notes), prélèvements réguliers avec leurs hausses de prix. |
| **Investissements** | Valeur des comptes d'investissement et son évolution, plus-value latente, frais annuels et leur coût sur 20 ans, répartition comparée à ta cible avec les montants à renforcer ou alléger, lignes de placement (quantité, PRU, cours, valeur, +/− value). |
| **Objectifs** | Objectifs d'épargne (montant, date, versement mensuel ; suivi à la main ou sur le solde d'un compte) avec la date d'arrivée prévue, et simulateur d'**indépendance financière** (capital visé, année d'arrivée, projection). |
| **Comptes** | Tous les comptes (courant, livrets, PEA, assurance-vie, crypto, immobilier, crédits), leur valeur et leur source, import de relevés, historique des imports. |
| **Réglages** | Prénom, objectif de taux d'épargne, fonds d'urgence visé, rendement supposé, allocation cible, budgets mensuels, règles de classement, sauvegarde et restauration, données de démo, tout effacer. |

## Importer ses relevés

Dans l'espace client de ta banque : liste des opérations du compte → « Exporter » ou
« Télécharger » → **format CSV**. Puis **Importer un relevé** dans l'application.

- Le format est reconnu tout seul : encodage, séparateur, lignes parasites avant le tableau,
  colonnes (date d'opération plutôt que date de valeur, montant unique ou Débit / Crédit,
  frais, solde, statut), nombres (`-1 234,56`, `1.234,56`, `-23.45`) et dates (`14/03/2024`,
  `2024-03-14 10:23:45`…). Testé sur des modèles d'export de Boursorama, Crédit Agricole,
  Société Générale, Caisse d'Épargne / Banque Populaire, La Banque Postale, Fortuneo, LCL,
  Revolut et N26 (`tests/fixtures/`). Si une colonne est mal lue, l'écran d'import permet de la
  corriger avant d'importer.
- **Pas de doublons** : réimporter un relevé qui recouvre le précédent n'ajoute que les nouvelles
  opérations (deux opérations identiques le même jour restent deux opérations).
- **Solde** : repris du fichier quand il y figure, sinon à indiquer dans l'écran d'import. Il
  sert de point de départ : l'historique du compte est reconstitué à partir des opérations.
- Les fichiers Excel (`.xls`, `.xlsx`) ne sont pas lus : choisir l'export CSV.

Livrets, PEA, assurance-vie, crypto et biens immobiliers sans relevé CSV se saisissent à la main :
une valeur globale (page Comptes) ou ligne par ligne (page Investissements). Chaque mise à jour
est gardée pour l'historique.

## Classement des opérations

Chaque opération reçoit une catégorie : d'abord tes **règles**, puis les marchands français
courants (Monoprix, Uber Eats, SNCF, Free, Netflix, Winamax, Betclic, DGFIP…), puis la catégorie
donnée par la banque dans son export, sinon « Autres dépenses » ou « Autres revenus ».

Pour corriger : clic sur la catégorie d'une opération (page Dépenses). En cochant « classer
aussi toutes les opérations dont le libellé contient… », la correction devient une règle,
appliquée au passé et aux prochains imports. Une correction à la main n'est jamais écrasée.

Les virements vers livrets, PEA ou assurance-vie comptent comme **épargne** (ni dépense ni
revenu) ; les virements entre tes propres comptes sont ignorés ; un remboursement se déduit des
dépenses de sa catégorie ; les gains des sites de paris se déduisent des mises.

## Sauvegarde

**Réglages → Exporter une sauvegarde** écrit un fichier JSON de toutes les données (à garder sur
un support à toi) ; **Restaurer une sauvegarde** le recharge. En ligne de commande :
`patrimoine export`.

## Ligne de commande

| Commande | Rôle |
|---|---|
| `patrimoine dashboard` | Lance l'application (http://localhost:8502) et ouvre le navigateur |
| `patrimoine import releve.csv --compte "Compte courant"` | Importe un relevé (compte créé s'il n'existe pas ; `--solde 1234,56` si le fichier ne le donne pas) |
| `patrimoine demo` | Charge les données de démonstration (refuse s'il y a déjà des relevés importés) |
| `patrimoine export [fichier.json]` | Écrit une sauvegarde |
| `patrimoine info` | Emplacement des données, nombre de comptes et d'opérations |
| `pytest` | Lance les tests (lecture des formats de banques, classement, calculs, API) |

La variable `PATRIMOINE_HOME` change le dossier des données (utile pour essayer sans toucher aux
vraies).

## Architecture

```
src/patrimoine/
  importers/csvbank.py   lecture des relevés CSV (détection du format, des colonnes, des nombres)
  categories.py          catégories et règles de classement
  textutil.py            nettoyage des libellés (« CARTE X1234 13/03 MONOPRIX » -> « Monoprix »)
  store.py               comptes, opérations, règles, budgets, placements, objectifs, sauvegarde
  analytics.py           patrimoine dans le temps, flux du mois, budgets, abonnements, analyse du mois
  demo.py                données de démonstration
  db.py, config.py       base SQLite (montants en centimes) et emplacement des données
  web/api.py             API JSON (FastAPI), écoute sur 127.0.0.1
  web/static/            interface (HTML, CSS, JavaScript sans bibliothèque, graphiques SVG)
```

## Prochaines étapes

1. **Connexion automatique aux banques** via un agrégateur agréé DSP2 (Powens, Bridge ou
   Enable Banking) : lecture seule, environ 4 rafraîchissements par jour, consentement à
   renouveler tous les 180 jours. La clé de l'agrégateur restera sur l'ordinateur.
2. **Cours en direct** des ETF et cryptos, et import des positions des courtiers qui ont une API
   (Trading 212, Interactive Brokers, Kraken…).
3. **Alertes** (budget presque atteint, prélèvement inhabituel) et **rapport mensuel** rédigé.
