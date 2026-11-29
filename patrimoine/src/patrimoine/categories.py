"""Catégories et classement automatique des opérations.

Chaque catégorie a une nature (`kind`) qui dit comment elle compte :
- `revenu`   : entre dans les revenus du mois ;
- `depense`  : entre dans les dépenses (un remboursement de la même catégorie s'en déduit) ;
- `epargne`  : argent mis de côté (virement vers livret, PEA, assurance-vie…), ni dépense ni revenu ;
- `transfert`: mouvement entre ses propres comptes, ignoré.

Le classement essaie, dans l'ordre : les règles de l'utilisateur, les règles par défaut
(marchands français courants), la catégorie fournie par la banque dans l'export, puis
« Autres dépenses » / « Autres revenus » selon le signe.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from patrimoine.textutil import normalize


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    kind: str      # revenu | depense | epargne | transfert
    icon: str      # nom d'icône de l'interface


CATEGORIES: list[Category] = [
    Category("salaire", "Salaire", "revenu", "briefcase"),
    Category("revenus", "Autres revenus", "revenu", "arrow-down-left"),
    Category("logement", "Logement", "depense", "home"),
    Category("factures", "Énergie & télécom", "depense", "bolt"),
    Category("courses", "Courses", "depense", "cart"),
    Category("restaurants", "Restaurants & sorties", "depense", "fork"),
    Category("transport", "Transport", "depense", "train"),
    Category("shopping", "Shopping", "depense", "bag"),
    Category("abonnements", "Abonnements", "depense", "repeat"),
    Category("loisirs", "Loisirs & culture", "depense", "ticket"),
    Category("sante", "Santé", "depense", "heart"),
    Category("assurances", "Assurances", "depense", "shield"),
    Category("voyages", "Voyages", "depense", "plane"),
    Category("paris", "Paris sportifs & jeux", "depense", "dice"),
    Category("impots", "Impôts & taxes", "depense", "landmark"),
    Category("banque", "Frais bancaires", "depense", "bank"),
    Category("especes", "Retraits d'espèces", "depense", "cash"),
    Category("autres", "Autres dépenses", "depense", "dots"),
    Category("epargne", "Épargne & placements", "epargne", "piggy"),
    Category("virements", "Virements internes", "transfert", "swap"),
]
BY_ID = {c.id: c for c in CATEGORIES}
EXPENSE_IDS = [c.id for c in CATEGORIES if c.kind == "depense"]


def kind(category_id: str) -> str:
    cat = BY_ID.get(category_id)
    return cat.kind if cat else "depense"


def label(category_id: str) -> str:
    cat = BY_ID.get(category_id)
    return cat.label if cat else category_id


# --------------------------------------------------------------------------- règles par défaut
# (motif, catégorie, signe) ; signe "+" = seulement les crédits, "-" = seulement les débits.
# Un motif est une suite de mots entiers ; « * » final = début de mot (« PHARMA* »).
_DEFAULTS: list[tuple[str, str, str | None]] = [
    # revenus
    ("SALAIRE", "salaire", "+"), ("SALAIRES", "salaire", "+"), ("PAIE", "salaire", "+"), ("PAYE", "salaire", "+"),
    ("REMUNERATION", "salaire", "+"), ("TRAITEMENT", "salaire", "+"), ("FRANCE TRAVAIL", "revenus", "+"),
    ("POLE EMPLOI", "revenus", "+"), ("CAF", "revenus", "+"), ("CPAM", "revenus", "+"), ("AMELI", "revenus", "+"),
    ("REMBOURSEMENT", "revenus", "+"), ("REMB", "revenus", "+"), ("INTERETS", "revenus", "+"),
    ("VINTED", "revenus", "+"), ("LEBONCOIN", "revenus", "+"),
    # épargne & placements (vers ses comptes d'épargne et d'investissement)
    ("LIVRET", "epargne", None), ("LIVRET A", "epargne", None), ("LDDS", "epargne", None), ("LEP", "epargne", None),
    ("PEL", "epargne", None), ("PEA", "epargne", None), ("ASSURANCE VIE", "epargne", None),
    ("PER", "epargne", "-"), ("VIR EPARGNE", "epargne", None), ("VIREMENT EPARGNE", "epargne", None),
    ("COMPTE EPARGNE", "epargne", None), ("VERSEMENT", "epargne", "-"),
    ("BOURSE DIRECT", "epargne", None), ("TRADING 212", "epargne", None), ("TRADE REPUBLIC", "epargne", None),
    ("DEGIRO", "epargne", None), ("BOURSOBANK BOURSE", "epargne", None), ("LINXEA", "epargne", None),
    ("YOMONI", "epargne", None), ("NALO", "epargne", None), ("RAMIFY", "epargne", None), ("GOODVEST", "epargne", None),
    ("KRAKEN", "epargne", None), ("BINANCE", "epargne", None), ("COINBASE", "epargne", None),
    ("BITSTACK", "epargne", None), ("BITPANDA", "epargne", None), ("SCPI", "epargne", None),
    # virements internes
    ("VIR INTERNE", "virements", None), ("VIREMENT INTERNE", "virements", None),
    ("CPTE A CPTE", "virements", None), ("COMPTE A COMPTE", "virements", None),
    ("MOUVEMENT INTERNE", "virements", None), ("ALIMENTATION COMPTE", "virements", None),
    # logement
    ("LOYER", "logement", "-"), ("SYNDIC", "logement", "-"), ("FONCIA", "logement", "-"), ("NEXITY", "logement", "-"),
    ("CHARGES LOCATIVES", "logement", "-"), ("CREDIT IMMOBILIER", "logement", "-"), ("ECHEANCE PRET", "logement", "-"),
    ("PRET IMMO*", "logement", "-"), ("LEROY MERLIN", "logement", "-"), ("CASTORAMA", "logement", "-"),
    ("BRICO*", "logement", "-"), ("ACTION LOGEMENT", "logement", None),
    # énergie & télécom
    ("EDF", "factures", "-"), ("ENGIE", "factures", "-"), ("TOTALENERGIES ELEC*", "factures", "-"),
    ("TOTAL ENERGIES ELEC*", "factures", "-"), ("EKWATEUR", "factures", "-"), ("ENI", "factures", "-"),
    ("MINT ENERGIE", "factures", "-"), ("OHM ENERGIE", "factures", "-"), ("VEOLIA", "factures", "-"),
    ("SUEZ", "factures", "-"), ("EAU DE PARIS", "factures", "-"), ("ORANGE", "factures", "-"),
    ("SOSH", "factures", "-"), ("SFR", "factures", "-"), ("RED BY SFR", "factures", "-"), ("FREE", "factures", "-"),
    ("FREE MOBILE", "factures", "-"), ("FREE TELECOM", "factures", "-"), ("BOUYGUES", "factures", "-"),
    ("B AND YOU", "factures", "-"), ("PRIXTEL", "factures", "-"), ("SYMA", "factures", "-"),
    # courses
    ("CARREFOUR", "courses", None), ("CARREFOUR CITY", "courses", None), ("CARREFOUR MARKET", "courses", None),
    ("LECLERC", "courses", None), ("E LECLERC", "courses", None), ("AUCHAN", "courses", None),
    ("INTERMARCHE", "courses", None), ("LIDL", "courses", None), ("ALDI", "courses", None),
    ("MONOPRIX", "courses", None), ("MONOP", "courses", None), ("FRANPRIX", "courses", None),
    ("CASINO", "courses", None), ("SUPER U", "courses", None), ("HYPER U", "courses", None), ("U EXPRESS", "courses", None),
    ("SYSTEME U", "courses", None), ("PICARD", "courses", None), ("BIOCOOP", "courses", None),
    ("NATURALIA", "courses", None), ("GRAND FRAIS", "courses", None), ("NETTO", "courses", None),
    ("SPAR", "courses", None), ("G20", "courses", None), ("LA VIE CLAIRE", "courses", None),
    ("COLRUYT", "courses", None), ("CORA", "courses", None), ("MATCH", "courses", None),
    ("BOULANGERIE", "courses", None), ("BOUCHERIE", "courses", None), ("PRIMEUR", "courses", None),
    ("MARCHE", "courses", None), ("CARREFOUR DRIVE", "courses", None), ("LEADER PRICE", "courses", None),
    # restaurants & sorties
    ("UBER EATS", "restaurants", None), ("UBEREATS", "restaurants", None), ("DELIVEROO", "restaurants", None),
    ("JUST EAT", "restaurants", None), ("JUSTEAT", "restaurants", None), ("MCDONALD*", "restaurants", None),
    ("MC DONALD*", "restaurants", None), ("BURGER KING", "restaurants", None), ("KFC", "restaurants", None),
    ("STARBUCKS", "restaurants", None), ("PRET A MANGER", "restaurants", None),
    ("RESTAURANT", "restaurants", None), ("RESTO", "restaurants", None), ("BRASSERIE", "restaurants", None),
    ("BISTROT", "restaurants", None), ("BISTRO", "restaurants", None), ("CAFE", "restaurants", None),
    ("BAR", "restaurants", None), ("PIZZ*", "restaurants", None), ("SUSHI*", "restaurants", None),
    ("KEBAB", "restaurants", None), ("CREPERIE", "restaurants", None), ("FIVE GUYS", "restaurants", None),
    ("BIG MAMMA", "restaurants", None), ("O TACOS", "restaurants", None), ("COLUMBUS", "restaurants", None),
    ("SODEXO", "restaurants", None), ("SWILE", "restaurants", None),
    # transport
    ("SNCF", "transport", None), ("SNCF CONNECT", "transport", None), ("OUIGO", "transport", None),
    ("TRAINLINE", "transport", None), ("RATP", "transport", None), ("NAVIGO", "transport", None),
    ("IMAGINE R", "transport", None), ("TCL", "transport", None), ("TISSEO", "transport", None),
    ("UBER", "transport", None), ("BOLT", "transport", None), ("HEETCH", "transport", None),
    ("G7", "transport", None), ("TAXI", "transport", None), ("BLABLACAR", "transport", None),
    ("LIME", "transport", None), ("DOTT", "transport", None), ("TIER", "transport", None), ("VELIB", "transport", None),
    ("TOTAL", "transport", "-"), ("TOTALENERGIES", "transport", "-"), ("ESSO", "transport", "-"),
    ("SHELL", "transport", "-"), ("AVIA", "transport", "-"), ("STATION", "transport", "-"),
    ("CARBURANT", "transport", "-"), ("PEAGE", "transport", "-"), ("VINCI AUTOROUTES", "transport", "-"),
    ("SANEF", "transport", "-"), ("APRR", "transport", "-"), ("ASF", "transport", "-"), ("PARKING", "transport", "-"),
    ("INDIGO", "transport", "-"), ("SAEMES", "transport", "-"), ("GETAROUND", "transport", None),
    ("FLIXBUS", "transport", None), ("FREE NOW", "transport", None), ("BLABLACAR BUS", "transport", None),
    # shopping
    ("AMAZON", "shopping", None), ("AMZN", "shopping", None), ("FNAC", "shopping", None), ("DARTY", "shopping", None),
    ("BOULANGER", "shopping", None), ("CDISCOUNT", "shopping", None), ("ZALANDO", "shopping", None),
    ("ZARA", "shopping", None), ("H M", "shopping", None), ("HM", "shopping", None), ("UNIQLO", "shopping", None),
    ("KIABI", "shopping", None), ("CELIO", "shopping", None), ("DECATHLON", "shopping", None),
    ("IKEA", "shopping", None), ("SEPHORA", "shopping", None), ("NOCIBE", "shopping", None),
    ("ACTION", "shopping", None), ("APPLE STORE", "shopping", None), ("ALIEXPRESS", "shopping", None),
    ("SHEIN", "shopping", None), ("TEMU", "shopping", None), ("ETSY", "shopping", None), ("GALERIES LAFAYETTE", "shopping", None),
    ("PRINTEMPS", "shopping", None), ("BHV", "shopping", None), ("VINTED", "shopping", "-"), ("LEBONCOIN", "shopping", "-"),
    ("CULTURA", "shopping", None), ("MAISONS DU MONDE", "shopping", None), ("JULES", "shopping", None),
    # abonnements
    ("NETFLIX", "abonnements", None), ("SPOTIFY", "abonnements", None), ("DEEZER", "abonnements", None),
    ("DISNEY PLUS", "abonnements", None), ("DISNEYPLUS", "abonnements", None), ("CANAL", "abonnements", None),
    ("CANALPLUS", "abonnements", None), ("AMAZON PRIME", "abonnements", None), ("PRIME VIDEO", "abonnements", None),
    ("APPLE COM BILL", "abonnements", None), ("ITUNES", "abonnements", None), ("ICLOUD", "abonnements", None),
    ("GOOGLE STORAGE", "abonnements", None), ("GOOGLE ONE", "abonnements", None), ("YOUTUBE*", "abonnements", None),
    ("AUDIBLE", "abonnements", None), ("ADOBE", "abonnements", None), ("MICROSOFT", "abonnements", None),
    ("DROPBOX", "abonnements", None), ("OPENAI", "abonnements", None), ("CHATGPT", "abonnements", None),
    ("ANTHROPIC", "abonnements", None), ("CLAUDE AI", "abonnements", None), ("PARAMOUNT", "abonnements", None),
    ("MOLOTOV", "abonnements", None), ("DAZN", "abonnements", None),
    ("BEIN", "abonnements", None), ("BASIC FIT", "abonnements", None), ("FITNESS PARK", "abonnements", None),
    ("ON AIR", "abonnements", None), ("NEONESS", "abonnements", None), ("KEEP COOL", "abonnements", None),
    ("CLASSPASS", "abonnements", None), ("LE MONDE", "abonnements", None), ("MEDIAPART", "abonnements", None),
    ("CAIRN", "abonnements", None), ("PLAYSTATION PLUS", "abonnements", None), ("XBOX", "abonnements", None),
    ("NINTENDO", "loisirs", None),
    # loisirs & culture
    ("UGC", "loisirs", None), ("PATHE", "loisirs", None), ("GAUMONT", "loisirs", None), ("MK2", "loisirs", None),
    ("CINEMA", "loisirs", None), ("CINE", "loisirs", None), ("FNAC SPECTACLES", "loisirs", None),
    ("TICKETMASTER", "loisirs", None), ("SEETICKETS", "loisirs", None), ("DICE", "loisirs", None),
    ("STEAM*", "loisirs", None), ("PLAYSTATION", "loisirs", None), ("EPIC GAMES", "loisirs", None),
    ("MUSEE", "loisirs", None), ("THEATRE", "loisirs", None), ("CONCERT", "loisirs", None),
    ("BOWLING", "loisirs", None), ("ESCAPE", "loisirs", None), ("PISCINE", "loisirs", None),
    ("LIBRAIRIE", "loisirs", None), ("GIBERT", "loisirs", None),
    # santé
    ("PHARMACIE", "sante", None), ("PHARMA*", "sante", None), ("MEDECIN", "sante", None), ("DOCTEUR", "sante", None), ("DR", "sante", "-"),
    ("DOCTOLIB", "sante", None), ("DENTISTE", "sante", None), ("OPTIC*", "sante", None),
    ("OPTIQUE", "sante", None), ("LABORATOIRE", "sante", None), ("LABO", "sante", None), ("HOPITAL", "sante", None),
    ("CLINIQUE", "sante", None), ("KINE*", "sante", None), ("OSTEO*", "sante", None),
    # assurances
    ("MAIF", "assurances", "-"), ("MACIF", "assurances", "-"), ("MAAF", "assurances", "-"), ("MATMUT", "assurances", "-"),
    ("GMF", "assurances", "-"), ("AXA", "assurances", "-"), ("ALLIANZ", "assurances", "-"), ("GROUPAMA", "assurances", "-"),
    ("GENERALI", "assurances", "-"), ("ALAN", "assurances", "-"), ("LUKO", "assurances", "-"), ("LOVYS", "assurances", "-"),
    ("ACHEEL", "assurances", "-"), ("LEOCARE", "assurances", "-"), ("HARMONIE MUTUELLE", "assurances", "-"),
    ("MGEN", "assurances", "-"), ("MUTUELLE", "assurances", "-"), ("ASSURANCE", "assurances", "-"),
    ("PACIFICA", "assurances", "-"), ("CARDIF", "assurances", "-"),
    # voyages
    ("AIRBNB", "voyages", None), ("BOOKING", "voyages", None), ("HOTEL*", "voyages", None), ("EXPEDIA", "voyages", None),
    ("AIR FRANCE", "voyages", None), ("EASYJET", "voyages", None), ("RYANAIR", "voyages", None),
    ("TRANSAVIA", "voyages", None), ("VUELING", "voyages", None), ("VOLOTEA", "voyages", None),
    ("LUFTHANSA", "voyages", None), ("HOPPER", "voyages", None), ("CLUB MED", "voyages", None),
    ("ABRITEL", "voyages", None), ("ACCOR", "voyages", None), ("IBIS", "voyages", None),
    # paris sportifs & jeux d'argent (mises et gains)
    ("WINAMAX", "paris", None), ("BETCLIC", "paris", None), ("UNIBET", "paris", None), ("PMU", "paris", None),
    ("FDJ", "paris", None), ("FRANCAISE DES JEUX", "paris", None), ("PARIONS SPORT", "paris", None),
    ("PARIONSSPORT", "paris", None), ("ZEBET", "paris", None), ("NETBET", "paris", None), ("BWIN", "paris", None),
    ("POKERSTARS", "paris", None), ("GENYBET", "paris", None), ("VBET", "paris", None), ("FEELINGBET", "paris", None),
    ("OLYBET", "paris", None), ("BARRIERE BET", "paris", None), ("PARTOUCHE", "paris", None),
    # impôts & taxes
    ("DGFIP", "impots", "-"), ("IMPOT", "impots", "-"), ("IMPOTS", "impots", "-"), ("TRESOR PUBLIC", "impots", "-"),
    ("FINANCES PUBLIQUES", "impots", "-"), ("TAXE", "impots", "-"), ("ANTAI", "impots", "-"), ("AMENDE", "impots", "-"),
    ("URSSAF", "impots", "-"),
    # frais bancaires
    ("FRAIS", "banque", "-"), ("COMMISSION", "banque", "-"), ("COTISATION CARTE", "banque", "-"),
    ("COTIS CARTE", "banque", "-"), ("COTISATION OFFRE", "banque", "-"), ("AGIOS", "banque", "-"),
    ("INTERETS DEBITEURS", "banque", "-"), ("OFFRE GROUPEE", "banque", "-"), ("TENUE DE COMPTE", "banque", "-"),
    # espèces
    ("RETRAIT", "especes", "-"), ("RETRAIT DAB", "especes", "-"), ("DAB", "especes", "-"), ("GAB", "especes", "-"),
    ("ATM", "especes", "-"),
]

# Indices tirés de la catégorie que donne la banque dans son export (Boursorama, Caisse d'Épargne…).
_BANK_HINTS: list[tuple[str, str]] = [
    ("salaire", "salaire"), ("revenu", "revenus"), ("remboursement", "revenus"), ("allocation", "revenus"),
    ("epargne", "epargne"), ("placement", "epargne"), ("mouvement interne", "virements"),
    ("virement interne", "virements"), ("retrait", "especes"), ("espece", "especes"),
    ("frais bancaire", "banque"), ("banque", "banque"), ("alimentation", "courses"), ("supermarche", "courses"),
    ("course", "courses"), ("restaurant", "restaurants"), ("restauration", "restaurants"), ("bar", "restaurants"),
    ("transport", "transport"), ("carburant", "transport"), ("vehicule", "transport"), ("auto", "transport"),
    ("logement", "logement"), ("loyer", "logement"), ("habitation", "logement"), ("energie", "factures"),
    ("electricite", "factures"), ("gaz", "factures"), ("eau", "factures"), ("telecom", "factures"),
    ("telephon", "factures"), ("internet", "factures"), ("abonnement", "abonnements"), ("loisir", "loisirs"),
    ("sport", "loisirs"), ("culture", "loisirs"), ("sortie", "restaurants"), ("voyage", "voyages"),
    ("vacance", "voyages"), ("hotel", "voyages"), ("sante", "sante"), ("medical", "sante"), ("pharmac", "sante"),
    ("impot", "impots"), ("taxe", "impots"), ("assurance", "assurances"), ("mutuelle", "assurances"),
    ("shopping", "shopping"), ("habillement", "shopping"), ("vetement", "shopping"), ("multimedia", "shopping"),
    ("equipement", "shopping"), ("achat", "shopping"), ("jeu", "paris"), ("pari", "paris"),
]


@dataclass(frozen=True)
class Rule:
    pattern: str
    category: str
    sign: str | None = None     # "+", "-" ou None
    user: bool = False
    id: int | None = None


def compile_pattern(pattern: str) -> re.Pattern:
    """« UBER EATS » -> mots entiers ; « PHARMA* » -> début de mot."""
    prefix = pattern.strip().endswith("*")
    words = normalize(pattern.rstrip("*")).split()
    if not words:
        return re.compile(r"(?!x)x")   # ne correspond à rien
    body = r"\s+".join(re.escape(w) for w in words)
    return re.compile(rf"(?<![A-Z0-9]){body}" + ("" if prefix else r"(?![A-Z0-9])"))


DEFAULT_RULES: list[Rule] = [Rule(p, c, s) for p, c, s in _DEFAULTS]


class Categorizer:
    """Classe une opération ; les règles les plus longues (les plus précises) passent en premier,
    celles de l'utilisateur avant celles par défaut."""

    def __init__(self, user_rules: list[Rule] | None = None):
        def order(rules):
            return sorted(rules, key=lambda r: -len(normalize(r.pattern.rstrip("*"))))
        self._rules = [(r, compile_pattern(r.pattern)) for r in order(user_rules or [])]
        self._rules += [(r, compile_pattern(r.pattern)) for r in order(DEFAULT_RULES)]

    def categorize(self, text: str, amount_cents: int, bank_category: str = "") -> tuple[str, str]:
        """Renvoie (catégorie, origine) ; origine = « regle » (règle de l'utilisateur) ou « auto »."""
        norm = normalize(text)
        for rule, rx in self._rules:
            if rule.sign == "+" and amount_cents <= 0:
                continue
            if rule.sign == "-" and amount_cents >= 0:
                continue
            if rx.search(norm):
                return rule.category, ("regle" if rule.user else "auto")
        hint = bank_hint(bank_category, amount_cents)
        if hint:
            return hint, "auto"
        return ("revenus" if amount_cents > 0 else "autres"), "auto"


def bank_hint(bank_category: str, amount_cents: int) -> str | None:
    text = normalize(bank_category).lower()
    if not text:
        return None
    words = text.split()
    for key, cat in _BANK_HINTS:
        if " " in key:
            if key in text:
                found = cat
                break
        elif any(w.startswith(key) for w in words):
            found = cat
            break
    else:
        return None
    # une catégorie de dépense donnée à un crédit reste une dépense (remboursement), sauf revenus
    if kind(found) == "revenu" and amount_cents < 0:
        return None
    return found
