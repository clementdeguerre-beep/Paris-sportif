# Patrimoine — tableau de bord financier (v0.1)

Tableau de bord de ta vie financière, en local : comptes, dépenses classées automatiquement,
budgets, abonnements, placements, objectifs et indépendance financière. Thème sombre
« Améthyste ».

> **Tes données restent sur l'ordinateur.** L'application n'écoute que sur l'ordinateur
> (127.0.0.1), les polices sont incluses et la base de données est rangée dans
> `~/.local/share/patrimoine`, hors du dossier du code : un `git pull` ou un `git add -A` ne peut
> ni l'effacer ni la publier. Elle y est **chiffrée** : seuls ton code PIN ou ton code de secours
> l'ouvrent. Seule exception, si tu l'actives : la connexion automatique aux banques passe par
> Enable Banking (voir plus bas). L'interface est protégée par le même **code PIN** (et, si tu
> veux, la biométrie de l'appareil).

## Installation

**En une commande (Chromebook avec Linux activé, Debian, Ubuntu)** : installe Patrimoine dans
`~/Patrimoine` (dossier séparé : l'installation de Tennis Value n'est pas touchée), ajoute
l'icône **Patrimoine** au lanceur et ouvre l'application. La même commande sert à mettre à jour.
Quand une mise à jour change l'icône, le raccourci est remplacé : une icône épinglée à
l'étagère est alors à épingler de nouveau depuis le lanceur.

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/clementdeguerre-beep/Paris-sportif/EMPREINTE/patrimoine/scripts/install_chromebook.sh) EMPREINTE
```

`EMPREINTE` : les 40 caractères du commit à installer, écrits deux fois, donnés avec chaque mise à jour.
L'installeur installe exactement ce commit (vérifié par git), et seulement s'il est sur la branche de
Patrimoine. Sans empreinte complète, ou si le téléchargement est coupé, il n'exécute rien.

**À la main** (Python 3.11 ou plus récent) :

```bash
cd patrimoine
python3 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements.lock    # dépendances vérifiées par empreinte
pip install --no-deps -e .
patrimoine dashboard          # http://localhost:8502
```

`requirements.lock` fige chaque dépendance et son empreinte (SHA-256) : un paquet modifié ou piégé est
refusé à l'installation. Pour le régénérer : `uv pip compile pyproject.toml --universal --python-version 3.11
--generate-hashes -o requirements.lock`.

Tests : `pip install --require-hashes -r requirements-test.lock`, puis `python -m pytest`. Sur GitHub, chaque
modification de Patrimoine passe des **garde-fous automatiques** (workflow « Garde-fous sécurité (Patrimoine) ») :
recherche de secrets dans tout l'historique (gitleaks), analyse du code (bandit, CodeQL) et des workflows (zizmor),
failles connues des dépendances (pip-audit) et tests de sécurité sous Python 3.11 et 3.13. Un échec bloque et
GitHub prévient par e-mail. Les outils de la CI sont figés par empreinte dans `.github/securite/`.

Au premier lancement, l'application demande de **choisir un code PIN** (voir « Verrouillage »),
puis la page d'accueil propose de connecter une banque, d'importer un relevé ou de **découvrir
l'application avec des données de démonstration** (un an de vie financière fictive).

## Verrouillage (code PIN, biométrie)

Patrimoine se verrouille : personne ne voit tes comptes en ouvrant le navigateur de ton ordinateur,
et aucun programme ne peut lire les données par l'API sans le code. C'est le serveur qui refuse
toute donnée sans déverrouillage, pas seulement l'écran.

- **Code PIN à 6 chiffres**, choisi au premier lancement. Les codes trop faciles sont refusés
  (123456, 111111, 121212, 123321, motifs du pavé comme 852456 ou 135246, dates comme 150389, codes
  les plus fréquents des listes de mots de passe divulgués…). Il n'est jamais enregistré : il sert à
  ouvrir la clé de tes données chiffrées (voir « Chiffrement » ci-dessous).
- **Code de secours** (16 caractères), affiché une seule fois à la création : note-le sur papier ou
  dans un gestionnaire de mots de passe. Il sert si tu oublies le PIN ou s'il est bloqué. Après
  usage, tu choisis un nouveau PIN et un nouveau code de secours t'est donné (l'ancien ne marche
  plus). **Sans le PIN ni le code de secours, les données sont perdues** : seule une sauvegarde
  exportée permet alors de les retrouver.
- **Biométrie** (facultative) : empreinte ou visage reconnus par l'appareil (capteur du Chromebook,
  Windows Hello, Touch ID) ou ton téléphone (Face ID, empreinte), grâce aux clés d'accès du
  navigateur (WebAuthn). La donnée biométrique ne quitte jamais l'appareil : Patrimoine ne garde
  qu'une clé publique. Elle ne marche qu'à l'adresse `localhost:8502` (en http, ou en https avec le
  cadenas : la même biométrie sert aux deux) ; si elle échoue ou
  n'existe pas, le PIN reste proposé. **Après un redémarrage** de l'application, la biométrie ouvre
  aussi les données chiffrées si l'appareil sait calculer un secret propre à Patrimoine (extension
  « PRF » des clés d'accès : Gestionnaire de mots de passe de Google, Windows Hello récent, la
  plupart des clés de sécurité…). Ce secret est calculé par l'appareil après l'empreinte ou le
  visage, n'est jamais enregistré, et ouvre une enveloppe de la clé des données réservée à cet
  appareil. Sinon, le premier déverrouillage après un redémarrage se fait avec le PIN (comme un
  téléphone). **Réglages → Verrouillage** indique, pour chaque appareil, s'il ouvre les données après
  un redémarrage ; un appareil ajouté avant cette version le fait après sa prochaine utilisation s'il
  en est capable (sinon, le retirer puis le rajouter peut suffire).
- **Essais limités** : 5 essais en tout. Après la 3e erreur, attente de 30 s ; après la 4e, 2 min ;
  à la 5e, le PIN est bloqué, **tous les onglets ouverts se verrouillent**, et seuls le code de
  secours ou la biométrie déverrouillent. Les compteurs sont gardés même si l'application
  redémarre, et les attentes se mesurent aussi sur l'horloge interne de l'ordinateur : avancer ou
  reculer l'heure ne les raccourcit pas et ne les allonge pas. De même, reculer l'heure ne prolonge
  ni une session inactive, ni la reconfirmation d'une action sensible, ni une demande biométrique.
- **Verrouillage automatique** après 5 minutes sans activité (réglable de 1 à 30 min), dès que tu
  quittes l'onglet (réglable : aussitôt, 1 min ou 5 min), au rechargement de la page et au
  redémarrage de l'application. Bouton « Verrouiller » dans la barre de gauche. Quand tu quittes
  l'onglet, son contenu est masqué aussitôt (aperçu des onglets, partage d'écran), même si le
  verrouillage n'intervient qu'après le délai choisi.
- **Réglages → Verrouillage** : modifier le PIN, ajouter ou retirer un appareil biométrique,
  choisir la méthode proposée en premier, obtenir un nouveau code de secours, lire le **journal de
  sécurité** (déverrouillages, codes ratés, blocages, exports…). Après des essais ratés, l'application
  te prévient à l'ouverture suivante.
- **Actions sensibles reconfirmées** : exporter ou restaurer une sauvegarde, tout effacer (y compris
  effacer ou recharger la démo, et supprimer un compte qui a un historique), changer la connexion
  bancaire, ajouter ou retirer la biométrie, ou retarder le verrouillage redemandent le PIN (ou la
  biométrie) s'il a été tapé il y a plus d'une minute. Quelqu'un qui trouve l'application ouverte ne
  peut donc ni emporter ou effacer tes données d'un clic, ni ajouter son propre téléphone.
- **Verrouiller** ferme la session dans tous les onglets ouverts ; chaque verrouillage recharge la page,
  si bien que rien de ce qui était affiché ne reste en mémoire.

**Code PIN et code de secours perdus** : les données chiffrées ne peuvent plus être ouvertes. Pour
repartir de zéro, arrête Patrimoine s'il tourne, puis dans le Terminal Linux :

```bash
~/Patrimoine/patrimoine/.venv/bin/patrimoine verrou reinitialiser
```

Le PIN, le code de secours, la biométrie **et les données chiffrées** sont effacés ; l'application
demande un nouveau PIN à la prochaine ouverture, et tu peux restaurer une sauvegarde exportée.

### Chiffrement des données

- Sur le disque, `patrimoine.coffre` contient toute la base (comptes, opérations, placements, clé
  Enable Banking), chiffrée en **AES-256-GCM** avec une clé tirée au hasard. Cette clé est gardée
  deux fois dans `verrou.sqlite`, enveloppée par une clé dérivée du PIN et par une clé dérivée du
  code de secours (**argon2id**, 128 Mio, sel aléatoire) : le bon code l'ouvre, un mauvais échoue.
  Une modification du fichier est détectée, il n'est jamais lu de travers.
- Avec la biométrie qui ouvre les données (ci-dessus), la même clé est aussi enveloppée, pour chaque
  appareil compatible, par une clé dérivée (HKDF-SHA-256) du secret de 256 bits que seul cet appareil
  sait calculer : cette enveloppe ne se devine pas et n'affaiblit pas le chiffrement.
- Après le premier déverrouillage, les données vivent dans la mémoire de l'application, et chaque
  changement est réécrit chiffré sur le disque aussitôt (fichier temporaire neuf, jamais à travers
  un lien symbolique, puis remplacement).
- La première ouverture après la mise à jour chiffre l'ancienne base (en clair) et la supprime (après
  une coupure au mauvais moment, la suppression est refaite au déverrouillage suivant) ; un
  **nouveau code de secours** est alors affiché une fois (l'ancien ne peut pas servir de clé).
- Les commandes `patrimoine import | demo | export | info` demandent le PIN dans le terminal. Pendant
  que l'application tourne déverrouillée, elle seule tient les données : fais-le depuis
  l'interface, ou arrête-la d'abord.

Limites à connaître :

- Une **sauvegarde exportée** n'est pas chiffrée : range-la en lieu sûr (clé USB à toi, coffre de
  mots de passe…).
- Tant que l'application tourne déverrouillée, les données sont en clair **dans sa mémoire** : un
  programme qui a la main sur ta session Linux pourrait les y lire. Ferme ou verrouille ta session
  ChromeOS quand tu t'éloignes.
- Quelqu'un qui copierait `patrimoine.coffre` **et** `verrou.sqlite` pourrait essayer tous les PIN
  hors de l'application, sans limite d'essais : chaque essai coûte un calcul argon2id volontairement
  lent, mais un PIN n'a qu'un million de valeurs (mesuré : environ un jour et demi pour les essayer
  tous sur un ordinateur à 4 cœurs, quelques heures sur un gros serveur). Le code de secours, lui,
  ne se devine pas.
- Changer de PIN ne change pas la clé des données : une **ancienne copie** de `verrou.sqlite` et
  l'ancien PIN ouvriraient encore le fichier chiffré, même plus récent. Si tu crains qu'on ait copié
  tes fichiers et vu ton ancien code : exporte une sauvegarde, arrête l'application, lance
  `patrimoine verrou reinitialiser`, choisis un nouveau PIN (nouvelle clé), puis **Restaurer une
  sauvegarde**.
- Un programme de ta session peut toujours **effacer** les fichiers ou remettre une ancienne version
  du fichier chiffré (il ne peut pas le lire ni le modifier sans que ça se voie).
- L'ancienne base en clair est supprimée, mais le disque peut en garder des traces jusqu'à ce que la
  place soit réutilisée. Session fermée, ChromeOS chiffre l'ensemble de tes fichiers.

## Connexion sécurisée (cadenas, facultatif)

Chrome écrit « Votre connexion à ce site n'est pas sécurisée » devant **toute** adresse en `http://`,
même `localhost`. Pour Patrimoine, ce n'est pas un danger : `localhost` désigne l'ordinateur
lui-même, le serveur n'écoute que sur 127.0.0.1, et rien ne passe par le réseau. Pour avoir quand
même le cadenas, Patrimoine peut servir la même adresse en `https://` avec son propre certificat :

1. **Réglages → Connexion sécurisée → Activer le cadenas** : Patrimoine crée son certificat.
2. **Télécharger le certificat** : `Patrimoine-certificat.crt` arrive dans les Téléchargements.
3. Dans un nouvel onglet, colle `chrome://certificate-manager` (Chrome ne l'ouvre pas depuis un
   lien), clique sur **Certificats locaux**, puis **Installé par vous** ; en face de **Certificats
   approuvés**, clique sur **Importer** et choisis le fichier. Sur un écran plus ancien : onglet
   **Autorités**, **Importer**, puis coche « Faire confiance à ce certificat pour identifier les
   sites Web ».
4. Reviens dans Patrimoine : **Vérifier et passer en https**. L'application se rouvre à
   `https://localhost:8502`, cadenas compris : déverrouille-la comme d'habitude.

Ensuite, rien d'autre ne change : `http://localhost:8502` (lanceur, favoris, retour de la banque)
reste valable et bascule tout seul en https dès que Chrome reconnaît le certificat ; s'il ne le
reconnaît pas (certificat retiré, autre navigateur), Patrimoine reste simplement en http. La
biométrie déjà enregistrée marche aux deux adresses.

Ce que vaut ce certificat :

- Il ne sert qu'à `localhost` (et 127.0.0.1, ::1) : l'autorité qui l'a signé porte une **contrainte
  de noms**, et Chrome refuse tout certificat qu'elle signerait pour un autre site (vérifié avec
  Chromium).
- La clé de cette autorité est **détruite aussitôt après la signature**, sans jamais être écrite sur
  le disque : personne, pas même Patrimoine, ne peut plus rien signer avec elle.
- La clé du serveur (`https/serveur.key` dans le dossier des données, lisible par toi seul) reste sur
  l'ordinateur ; même copiée, elle ne permet que de se faire passer pour `localhost`.
- Avant de proposer le fichier à importer, Patrimoine vérifie que l'autorité enregistrée est bien la
  sienne, avec ses contraintes : un fichier remplacé par un autre programme est refusé.
- Valable 10 ans. **Désactiver** (même carte) supprime le certificat et revient au http ; tu peux
  aussi retirer « Patrimoine – localhost » des certificats de Chrome (laissé là, il ne sert plus à
  rien). Un nouveau certificat (désactiver puis réactiver) est à importer de nouveau.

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

Dans l'espace client de ta banque, exporte les opérations du compte, puis **Importer un relevé**
dans l'application. Formats lus : **CSV, TSV, Excel (.xlsx) et OFX**.

| Banque | Où trouver l'export |
|---|---|
| Crédit Agricole | Menu **Documents** → « Télécharger l'historique des opérations » → coche le compte → CSV, Excel ou OFX (les trois sont lus). 6 à 12 mois d'historique selon la caisse régionale ; les intitulés varient d'une caisse à l'autre. |
| La Banque Postale | Page du compte → **« Télécharger le détail »** → CSV, TSV ou OFX. Jusqu'à 6 mois. |
| Revolut | Application : le compte → **Relevé** → format **Excel** (le fichier obtenu est un CSV). Les lignes d'épargne (coffres) et des autres devises sont écartées, avec un message. |

Ces chemins viennent des guides publiés par les banques et des sites qui les décrivent : les menus
peuvent changer.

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
- L'ancien format Excel (`.xls`) n'est pas lu : choisir CSV, `.xlsx` ou OFX.
- Pour un même compte, garde le même format d'export d'un mois sur l'autre : les libellés d'un
  OFX et d'un CSV diffèrent, ce qui gênerait la détection des doublons.

Livrets, PEA, assurance-vie, crypto et biens immobiliers sans relevé CSV se saisissent à la main :
une valeur globale (page Comptes) ou ligne par ligne (page Investissements). Chaque mise à jour
est gardée pour l'historique.

## Connexion automatique aux banques (Enable Banking)

Page **Comptes → Configurer la connexion**. Les opérations et les soldes arrivent alors tout seuls,
en lecture seule, par l'API DSP2 de la banque, via **Enable Banking** (agrégateur agréé). Son mode
« restreint » est gratuit pour un usage personnel et non commercial : il ne donne accès qu'aux
comptes que tu as reliés toi-même. GoCardless (ex-Nordigen), l'ancienne solution gratuite,
n'accepte plus de nouvelles inscriptions depuis juillet 2025.

1. Crée un compte sur [enablebanking.com](https://enablebanking.com/cp/applications), puis une
   application avec l'environnement **Production**. Le formulaire demande une description
   (« Tableau de bord personnel de mes comptes, usage non commercial »), une adresse e-mail pour la
   protection des données (la tienne) et deux pages : la politique de confidentialité et les
   conditions d'utilisation de [CONFIDENTIALITE.md](CONFIDENTIALITE.md) (adresses à copier dans
   l'assistant de l'application).
2. Déclare l'adresse de retour `http://localhost:8502/api/banques/retour` (bouton Copier dans
   l'application). Si le panneau exige une adresse en https, déclare la même en https : avec le
   cadenas activé (voir « Connexion sécurisée »), le retour se fait tout seul ; sans lui, après
   l'accord de la banque, la page ne s'affichera pas : colle alors son adresse dans « La banque t'a
   renvoyé vers une page qui ne s'affiche pas ? ».
3. Laisse le panneau créer la clé : le fichier `.pem` (nommé d'après l'identifiant de
   l'application) arrive dans les Téléchargements. Garde-le : il ne peut pas être récupéré.
4. Active le mode gratuit (« Activate by linking accounts ») en reliant **chacune** de tes banques :
   une banque non reliée dans le panneau ne renvoie aucun compte.
5. Dans Patrimoine (**Connecter ma banque**) : dépose le fichier `.pem` (l'identifiant se remplit
   seul), puis choisis la banque,
   choisis-la (Crédit Agricole : ta caisse régionale ; Revolut : essaie Lituanie s'il n'est pas
   listé en France), donne ton accord sur le site de la banque et choisis où ranger chaque compte.
   Un compte déjà alimenté par des relevés peut être choisi : les opérations déjà présentes (même
   montant, dates à 3 jours près) ne sont pas doublées.

Ensuite : synchronisation à l'ouverture de l'application puis toutes les 6 heures tant qu'elle reste
ouverte (les banques limitent à 4 consultations par jour sans toi), et bouton **Synchroniser**.
Seules les opérations comptabilisées sont importées (les opérations en attente peuvent encore
changer). L'accord donné à la banque dure au plus 180 jours : le bouton **Reconnecter** le renouvelle
sans perdre le rangement des comptes.

La clé privée est gardée dans la base chiffrée (voir « Chiffrement des données ») : tu peux
supprimer le fichier `.pem` de tes Téléchargements une fois la connexion configurée. Elle n'est
jamais affichée ni incluse dans les sauvegardes ; les sessions bancaires non plus (après une
restauration, reconnecte la banque).

> Le connecteur suit la documentation publique d'Enable Banking et a été testé contre une fausse
> API qui reproduit ses réponses, pas encore avec une vraie banque. Si une étape échoue, le message
> d'erreur de l'application dit ce qu'Enable Banking a répondu.

## Classement des opérations

Chaque opération reçoit une catégorie : d'abord tes **règles**, puis les marchands français
courants (Monoprix, Uber Eats, SNCF, Free, Netflix, Winamax, Betclic, DGFIP…), puis la catégorie
donnée par la banque dans son export, sinon « Autres dépenses » ou « Autres revenus ».

Pour corriger : clic sur la catégorie d'une opération (page Dépenses). En cochant « classer
aussi toutes les opérations dont le libellé contient… », la correction devient une règle,
appliquée au passé et aux prochains imports. Une correction à la main n'est jamais écrasée.

Les virements vers livrets, PEA ou assurance-vie comptent comme **épargne** (ni dépense ni
revenu) ; un remboursement se déduit des dépenses de sa catégorie ; les gains des sites de paris se
déduisent des mises.

**Virements entre tes propres comptes** (Banque Postale → Crédit Agricole, recharge Revolut…) : ils
apparaissent deux fois, une sortie sur un compte et une entrée sur l'autre. L'application apparie les
deux côtés (même montant, sens opposés, à 5 jours au plus) quand chacun ressemble à un virement : mot
« VIR », « Top-Up »…, ton nom, ou le nom de la banque de l'autre compte. Ils passent alors en
« Virements internes », ni dépense ni revenu (un versement vers un livret suivi reste de l'épargne). Une
dépense et un virement reçu d'un tiers du même montant ne sont pas confondus. Une opération corrigée
à la main ou classée par une de tes règles n'est jamais modifiée.

## Sauvegarde

**Réglages → Exporter une sauvegarde** écrit un fichier JSON de toutes les données (à garder sur
un support à toi) ; **Restaurer une sauvegarde** le recharge. En ligne de commande :
`patrimoine export`. Le fichier n'est **pas chiffré** : range-le en lieu sûr. Il ne contient ni le
verrou, ni la clé Enable Banking, ni les connexions bancaires. Une sauvegarde abîmée est refusée
sans rien modifier.

## Ligne de commande

| Commande | Rôle |
|---|---|
| `patrimoine dashboard` | Lance l'application (http://localhost:8502) et ouvre le navigateur |
| `patrimoine import releve.csv --compte "Compte courant"` | Importe un relevé (compte créé s'il n'existe pas ; `--solde 1234,56` si le fichier ne le donne pas) — demande le PIN |
| `patrimoine demo` | Charge les données de démonstration (refuse s'il y a déjà des relevés importés) — demande le PIN |
| `patrimoine export [fichier.json]` | Écrit une sauvegarde (non chiffrée) — demande le PIN |
| `patrimoine info` | Emplacement des données, nombre de comptes et d'opérations — demande le PIN |
| `patrimoine verrou etat` | État du verrou (PIN actif ou bloqué, biométrie, délai d'inactivité) |
| `patrimoine verrou reinitialiser` | Codes perdus : efface PIN, code de secours, biométrie **et les données chiffrées** (application arrêtée) |
| `pytest` | Lance les tests (formats de banques, classement, calculs, API, verrou et biométrie, connexion sécurisée, connexion Enable Banking contre une fausse API) |

La variable `PATRIMOINE_HOME` change le dossier des données (utile pour essayer sans toucher aux
vraies).

## Architecture

```
src/patrimoine/
  importers/csvbank.py   lecture des relevés CSV, TSV, Excel et OFX (détection du format, des colonnes, des nombres)
  sync/enablebanking.py  connexion automatique (DSP2) : autorisation, sessions, soldes, opérations
  categories.py          catégories et règles de classement
  textutil.py            nettoyage des libellés (« CARTE X1234 13/03 MONOPRIX » -> « Monoprix »)
  store.py               comptes, opérations, règles, budgets, placements, objectifs, sauvegarde
  analytics.py           patrimoine dans le temps, flux du mois, budgets, abonnements, analyse du mois
  demo.py                données de démonstration
  db.py, config.py       bases SQLite (montants en centimes) et emplacement des données
  coffre.py              base chiffrée sur le disque (AES-256-GCM), ouverte en mémoire après déverrouillage
  cadenas.py             certificat https facultatif (autorité limitée à localhost, clé détruite après signature)
  verrou.py              code PIN et code de secours (clé des données enveloppée, argon2id), blocages,
                         sessions, biométrie (WebAuthn)
  web/api.py             API JSON (FastAPI), écoute sur 127.0.0.1
  web/guard.py           garde de toutes les routes : verrou, anti-CSRF, sondes d'autres sites, taille des
                         requêtes, en-têtes de sécurité
  web/verrou_api.py      routes du verrouillage (/api/verrou/…)
  web/aiguillage.py      un seul port pour http et https : chaque connexion est aiguillée selon son 1er octet
  web/static/            interface (HTML, CSS, JavaScript sans bibliothèque, graphiques SVG) ; verrou.js : écran de verrouillage
requirements.lock        dépendances figées avec leurs empreintes (installation vérifiée)
requirements-test.lock   outils de test (pytest), figés de la même façon
tests/                   tests automatiques ; test_audit4.py rejoue les attaques de l'audit de décembre 2026
```

## Prochaines étapes

1. **Essayer la connexion automatique** avec La Banque Postale, le Crédit Agricole et Revolut, et
   ajuster le connecteur aux réponses réelles de leurs API.
2. **Cours en direct** des ETF et cryptos, et import des positions des courtiers qui ont une API
   (Trading 212, Interactive Brokers, Kraken…).
3. **Alertes** (budget presque atteint, prélèvement inhabituel) et **rapport mensuel** rédigé.
