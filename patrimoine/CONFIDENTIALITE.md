# Patrimoine — confidentialité et conditions d'utilisation

Patrimoine est un tableau de bord de finances personnelles qu'une personne installe et utilise
**pour elle-même, sur son propre ordinateur**. Ce n'est pas un service proposé à d'autres
personnes : il n'y a ni compte utilisateur, ni serveur en ligne, ni activité commerciale.

Ce document sert de politique de confidentialité et de conditions d'utilisation pour
l'application déclarée chez Enable Banking (connexion des comptes bancaires en lecture seule).

## Politique de confidentialité

**Responsable** : la personne qui a installé Patrimoine et créé l'application chez Enable Banking,
pour ses propres comptes. Contact : l'adresse e-mail indiquée lors de cette création.

**Données concernées** : uniquement celles des comptes que cette personne relie elle-même :
identité des comptes (nom, IBAN), soldes et opérations (date, montant, libellé).

**Finalité** : suivre ses propres finances (patrimoine, dépenses, budgets, objectifs). Aucune
autre utilisation : ni publicité, ni profilage, ni revente.

**Où vont les données** : la banque les transmet à Enable Banking (prestataire agréé pour
l'accès aux comptes au titre de la directive européenne sur les services de paiement, DSP2), qui
les transmet à Patrimoine sur l'ordinateur de la personne. Elles y sont enregistrées dans une base
locale (`~/.local/share/patrimoine`), lisible par cette seule personne et chiffrée (AES-256-GCM,
clé ouverte seulement par son code PIN ou son code de secours). Elles ne sont envoyées à personne
d'autre.

**Protection locale** : l'interface est verrouillée par un code PIN, qui n'est jamais enregistré (il
sert à ouvrir la clé des données, par dérivation argon2id). La biométrie éventuelle reste dans
l'appareil de la personne :
Patrimoine n'en garde qu'une clé publique, jamais d'image ni d'empreinte ; quand l'appareil le
permet, il lui demande en plus un secret calculé après la reconnaissance (jamais enregistré), qui
ouvre la clé des données après un redémarrage. Cinq codes PIN erronés bloquent le PIN et verrouillent
tous les onglets ouverts.
Le serveur n'écoute que sur l'ordinateur (127.0.0.1) et refuse les requêtes envoyées par
d'autres sites ouverts dans le navigateur. Les échanges entre le navigateur et Patrimoine restent
dans l'ordinateur ; ils peuvent en plus être chiffrés (https) avec un certificat propre à
Patrimoine, valable seulement pour localhost.

**Durée** : tant que la personne les garde. L'accord donné à la banque dure au plus 180 jours ;
il peut être retiré à tout moment, dans Patrimoine (« Retirer » la connexion), dans le panneau
d'Enable Banking ou auprès de la banque. Les données locales s'effacent depuis Patrimoine
(Réglages → Tout effacer).

**Droits** : la personne concernée et la responsable du traitement étant la même personne, elle
exerce elle-même ses droits d'accès, de rectification et d'effacement sur ses données.

## Conditions d'utilisation

- Patrimoine est utilisé à titre personnel et non commercial, uniquement pour les comptes de la
  personne qui l'a installé.
- L'accès aux comptes se fait en lecture seule : Patrimoine ne peut ni effectuer de virement ni
  modifier quoi que ce soit à la banque.
- Le logiciel est fourni tel quel, sans garantie : les chiffres affichés (patrimoine, budgets,
  projections) sont indicatifs et ne constituent pas un conseil financier.
