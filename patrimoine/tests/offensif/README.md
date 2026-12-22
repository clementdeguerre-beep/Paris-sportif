# Bancs offensifs (red team) de Patrimoine

Ces programmes **attaquent Patrimoine** pour vérifier qu'il résiste. Ils rejouent, contre une instance **locale et
jetable** lancée sur le moment, les attaques des audits et des tours de red team : API sans code PIN, CSRF, DNS
rebinding, force brute du PIN et du code de secours, injections (SQL, HTML/XSS), imports piégés (ReDoS, bombe XML,
XXE), slowloris, chiffrement au repos (vol de fichiers, retour en arrière, force brute hors ligne), horloge (sauter
les attentes du verrou), et les parcours dans un vrai navigateur (verrouillage, cadenas https, retour de banque,
confirmations).

> **Tout est local.** Aucune donnée réelle, aucun service tiers : la « banque » est `fake_eb.py` (serveur local),
> les données sont fictives et effacées à chaque lancement, les clés (RSA/EC, certificats) sont tirées au hasard dans
> le code, et chaque instance de test n'écoute que sur `127.0.0.1`. Ne jamais pointer ces bancs vers un serveur de
> production, une vraie banque ou les données d'un vrai utilisateur.

Chaque attaque affiche **RÉUSSIE** (la faille existe), **échouée** (l'application résiste) ou **LIMITE** (réussie
mais acceptée et documentée dans le README de Patrimoine, par ex. l'accès aux fichiers par quelqu'un qui tient déjà
la session). L'objectif : **0 RÉUSSIE**, les seules limites étant celles déjà connues.

## Lancer

Depuis `patrimoine/`, avec les dépendances installées (voir le README principal ; `pip install --require-hashes -r
requirements.lock` puis `pip install --no-deps -e .`) et **Node.js** disponible pour les parcours navigateur :

```bash
source .venv/bin/activate      # pour que « python » soit celui du projet
bash tests/offensif/lancer.sh              # tout
bash tests/offensif/lancer.sh banc1 verrou # seulement certaines cibles
```

Cibles : `banc1 banc2 banc3 banc4 banc5 horloge verrou https interface` (et `navig` = les trois parcours navigateur).
Le lanceur démarre lui-même les instances de test, les attaque, puis les arrête. Il rend un code de sortie non nul
si une attaque a réussi ou si un parcours a une vérification en échec.

Réglages par variables d'environnement (facultatif) :

- `OFFENSIF_PY` : l'interpréteur Python à utiliser (défaut : `python3`/`python`).
- `OFFENSIF_TMP` : dossier des données jetables et des journaux (défaut : un dossier temporaire neuf).
- `OFFENSIF_PORT_BASE` : premier port utilisé (défaut : 8540 ; les bancs prennent `base`…`base+9`).

## Ce que contient chaque fichier

| Fichier | Rôle |
|---|---|
| `commun.py` | Outils communs : repérage du dépôt, dossier jetable, démarrage/arrêt d'une instance de test. |
| `fake_eb.py` | Fausse API Enable Banking **piégée** (locale) : noms et montants hostiles, pour les bancs n° 3. |
| `banc1.py` | A1–A18 : secrets exposés, accès sans PIN, CSRF, rebinding, force brute, injections SQL, en-têtes. |
| `banc2.py` | A19–A20 : sonde depuis un autre site, imports très volumineux. |
| `banc3.py` | A21–A31 : données tierces piégées (banque, relevé), retour de banque, chemins et protocole. |
| `banc4.py` | E1–E12 : chiffrement au repos (vol de fichiers, altération, retour en arrière, force brute hors ligne). |
| `banc5.py` | G1–G8 : sauvegarde piégée, schémas non stricts, ReDoS, bombe XML/XXE, slowloris. |
| `horloge.py` | H1–H5 : sauter les attentes du verrou en changeant l'heure (boîte blanche, horloge monotone). |
| `navigateur/verrou.js` | Parcours complet du verrouillage dans Chromium (pavé PIN, biométrie virtuelle, inactivité…). |
| `navigateur/https.js` | Cadenas `https://localhost` de bout en bout (certificat, import, bascule, désactivation). |
| `navigateur/retour.js` | Retour de la banque (accord, refus, adresse rejouée) après déverrouillage. |
| `navigateur/interface.js` | Confirmations dans l'interface (démo, suppression de compte) après la fenêtre de reconfirmation. |
| `navigateur/xss.js` | A30–A31 : HTML tiers injecté dans les pages/fenêtres ; message imposé par une autre page. |
| `navigateur/xss_sauvegarde.js` | G1 côté navigateur : HTML d'une sauvegarde piégée inséré dans la page / exécuté. |
| `navigateur/commun.js` | Outils communs aux parcours : chemins, démarrage/arrêt d'une instance de test. |
| `lancer.sh` | Orchestrateur : démarre les instances, enchaîne les bancs et les parcours, fait le bilan. |

Ces bancs sont **complémentaires** de `tests/test_audit4.py`, qui rejoue les mêmes vecteurs en pytest (sans
navigateur) dans la CI. Ici, on attaque une vraie instance lancée en sous-processus, et un vrai navigateur.
