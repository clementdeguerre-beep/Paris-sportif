"""Nettoyage des libellés bancaires.

Les libellés des banques françaises sont pleins de bruit : « CARTE X1234 13/03 MONOPRIX
PARIS 15 », « PRLV SEPA FREE MOBILE », « VIR SEPA RECU /DE ACME SAS /MOTIF SALAIRE ».
On en tire :
- `normalize` : majuscules sans accents ni ponctuation, pour comparer et chercher ;
- `merchant_tokens` : les mots utiles (sans « CB », « PRLV SEPA », numéros de carte, dates) ;
- `merchant_key` : une clé courte pour regrouper les opérations d'un même marchand ;
- `pretty_label` : un libellé lisible pour l'interface (« Monoprix Paris »).
"""
from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^A-Z0-9]+")

# Mots de service placés en tête des libellés (mode de paiement, sens du virement…).
_PREFIX_WORDS = {
    "CB", "CARTE", "PAIEMENT", "PAIEMT", "PAR", "ACHAT", "ACHATS", "FACTURE", "FACT", "PRLV", "PRELEVEMENT",
    "PRELEV", "SEPA", "EUROPEEN", "VIR", "VIREMENT", "VIRT", "INST", "INSTANTANE", "RECU", "RECUS", "EMIS",
    "EMIS", "DE", "DU", "DES", "A", "AU", "AUX", "EN", "FAVEUR", "ECHEANCE", "ECH", "SOUS", "TIP",
    "PERMANENT", "DEBIT", "CREDIT", "OPERATION", "CHEQUE", "CHQ", "REMISE", "AVOIR", "RETRAIT",
    "DAB", "GAB", "PAYPAL", "SUMUP", "ZETTLE", "IZETTLE", "STRIPE", "N", "LE", "LA", "LES", "ET", "VERS",
    "POUR", "CHEZ",
}
# Marqueurs de structure, retirés où qu'ils soient (« /MOTIF SALAIRE », « REF 1234 »).
_STRUCTURAL = {"MOTIF", "REF", "REFERENCE", "ID", "MANDAT", "BENEF", "BENEFICIAIRE", "DONNEUR", "ORDRE", "NO",
               "RUM", "ICS", "LIB", "INFO", "INFOS", "DATE", "NUM", "NUMERO"}
# Jetons à ignorer partout : numéros de carte, dates, références.
_NOISE = [
    re.compile(r"^X+\d+$"),            # X1234
    re.compile(r"^\d+X+\d*$"),         # 4974XXXX1234
    re.compile(r"^\d+$"),              # 130324, 15, 2024
    re.compile(r"^[A-Z]?\d{3,}[A-Z0-9]*$"),  # F12345, 1234ABC
    re.compile(r"^(?:[A-Z]{2}\d{2}[A-Z0-9]{8,})$"),  # IBAN
]
_MONTHS = {"JAN", "FEV", "FEVR", "MAR", "MARS", "AVR", "MAI", "JUIN", "JUIL", "AOU", "AOUT", "SEP", "SEPT",
           "OCT", "NOV", "DEC", "JANV", "JANVIER", "FEVRIER", "AVRIL", "JUILLET", "SEPTEMBRE", "OCTOBRE",
           "NOVEMBRE", "DECEMBRE"}


def strip_accents(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def normalize(text: str | None) -> str:
    """« Café du Marché 13/03 » -> « CAFE DU MARCHE 13 03 »."""
    if not text:
        return ""
    return _NON_ALNUM.sub(" ", strip_accents(str(text)).upper()).strip()


def clean_spaces(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _is_noise(token: str) -> bool:
    return any(p.match(token) for p in _NOISE)


def merchant_tokens(label: str) -> list[str]:
    base = [t for t in normalize(label).split() if not _is_noise(t) and t not in _STRUCTURAL]
    tokens = list(base)
    # retire les mots de service en tête (« PRLV SEPA », « CARTE », « VIR SEPA RECU DE »…)
    while tokens and tokens[0] in _PREFIX_WORDS:
        tokens.pop(0)
    if not tokens:   # libellé fait uniquement de mots de service : on les garde
        tokens = base
    # un mois écrit en lettres juste après le marchand (« SALAIRE NOV ») n'aide pas à regrouper
    return [t for i, t in enumerate(tokens) if not (i > 0 and t in _MONTHS)]


def merchant_key(label: str) -> str:
    """Clé de regroupement : les deux premiers mots utiles (« NETFLIX COM », « FREE MOBILE »)."""
    return " ".join(merchant_tokens(label)[:2])


def suggested_pattern(label: str) -> str:
    """Motif proposé pour une règle de catégorie : le premier mot utile, ou les deux premiers
    s'il est court (« UBER EATS », « FREE MOBILE »)."""
    tokens = merchant_tokens(label)
    if not tokens:
        return ""
    if len(tokens[0]) <= 4 and len(tokens) > 1:
        return " ".join(tokens[:2])
    return tokens[0]


_SMALL = {"DE", "DU", "DES", "LA", "LE", "LES", "ET", "EN", "AU", "AUX", "SUR", "D", "L"}
_KEEP_UPPER = {"SNCF", "RATP", "EDF", "SFR", "MAIF", "MACIF", "MAAF", "GMF", "AXA", "CAF", "CPAM", "DGFIP",
               "FDJ", "PMU", "UGC", "IKEA", "HM", "BNP", "LCL", "TCL", "KFC", "PEA", "CTO", "LDDS", "LEP",
               "PER", "SAS", "SARL", "SA", "SCI", "DAB", "GAB", "TV", "BHV", "IBM", "APRR", "SANEF", "TER",
               "TGV", "BP", "ETF", "USA", "UK", "EU", "VTC", "PV", "ANTAI"}


def pretty_label(label: str, max_words: int = 4) -> str:
    """« CARTE X1234 13/03 MONOPRIX PARIS 15 » -> « Monoprix Paris »."""
    tokens = merchant_tokens(label)[:max_words]
    if not tokens:
        return clean_spaces(label)[:60]
    words = []
    for i, t in enumerate(tokens):
        if t in _KEEP_UPPER:
            words.append(t)
        elif i > 0 and t in _SMALL:
            words.append(t.lower())
        elif t == "COM" and i > 0:
            words[-1] = words[-1] + ".com"
            continue
        else:
            words.append(t.capitalize())
    return " ".join(words)
