"""Lecture des relevés CSV des banques.

Les exports varient beaucoup d'une banque à l'autre ; tout est détecté à partir du contenu :
- encodage (UTF-8, avec ou sans BOM, sinon Windows-1252 comme Crédit Agricole ou LCL) ;
- séparateur (`;` chez les banques françaises, `,` chez Revolut ou N26, tabulation…) ;
- lignes d'en-tête parasites avant le tableau (numéro de compte, « Solde au … ») ;
- colonnes : date d'opération (plutôt que date de valeur), libellé, montant unique ou
  colonnes Débit / Crédit séparées, frais, solde, statut, catégorie de la banque ;
- format des nombres (« -1 234,56 », « 1.234,56 », « -23.45 », « 12,50 € ») et des dates
  (« 14/03/2024 », « 14/03/24 », « 2024-03-14 10:23:45 », « 20240314 ») ;
- fichiers sans ligne d'en-tête (LCL) : colonnes devinées d'après les valeurs.

Les colonnes devinées peuvent être corrigées par l'utilisateur (`mapping`).
Les exports Excel (.xlsx) et OFX sont lus aussi : le Crédit Agricole propose Excel par défaut,
La Banque Postale et le Crédit Agricole proposent OFX.
"""
from __future__ import annotations

import csv
import html
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from statistics import mean

from patrimoine.textutil import clean_spaces, normalize

ROLES = ("date", "label", "label_extra", "amount", "debit", "credit", "fee", "balance", "state", "bank_category",
         "product", "currency")
ROLE_LABELS = {
    "date": "Date", "label": "Libellé", "label_extra": "Détail du libellé", "amount": "Montant",
    "debit": "Débit", "credit": "Crédit", "fee": "Frais", "balance": "Solde", "state": "Statut",
    "bank_category": "Catégorie de la banque", "product": "Produit", "currency": "Devise",
}
SKIP_STATES = {"REVERTED", "DECLINED", "FAILED", "PENDING", "ANNULE", "ANNULEE", "REFUSE", "REFUSEE",
               "EN ATTENTE", "REJETE", "REJETEE", "CANCELLED", "CANCELED", "ECHOUE", "ECHOUEE"}


class ImportProblem(ValueError):
    """Fichier illisible ; le message est affiché tel quel à l'utilisateur."""


# garde-fous contre les fichiers piégés (bombe zip, millions de lignes) : un relevé réel en est très loin
MAX_ROWS = 200_000
MAX_COLUMNS = 200
MAX_XLSX_UNPACKED = 200 * 1024 * 1024
TOO_MANY_ROWS = f"Plus de {MAX_ROWS:,} lignes : découpe le relevé en plusieurs fichiers.".replace(",", "\u202f")


@dataclass
class Mapping:
    date: int | None = None
    label: int | None = None
    label_extra: int | None = None
    amount: int | None = None
    debit: int | None = None
    credit: int | None = None
    fee: int | None = None
    balance: int | None = None
    state: int | None = None
    bank_category: int | None = None
    product: int | None = None
    currency: int | None = None

    def as_dict(self) -> dict:
        return {r: getattr(self, r) for r in ROLES}

    @classmethod
    def from_dict(cls, data: dict) -> "Mapping":
        values = {}
        for role in ROLES:
            v = data.get(role)
            values[role] = None if v in (None, "", -1, "-1") else int(v)
        return cls(**values)


@dataclass
class Row:
    date: str            # AAAA-MM-JJ
    label: str
    extra: str
    amount_cents: int
    balance_cents: int | None
    bank_category: str
    key: str | None = None      # identifiant stable fourni par la source (synchronisation bancaire)


@dataclass
class ParseResult:
    format: str
    institution: str
    encoding: str
    delimiter: str
    decimal: str
    date_order: str
    header_row: int | None
    columns: list[str]
    mapping: Mapping
    rows: list[Row]
    skipped: int
    balance_cents: int | None
    balance_source: str | None
    warnings: list[str] = field(default_factory=list)   # bloquants : l'import est refusé
    notes: list[str] = field(default_factory=list)      # informations : l'import reste possible

    @property
    def date_min(self) -> str | None:
        return min((r.date for r in self.rows), default=None)

    @property
    def date_max(self) -> str | None:
        return max((r.date for r in self.rows), default=None)


# --------------------------------------------------------------------------- texte brut
def decode(data: bytes) -> tuple[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace"), "UTF-8"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace"), "UTF-16"
    try:
        return data.decode("utf-8"), "UTF-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace"), "Windows-1252"


def sniff_delimiter(text: str) -> str:
    sample = text[:30000]
    best, best_score = ";", -1.0
    for delim in (";", ",", "\t", "|"):
        try:
            rows = list(csv.reader(io.StringIO(sample), delimiter=delim))
        except csv.Error:
            continue
        counts = [len(r) for r in rows if len(r) > 1]
        if not counts:
            continue
        width, freq = Counter(counts).most_common(1)[0]
        score = freq * min(width, 12)
        if score > best_score:
            best, best_score = delim, score
    return best


def read_rows(text: str, delimiter: str) -> list[list[str]]:
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = []
    try:
        for row in reader:
            cells = [c.strip()[:MAX_CELL_CHARS] for c in row[:MAX_COLUMNS]]
            if any(cells):
                if len(rows) >= MAX_ROWS:
                    raise ImportProblem(TOO_MANY_ROWS)
                rows.append(cells)
    except csv.Error as exc:
        raise ImportProblem(f"Le fichier n'est pas un CSV lisible ({exc}).") from exc
    return rows


def cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index]


# --------------------------------------------------------------------------- nombres et dates
_DATE = re.compile(r"^(\d{1,4})[/.\-](\d{1,2})[/.\-](\d{1,4})(?:[ T]\d{1,2}[:h]\d{2}.*)?$")
_DATE8 = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
# quantificateurs possessifs (*+, ?+) : pas de retour arrière, temps linéaire même sur une cellule piégée
_NUMBERISH = re.compile(r"^[-+\u2212(]?+\s*+\d[\d\s\u00a0\u202f.,']*+\)?+\s*+-?+\s*+(?:€|EUR|EUROS?)?$", re.I)
MAX_NUMBER_CHARS = 40          # au-delà, une cellule n'est pas un montant
MAX_AMOUNT = 1e12              # ni au-delà de 1 000 milliards d'euros (relevé piégé : 40 chiffres)
MAX_CELL_CHARS = 1000          # libellés compris : une cellule plus longue est tronquée


def parse_date(text: str, order: str = "dmy") -> date | None:
    s = (text or "").strip().strip('"').strip()
    m = _DATE.match(s)
    try:
        if m:
            a, b, c = m.groups()
            if len(a) == 4:
                y, mo, d = int(a), int(b), int(c)
            elif order == "mdy":
                mo, d, y = int(a), int(b), int(c)
            else:
                d, mo, y = int(a), int(b), int(c)
            if len(c) <= 2 and len(a) != 4:
                y += 2000 if y < 70 else 1900
            if not 1970 <= y <= 2100:
                return None
            return date(y, mo, d)
        m = _DATE8.match(s)
        if m:
            y, mo, d = (int(g) for g in m.groups())
            if 1970 <= y <= 2100:
                return date(y, mo, d)
    except ValueError:
        return None
    return None


def detect_date_order(values: list[str]) -> str:
    first_big = second_big = 0
    for v in values[:1000]:
        m = _DATE.match((v or "").strip())
        if not m or len(m.group(1)) == 4:
            continue
        first_big += int(m.group(1)) > 12
        second_big += int(m.group(2)) > 12
    return "mdy" if second_big and not first_big else "dmy"


def looks_number(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and len(s) <= MAX_NUMBER_CHARS and bool(_NUMBERISH.match(s)) and any(ch.isdigit() for ch in s)


def detect_decimal(values: list[str]) -> str:
    comma = dot = 0
    for v in values[:2000]:
        s = (v or "").strip()
        if len(s) > MAX_NUMBER_CHARS:
            continue
        s = re.sub(r"(?:€|EUR|EUROS?)\s*$", "", s, flags=re.I).rstrip().rstrip("-").strip()
        if re.search(r",\d{1,2}$", s):
            comma += 1
        elif re.search(r"\.\d{1,2}$", s) and "," not in s:
            dot += 1
    return "." if dot > comma else ","


def parse_amount(text: str, decimal: str = ",") -> float | None:
    s = (text or "").strip()
    if not s or len(s) > MAX_NUMBER_CHARS:
        return None
    s = s.replace("\u00a0", "").replace("\u202f", "").replace(" ", "").replace("'", "")
    s = re.sub(r"(?i)(?:€|EUROS?|EUR)$", "", s)
    s = re.sub(r"(?i)^(?:€|EUR)", "", s)
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1]
    if s.endswith("-"):
        neg, s = not neg, s[:-1]
    if s[:1] in ("-", "\u2212", "\u2013"):
        neg, s = not neg, s[1:]
    elif s[:1] == "+":
        s = s[1:]
    other = "." if decimal == "," else ","
    s = s.replace(other, "")
    if decimal == ",":
        s = s.replace(",", ".")
    if not re.fullmatch(r"\d+(?:\.\d+)?", s):
        return None
    value = float(s)
    if value > MAX_AMOUNT:
        return None
    return -value if neg else value


def to_cents(value: float) -> int:
    return int(round(value * 100))


# --------------------------------------------------------------------------- colonnes
def _hnorm(text: str) -> str:
    return normalize(text).lower()


def _score(role: str, h: str) -> int:
    words = h.split()
    has = lambda *keys: any(k in words for k in keys)  # noqa: E731
    if not h:
        return 0
    if role == "date":
        if not (has("date", "dateop", "dateval", "datum") or h.startswith("date")):
            return 0
        s = 10
        if has("valeur", "value", "dateval", "val"):
            s -= 6
        if has("operation", "op", "dateop", "started", "transaction", "effet") or h == "date":
            s += 4      # date de l'opération : le bon mois pour les dépenses
        elif has("comptabilisation", "comptable", "booking"):
            s += 3
        if has("completed"):
            s += 1
        if has("export", "telechargement", "naissance", "creation"):
            s -= 9
        return max(s, 1)
    if role == "amount":
        if not has("montant", "amount", "somme", "betrag", "montants"):
            return 0
        s = 10
        if has("franc", "francs", "frf"):
            s -= 8
        if has("original", "foreign", "origine", "devise", "currency", "initial"):
            s -= 6
        if has("eur", "euro", "euros"):
            s += 2
        return max(s, 1)
    if role == "debit":
        if has("date", "carte"):
            return 0
        return 10 if (has("debit", "debits", "sortie", "sorties", "depense", "depenses")
                      or "money out" in h or "paid out" in h) else 0
    if role == "credit":
        if has("date", "carte"):
            return 0
        return 10 if (has("credit", "credits", "entree", "entrees", "recette", "recettes")
                      or "money in" in h or "paid in" in h) else 0
    if role == "fee":
        return 10 if has("fee", "fees", "frais", "commission", "commissions") else 0
    if role == "balance":
        return 10 if has("solde", "soldes", "balance", "accountbalance") else 0
    if role == "state":
        return 10 if has("state", "statut", "status", "etat") else 0
    if role == "bank_category":
        if not has("categorie", "category", "categoryparent", "rubrique", "categories"):
            return 0
        # la plus précise : « Sous catégorie » (Caisse d'Épargne) plutôt que « categoryParent » (Boursorama)
        return 10 + has("sous") - 3 * has("parent", "categoryparent")
    if role == "product":
        return 10 if has("product", "produit") else 0
    if role == "currency":
        if has("original", "foreign", "origine", "initial", "initiale"):
            return 0
        return 10 if has("currency", "devise", "monnaie") else 0
    if role == "label":
        if has("account", "compte", "iban", "bic", "numero", "accountlabel", "accountnum"):
            return 0
        if has("libelle", "libelles", "label", "description", "designation", "intitule", "wording"):
            s = 10
        elif "partner name" in h or has("payee", "beneficiaire", "counterparty", "contrepartie", "tiers",
                                        "merchant", "marchand", "name", "nom"):
            s = 8
        elif has("detail", "details"):
            s = 6
        elif "payment reference" in h or has("reference", "motif", "communication", "informations", "info",
                                             "memo", "note", "comment", "commentaire"):
            s = 3
        else:
            return 0
        if has("simplifie"):
            s += 3
        if has("court"):
            s += 1
        if has("type"):
            s -= 6
        return s
    return 0


def guess_mapping(header: list[str]) -> Mapping:
    hs = [_hnorm(h) for h in header]
    used: set[int] = set()

    def pick(role: str, minimum: int = 1) -> int | None:
        best = None
        for i, h in enumerate(hs):
            if i in used:
                continue
            s = _score(role, h)
            if s >= minimum and (best is None or s > best[0]):
                best = (s, i)
        if best is None:
            return None
        used.add(best[1])
        return best[1]

    m = Mapping()
    m.date = pick("date")
    m.amount = pick("amount")
    if m.amount is None:
        m.debit = pick("debit")
        m.credit = pick("credit")
    m.balance = pick("balance")
    m.fee = pick("fee") if m.amount is not None else None
    m.label = pick("label", 6)
    m.label_extra = pick("label", 3)
    m.state = pick("state")
    m.bank_category = pick("bank_category")
    m.product = pick("product")
    m.currency = pick("currency")
    return m


def find_header(rows: list[list[str]]) -> int | None:
    for i, row in enumerate(rows[:40]):
        hs = [_hnorm(c) for c in row]
        if sum(1 for h in hs if h) < 2:
            continue
        has_date = any(_score("date", h) >= 4 for h in hs)
        has_money = any(_score(r, h) >= 4 for h in hs for r in ("amount", "debit", "credit"))
        if not (has_date and has_money):
            continue
        if sum(1 for c in row if looks_number(c) or parse_date(c)) >= 2:   # une ligne de données
            continue
        return i
    return None


def guess_by_content(rows: list[list[str]]) -> Mapping:
    """Fichier sans en-tête : on regarde les valeurs de chaque colonne."""
    sample = rows[:400]
    width = max((len(r) for r in sample), default=0)
    stats = []
    for j in range(width):
        vals = [r[j] for r in sample if j < len(r) and r[j].strip()]
        n = len(vals) or 1
        stats.append({
            "j": j,
            "filled": len(vals) / max(len(sample), 1),
            "date": sum(1 for v in vals if parse_date(v)) / n,
            "num": sum(1 for v in vals if looks_number(v) and not parse_date(v)) / n,
            "neg": sum(1 for v in vals if v.strip()[:1] in ("-", "\u2212")),
            "text": sum(1 for v in vals if re.search(r"[A-Za-zÀ-ÿ]{3}", v)) / n,
            "len": mean(len(v) for v in vals) if vals else 0,
        })
    m = Mapping()
    dates = [s for s in stats if s["date"] >= 0.6 and s["filled"] >= 0.5]
    if dates:
        m.date = dates[0]["j"]
    nums = [s for s in stats if s["j"] != m.date and s["num"] >= 0.6 and s["filled"] >= 0.5]
    nums.sort(key=lambda s: (s["neg"] > 0, s["filled"]), reverse=True)
    if nums:
        m.amount = nums[0]["j"]
    texts = [s for s in stats if s["j"] not in (m.date, m.amount) and s["text"] >= 0.5]
    texts.sort(key=lambda s: s["len"], reverse=True)
    if texts:
        m.label = texts[0]["j"]
    return m


# --------------------------------------------------------------------------- banque d'origine
def guess_institution(header: list[str]) -> str:
    hs = {_hnorm(h) for h in header}
    if "dateop" in hs and "accountbalance" in hs:
        return "Boursorama"
    if "started date" in hs and "product" in hs:
        return "Revolut"
    if ("partner name" in hs or "payee" in hs) and any(h.startswith("amount eur") for h in hs):
        return "N26"
    if "libelle simplifie" in hs:
        return "Caisse d'Épargne / Banque Populaire"
    if "detail de l ecriture" in hs:
        return "Société Générale"
    if "montant euros" in hs:
        return "La Banque Postale"
    if "debit euros" in hs and "credit euros" in hs:
        return "Crédit Agricole"
    if {"date operation", "date valeur", "libelle", "debit", "credit"} <= hs:
        return "Fortuneo"
    return ""


_PREAMBLE_NUMBER = re.compile(r"[-+\u2212]?\d+(?:[ \u00a0\u202f.]\d{3})*(?:,\d{1,2}|\.\d{1,2})?")
_PREAMBLE_DATE = re.compile(r"\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}")


def balance_from_preamble(preamble: list[list[str]], decimal: str) -> int | None:
    for row in preamble:
        text = " ".join(row)
        low = normalize(text).lower()
        if "solde" not in low or "franc" in low:
            continue
        text = _PREAMBLE_DATE.sub(" ", text)
        found = _PREAMBLE_NUMBER.findall(text)
        for raw in reversed(found):
            value = parse_amount(raw, decimal)
            if value is not None:
                return to_cents(value)
    return None


# --------------------------------------------------------------------------- lecture complète
def parse(data: bytes, mapping: dict | None = None) -> ParseResult:
    """Lit un relevé CSV, TSV, Excel (.xlsx) ou OFX."""
    if not data or not data.strip():
        raise ImportProblem("Le fichier est vide.")
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ImportProblem("Ancien format Excel (.xls) : choisis l'export CSV, Excel récent (.xlsx) ou OFX, "
                            "ou ouvre le fichier dans un tableur et enregistre-le en CSV.")
    if data[:4] == b"PK\x03\x04":
        rows, encoding, delimiter = xlsx_rows(data), "Excel (.xlsx)", "tableur"
    else:
        text, encoding = decode(data)
        head = text[:3000]
        if "OFXHEADER" in head or "<OFX>" in head.upper():
            return parse_ofx(text, encoding)
        if "<html" in head.lower() or "<?xml" in text[:200].lower():
            raise ImportProblem("Ce fichier n'est pas un relevé lisible (page web ou XML). Choisis l'export CSV ou OFX.")
        delimiter = sniff_delimiter(text)
        rows = read_rows(text, delimiter)
    if not rows:
        raise ImportProblem("Le fichier est vide.")

    header_row = find_header(rows)
    if header_row is not None:
        header = rows[header_row]
        body, preamble = rows[header_row + 1:], rows[:header_row]
        auto = guess_mapping(header)
        institution = guess_institution(header)
    else:
        header, body, preamble = [], rows, []
        auto = guess_by_content(rows)
        institution = ""
    width = max([len(header)] + [len(r) for r in body[:200]])
    columns = [(clean_spaces(cell(header, i)) or f"Colonne {i + 1}") for i in range(width)]
    m = Mapping.from_dict(mapping) if mapping else auto

    warnings: list[str] = []
    if m.date is None:
        warnings.append("Colonne de date introuvable : choisis-la ci-dessous.")
    if m.amount is None and m.debit is None and m.credit is None:
        warnings.append("Colonne de montant introuvable : choisis-la ci-dessous (ou Débit et Crédit).")
    money_cols = [c for c in (m.amount, m.debit, m.credit, m.balance, m.fee) if c is not None]
    decimal = detect_decimal([cell(r, c) for r in body[:1500] for c in money_cols])
    order = detect_date_order([cell(r, m.date) for r in body])

    out: list[Row] = []
    skipped = other_product = other_currency = 0
    notes: list[str] = []
    main_product = None
    if m.product is not None and m.date is not None:
        # relevé Revolut mêlant compte courant et épargne : on garde le produit principal
        products = Counter(clean_spaces(cell(r, m.product)) for r in body if parse_date(cell(r, m.date), order))
        if len(products) > 1:
            main_product = products.most_common(1)[0][0]
    if not warnings:
        for r in body:
            d = parse_date(cell(r, m.date), order)
            if d is None:
                skipped += 1
                continue
            if m.state is not None and normalize(cell(r, m.state)) in SKIP_STATES:
                skipped += 1
                continue
            if main_product is not None and clean_spaces(cell(r, m.product)) != main_product:
                other_product += 1
                continue
            if m.currency is not None and cell(r, m.currency).strip().upper() not in ("", "EUR", "€", "EURO", "EUROS"):
                other_currency += 1
                continue
            if m.amount is not None:
                amount = parse_amount(cell(r, m.amount), decimal)
                if amount is None:
                    skipped += 1
                    continue
                fee = parse_amount(cell(r, m.fee), decimal) if m.fee is not None else None
                if fee:
                    amount -= abs(fee)
            else:
                debit = parse_amount(cell(r, m.debit), decimal)
                credit = parse_amount(cell(r, m.credit), decimal)
                if debit is None and credit is None:
                    skipped += 1
                    continue
                amount = abs(credit or 0) - abs(debit or 0)
            label = clean_spaces(cell(r, m.label))
            extra = clean_spaces(cell(r, m.label_extra))
            if not label:
                label, extra = extra, ""
            if extra and normalize(extra) == normalize(label):
                extra = ""
            balance = parse_amount(cell(r, m.balance), decimal) if m.balance is not None else None
            out.append(Row(
                date=d.isoformat(), label=label or "(sans libellé)", extra=extra, amount_cents=to_cents(amount),
                balance_cents=to_cents(balance) if balance is not None else None,
                bank_category=clean_spaces(cell(r, m.bank_category)),
            ))
        if body and not out:
            warnings.append("Aucune opération lisible avec ces colonnes : vérifie la date et le montant.")
    if other_product:
        notes.append(f"{other_product} opération{'s' if other_product > 1 else ''} d'un autre produit que "
                     f"« {main_product} » (épargne, coffre…) ignorée{'s' if other_product > 1 else ''} : "
                     "exporte ce produit à part pour le suivre comme un compte d'épargne.")
    if other_currency:
        notes.append(f"{other_currency} opération{'s' if other_currency > 1 else ''} dans une autre devise que "
                     f"l'euro ignorée{'s' if other_currency > 1 else ''}.")

    balance_cents, balance_source = None, None
    with_balance = [r for r in out if r.balance_cents is not None]
    if with_balance:
        latest = max(r.date for r in with_balance)
        candidates = [r for r in with_balance if r.date == latest]
        descending = len(out) > 1 and out[0].date > out[-1].date
        chosen = candidates[0] if descending else candidates[-1]
        balance_cents, balance_source = chosen.balance_cents, "colonne Solde du fichier"
    elif preamble:
        balance_cents = balance_from_preamble(preamble, decimal)
        if balance_cents is not None:
            balance_source = "en-tête du fichier"

    return ParseResult(
        format=institution or ("Format générique" if header_row is not None else "Fichier sans en-tête"),
        institution=institution, encoding=encoding, delimiter=delimiter, decimal=decimal,
        date_order=order, header_row=header_row, columns=columns, mapping=m, rows=out, skipped=skipped,
        balance_cents=balance_cents, balance_source=balance_source, warnings=warnings, notes=notes,
    )


# --------------------------------------------------------------------------- Excel (.xlsx)
def _xl_cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(round(v, 6))
    return clean_spaces(str(v))


def xlsx_rows(data: bytes) -> list[list[str]]:
    """Lignes de la feuille la plus remplie d'un classeur Excel (export « Excel » du Crédit Agricole…)."""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:     # pragma: no cover - dépendance installée avec l'application
        raise ImportProblem("Lecture des fichiers Excel indisponible : relance l'installation.") from exc
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            unpacked = sum(info.file_size for info in archive.infolist())
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImportProblem("Fichier Excel illisible. Exporte plutôt le relevé en CSV ou OFX.") from exc
    if unpacked > MAX_XLSX_UNPACKED:     # quelques Mo compressés qui feraient des Go une fois ouverts
        raise ImportProblem("Classeur Excel anormalement volumineux une fois décompressé : exporte plutôt le relevé "
                            "en CSV ou OFX.")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:       # fichier zip qui n'est pas un classeur, classeur protégé…
        raise ImportProblem("Fichier Excel illisible. Exporte plutôt le relevé en CSV ou OFX.") from exc
    best: list[list[str]] = []
    try:
        for ws in wb.worksheets:
            rows = []
            for values in ws.iter_rows(values_only=True, max_col=MAX_COLUMNS):
                cells = [_xl_cell(v)[:MAX_CELL_CHARS] for v in values]
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    if len(rows) >= MAX_ROWS:
                        raise ImportProblem(TOO_MANY_ROWS)
                    rows.append(cells)
            if len(rows) > len(best):
                best = rows
    finally:
        wb.close()
    return best


# --------------------------------------------------------------------------- OFX (Money / Quicken)
def _ofx_tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}>\s*([^<\r\n]*)", block, re.I)
    return html.unescape(m.group(1).strip()) if m else ""


def _ofx_date(text: str) -> date | None:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", text or "")
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        return None


def _ofx_amount(text: str) -> float | None:
    s = (text or "").strip().replace(" ", "")
    return parse_amount(s, "," if ("," in s and "." not in s) else ".") if s else None


def parse_ofx(text: str, encoding: str) -> ParseResult:
    """Format standard des logiciels de comptes : une balise par champ, solde inclus."""
    # découpage linéaire (une recherche paresseuse « (.*?)</STMTTRN> » devient quadratique sur des balises
    # non fermées) ; en SGML sans balise fermante, une opération va jusqu'à la suivante
    blocks = [re.split(r"</STMTTRN>", part, maxsplit=1, flags=re.I)[0]
              for part in re.split(r"<STMTTRN>", text, flags=re.I)[1:]]
    if len(blocks) > MAX_ROWS:
        raise ImportProblem(TOO_MANY_ROWS)
    rows: list[Row] = []
    skipped = 0
    for b in blocks:
        d = _ofx_date(_ofx_tag(b, "DTUSER")) or _ofx_date(_ofx_tag(b, "DTPOSTED"))
        amount = _ofx_amount(_ofx_tag(b, "TRNAMT"))
        if d is None or amount is None:
            skipped += 1
            continue
        name, memo = clean_spaces(_ofx_tag(b, "NAME")), clean_spaces(_ofx_tag(b, "MEMO"))
        label = name or memo or "(sans libellé)"
        extra = memo if memo and normalize(memo) != normalize(name) else ""
        rows.append(Row(d.isoformat(), label, extra, to_cents(amount), None, ""))
    balance = None
    ledger = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|</STMTRS>|$)", text, re.S | re.I)
    if ledger:
        value = _ofx_amount(_ofx_tag(ledger.group(1), "BALAMT"))
        balance = to_cents(value) if value is not None else None
    notes = []
    currency = _ofx_tag(text, "CURDEF").upper()
    if currency and currency != "EUR":
        notes.append(f"Relevé en {currency} : les montants sont importés tels quels.")
    return ParseResult(
        format="Fichier OFX", institution="", encoding=encoding, delimiter="OFX", decimal=".", date_order="ymd",
        header_row=None, columns=["Date", "Libellé", "Détail", "Montant"],
        mapping=Mapping(date=0, label=1, label_extra=2, amount=3), rows=rows, skipped=skipped,
        balance_cents=balance, balance_source="fichier OFX" if balance is not None else None,
        warnings=[] if rows else ["Aucune opération trouvée dans ce fichier OFX."], notes=notes,
    )


def dedupe_key(row_date: str, amount_cents: int, label: str) -> str:
    return f"{row_date}|{amount_cents}|{normalize(label)}"
