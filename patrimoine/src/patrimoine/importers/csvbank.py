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
"""
from __future__ import annotations

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from statistics import mean

from patrimoine.textutil import clean_spaces, normalize

ROLES = ("date", "label", "label_extra", "amount", "debit", "credit", "fee", "balance", "state", "bank_category")
ROLE_LABELS = {
    "date": "Date", "label": "Libellé", "label_extra": "Détail du libellé", "amount": "Montant",
    "debit": "Débit", "credit": "Crédit", "fee": "Frais", "balance": "Solde", "state": "Statut",
    "bank_category": "Catégorie de la banque",
}
SKIP_STATES = {"REVERTED", "DECLINED", "FAILED", "PENDING", "ANNULE", "ANNULEE", "REFUSE", "REFUSEE",
               "EN ATTENTE", "REJETE", "REJETEE", "CANCELLED", "CANCELED", "ECHOUE", "ECHOUEE"}


class ImportProblem(ValueError):
    """Fichier illisible ; le message est affiché tel quel à l'utilisateur."""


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
    warnings: list[str] = field(default_factory=list)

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
            cells = [c.strip() for c in row]
            if any(cells):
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
_NUMBERISH = re.compile(r"^[-+\u2212(]?\s*\d[\d\s\u00a0\u202f.,']*\)?\s*-?\s*(?:€|EUR|EUROS?)?$", re.I)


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
    return bool(s) and bool(_NUMBERISH.match(s)) and any(ch.isdigit() for ch in s)


def detect_decimal(values: list[str]) -> str:
    comma = dot = 0
    for v in values[:2000]:
        s = re.sub(r"\s*(?:€|EUR|EUROS?)\s*$", "", (v or "").strip(), flags=re.I).rstrip("-").strip()
        if re.search(r",\d{1,2}$", s):
            comma += 1
        elif re.search(r"\.\d{1,2}$", s) and "," not in s:
            dot += 1
    return "." if dot > comma else ","


def parse_amount(text: str, decimal: str = ",") -> float | None:
    s = (text or "").strip()
    if not s:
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
    if not data or not data.strip():
        raise ImportProblem("Le fichier est vide.")
    if data[:4] == b"PK\x03\x04" or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ImportProblem("C'est un fichier Excel (.xls/.xlsx). Exporte le relevé au format CSV, "
                            "ou ouvre-le dans un tableur et enregistre-le en CSV.")
    text, encoding = decode(data)
    if "<html" in text[:2000].lower() or "<?xml" in text[:200].lower() or "OFXHEADER" in text[:300]:
        raise ImportProblem("Ce fichier n'est pas un CSV (HTML, XML ou OFX). Choisis l'export CSV.")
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
    skipped = 0
    if not warnings:
        for r in body:
            d = parse_date(cell(r, m.date), order)
            if d is None:
                skipped += 1
                continue
            if m.state is not None and normalize(cell(r, m.state)) in SKIP_STATES:
                skipped += 1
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
        balance_cents=balance_cents, balance_source=balance_source, warnings=warnings,
    )


def dedupe_key(row_date: str, amount_cents: int, label: str) -> str:
    return f"{row_date}|{amount_cents}|{normalize(label)}"
