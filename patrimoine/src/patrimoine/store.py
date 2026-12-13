"""Lecture et écriture des données : réglages, comptes, opérations, règles, budgets,
placements et objectifs."""
from __future__ import annotations

import json
import math
import re
import sqlite3
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date, datetime

from patrimoine import categories as cats
from patrimoine.categories import Categorizer, Rule
from patrimoine.importers.csvbank import Row, dedupe_key
from patrimoine.textutil import normalize, pretty_label, suggested_pattern

ACCOUNT_TYPES = {
    "courant": "Compte courant",
    "epargne": "Livret / épargne",
    "investissement": "PEA / compte-titres / PER",
    "assurance-vie": "Assurance-vie",
    "crypto": "Crypto",
    "immobilier": "Immobilier",
    "credit": "Crédit / emprunt",
    "autre": "Autre",
}
# classes d'actifs, dans l'ordre fixe des couleurs de l'interface
ASSET_CLASSES = {
    "actions": "Actions & ETF",
    "obligations": "Obligations & fonds euros",
    "epargne": "Livrets & épargne",
    "crypto": "Crypto",
    "immobilier": "Immobilier",
    "liquidites": "Liquidités",
    "autres": "Autres",
}
ACCOUNT_DEFAULT_CLASS = {
    "courant": "liquidites", "epargne": "epargne", "investissement": "actions", "assurance-vie": "obligations",
    "crypto": "crypto", "immobilier": "immobilier", "autre": "autres", "credit": None,
}
DEFAULT_SETTINGS = {
    "prenom": "",
    "objectif_epargne": 20,          # % des revenus
    "fonds_urgence_mois": 6,         # mois de dépenses
    "rendement_annuel": 5.0,         # % par an, projections et coût des frais
    "taux_retrait": 4.0,             # % par an, indépendance financière
    "allocation_cible": {"actions": 50, "obligations": 15, "epargne": 20, "crypto": 5, "immobilier": 0,
                         "liquidites": 10, "autres": 0},
    "eb_app_id": "",                 # connexion automatique Enable Banking (la clé est dans un fichier à part)
    "eb_redirect_url": "",
}


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today() -> date:
    return date.today()


MAX_EUROS = 1e12                  # 1 000 milliards d'euros : au-delà, ce n'est pas un montant
MAX_CENTS = int(MAX_EUROS * 100)


def euros(cents: int | None) -> float | None:
    return None if cents is None else round(cents / 100, 2)


def cents(value: float | int | None) -> int | None:
    return None if value is None else int(round(float(value) * 100))


# --------------------------------------------------------------------------- réglages
def get_settings(con: sqlite3.Connection) -> dict:
    out = json.loads(json.dumps(DEFAULT_SETTINGS))
    for row in con.execute("SELECT key, value FROM settings"):
        try:
            out[row["key"]] = json.loads(row["value"])
        except ValueError:
            pass
    return out


NUMBER_SETTINGS = {"objectif_epargne": (0, 100), "fonds_urgence_mois": (0, 120), "rendement_annuel": (-50, 50),
                   "taux_retrait": (0, 50)}


def setting_problem(key: str, value) -> str | None:
    """Type et bornes de chaque réglage (validation côté serveur, quoi qu'envoie le navigateur ou une sauvegarde)."""
    if key not in DEFAULT_SETTINGS:
        return f"Réglage inconnu : {key}"
    if key in NUMBER_SETTINGS:
        lo, hi = NUMBER_SETTINGS[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            return f"Valeur hors bornes pour {key} ({lo} à {hi})."
    elif key == "allocation_cible":
        if (not isinstance(value, dict) or set(value) - set(ASSET_CLASSES)
                or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 100 for v in value.values())):
            return "Allocation cible invalide (classes connues, de 0 à 100 %)."
    elif not isinstance(value, str) or len(value) > (40 if key == "prenom" else 300):
        return f"Texte trop long ou invalide pour {key}."
    return None


def set_settings(con: sqlite3.Connection, updates: dict) -> dict:
    for key, value in updates.items():
        problem = setting_problem(key, value)
        if problem:
            raise ValueError(problem)
        con.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)))
    con.commit()
    return get_settings(con)


# --------------------------------------------------------------------------- comptes
def list_accounts(con: sqlite3.Connection) -> list[dict]:
    rows = con.execute("""
        SELECT a.*, (SELECT COUNT(*) FROM transactions t WHERE t.account_id = a.id) AS tx_count,
               (SELECT MAX(date) FROM transactions t WHERE t.account_id = a.id) AS last_tx,
               (SELECT COUNT(*) FROM holdings h WHERE h.account_id = a.id) AS holding_count,
               (SELECT MAX(created_at) FROM imports i WHERE i.account_id = a.id) AS last_import
        FROM accounts a ORDER BY a.id""").fetchall()
    return [dict(r) for r in rows]


def get_account(con: sqlite3.Connection, account_id: int) -> dict:
    row = con.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if row is None:
        raise KeyError(f"Compte {account_id} introuvable")
    return dict(row)


def _signed_balance(kind: str, balance_cents: int) -> int:
    # un crédit se saisit en « capital restant dû » : c'est une dette
    return -abs(balance_cents) if kind == "credit" else balance_cents


def create_account(con: sqlite3.Connection, name: str, institution: str = "", kind: str = "courant",
                   balance_cents: int | None = None, on: date | None = None) -> int:
    if kind not in ACCOUNT_TYPES:
        raise ValueError(f"Type de compte inconnu : {kind}")
    on = on or today()
    known = balance_cents is not None
    bal = _signed_balance(kind, balance_cents or 0)
    cur = con.execute(
        "INSERT INTO accounts(name, institution, type, balance_cents, balance_date, balance_known, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name.strip() or "Compte", institution.strip(), kind, bal, on.isoformat(), int(known), now_iso()))
    account_id = cur.lastrowid
    if known:
        upsert_valuation(con, account_id, on, bal)
    con.commit()
    return account_id


def update_account(con: sqlite3.Connection, account_id: int, *, name: str | None = None,
                   institution: str | None = None, kind: str | None = None,
                   balance_cents: int | None = None, on: date | None = None) -> None:
    acc = get_account(con, account_id)
    if kind is not None and kind not in ACCOUNT_TYPES:
        raise ValueError(f"Type de compte inconnu : {kind}")
    con.execute("UPDATE accounts SET name = ?, institution = ?, type = ? WHERE id = ?",
                ((name if name is not None else acc["name"]).strip() or acc["name"],
                 (institution if institution is not None else acc["institution"]).strip(),
                 kind or acc["type"], account_id))
    if balance_cents is not None:
        set_balance(con, account_id, balance_cents, on or today(), commit=False)
    con.commit()


def set_balance(con: sqlite3.Connection, account_id: int, balance_cents: int, on: date, commit: bool = True) -> None:
    acc = get_account(con, account_id)
    bal = _signed_balance(acc["type"], balance_cents)
    con.execute("UPDATE accounts SET balance_cents = ?, balance_date = ?, balance_known = 1 WHERE id = ?",
                (bal, on.isoformat(), account_id))
    upsert_valuation(con, account_id, on, bal)
    if commit:
        con.commit()


def delete_account(con: sqlite3.Connection, account_id: int) -> None:
    get_account(con, account_id)
    con.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    con.commit()
    link_internal_transfers(con)


def upsert_valuation(con: sqlite3.Connection, account_id: int, on: date, value_cents: int) -> None:
    con.execute("INSERT INTO valuations(account_id, date, value_cents) VALUES (?, ?, ?) "
                "ON CONFLICT(account_id, date) DO UPDATE SET value_cents = excluded.value_cents",
                (account_id, on.isoformat(), value_cents))


# --------------------------------------------------------------------------- règles et classement
def list_rules(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) | {"category_label": cats.label(r["category"])}
            for r in con.execute("SELECT * FROM rules ORDER BY id DESC")]


def categorizer(con: sqlite3.Connection) -> Categorizer:
    rules = [Rule(r["pattern"], r["category"], None, True, r["id"]) for r in con.execute("SELECT * FROM rules")]
    return Categorizer(rules)


def add_rule(con: sqlite3.Connection, pattern: str, category: str, apply: bool = True) -> dict:
    if category not in cats.BY_ID:
        raise ValueError(f"Catégorie inconnue : {category}")
    if not normalize(pattern.rstrip("*")):
        raise ValueError("Le motif est vide.")
    cur = con.execute("INSERT INTO rules(pattern, category, created_at) VALUES (?, ?, ?)",
                      (pattern.strip().upper(), category, now_iso()))
    updated = recategorize(con) if apply else 0
    con.commit()
    return {"id": cur.lastrowid, "updated": updated}


def delete_rule(con: sqlite3.Connection, rule_id: int) -> int:
    con.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    updated = recategorize(con)
    con.commit()
    return updated


def recategorize(con: sqlite3.Connection) -> int:
    """Reclasse les opérations non corrigées à la main ; renvoie le nombre de changements."""
    cz = categorizer(con)
    changed = 0
    rows = con.execute("SELECT id, label, extra, amount_cents, bank_category, category, category_source "
                       "FROM transactions WHERE category_source != 'manuel'").fetchall()
    for r in rows:
        cat, source = cz.categorize(f"{r['label']} {r['extra']}", r["amount_cents"], r["bank_category"])
        if r["category_source"] == "transfert" and source == "auto":
            continue                     # virement entre ses comptes : il garde ce classement
        if cat != r["category"] or source != r["category_source"]:
            con.execute("UPDATE transactions SET category = ?, category_source = ? WHERE id = ?", (cat, source, r["id"]))
            changed += 1
    return changed + link_internal_transfers(con)


# --------------------------------------------------------------------------- virements entre ses propres comptes
# Un virement de la Banque Postale vers le Crédit Agricole apparaît deux fois : une sortie sur l'un, une entrée
# sur l'autre. Sans traitement, l'une compte comme une dépense et l'autre comme un revenu. On apparie les deux
# côtés (même montant, sens opposés, deux comptes différents, à quelques jours d'écart) quand chacun ressemble à
# un virement : mot « VIR », « TOP UP »… ; nom du titulaire ; nom de la banque de l'autre compte.
TRANSFER_DAYS = 5
# entrées du même montant examinées pour une sortie, par compte, les plus proches en date d'abord : le travail reste
# proportionnel au nombre d'opérations, même face à un relevé piégé de milliers de lignes identiques
TRANSFER_CANDIDATES = 10
TRANSFER_RX = re.compile(r"\b(?:VIR|VIRT|VRT|VIRMT|VIREMENTS?|TRANSFERT?|TRANSFERE|TOP ?UP|RECHARGE|"
                         r"APPROVISIONNEMENT|ALIMENTATION|MOUVEMENT|EPARGNE)\b")
NAME_STOP = {
    "MONSIEUR", "MADAME", "MADEMOISELLE", "MR", "MME", "MLLE", "MRS", "MISS", "COMPTE", "CPTE", "CHEQUE", "CHEQUES",
    "COURANT", "CCP", "LIVRET", "EPARGNE", "JOINT", "JOINTS", "PERSONNEL", "PERSO", "PRINCIPAL", "MAIN", "ACCOUNT",
    "CURRENT", "SAVINGS", "CARTE", "CARD", "EUR", "EURO", "EUROS", "BANQUE", "POSTALE", "CREDIT", "AGRICOLE",
    "REVOLUT", "DEPOT", "DEPOTS", "VUE", "PEA", "ASSURANCE", "VIE", "PRO", "SOCIETE", "PARTICULIER", "ET", "OU",
    "LES", "DES", "DUO", "PLUS", "PREMIUM", "STANDARD", "METAL", "PERSONAL", "POCKET",
}
BANK_STOP = {"LA", "LE", "LES", "DU", "DE", "DES", "BANQUE", "BANK", "CREDIT", "CAISSE", "SOCIETE", "MUTUEL", "SA", "ET"}
SAVING_TYPES = ("epargne", "investissement", "assurance-vie", "crypto")


def _words(text: str) -> set[str]:
    return set(normalize(text).split())


def holder_tokens(con: sqlite3.Connection) -> set[str]:
    """Mots du nom du titulaire, tirés des noms de comptes donnés par les banques (« MONSIEUR DUPONT JEAN ») et du
    prénom des réglages. Calculés sur l'ordinateur, jamais enregistrés ailleurs."""
    names = [r[0] for r in con.execute("SELECT name FROM bank_accounts")]
    names += [r[0] for r in con.execute("SELECT name FROM accounts")]
    names.append(str(get_settings(con).get("prenom") or ""))
    return {w for n in names for w in _words(n) if len(w) >= 3 and not w.isdigit() and w not in NAME_STOP}


def _bank_tokens(institution: str) -> set[str]:
    return {w for w in _words(institution or "") if len(w) >= 4 and w not in BANK_STOP}


def _transfer_evidence(text: set[str], raw: str, holder: set[str], other_bank: set[str]) -> int:
    score = 1 if TRANSFER_RX.search(raw) else 0
    if len(holder & text) >= 2:
        score += 2                       # nom et prénom du titulaire
    if other_bank & text:
        score += 2                       # banque de l'autre compte (« CB REVOLUT » pour recharger Revolut)
    return score


def _pair_categories(debit_type: str, credit_type: str) -> tuple[str, str]:
    """Catégories (sortie, entrée) : un versement du compte courant vers un livret ou un placement reste de
    l'épargne côté compte courant (taux d'épargne juste) ; tout le reste est un virement interne, ignoré."""
    if debit_type == "courant" and credit_type in SAVING_TYPES:
        return "epargne", "virements"
    if debit_type in SAVING_TYPES and credit_type == "courant":
        return "virements", "epargne"
    return "virements", "virements"


def _nearest(days: list[int], day: int, max_gap: int, k: int) -> list[int]:
    """Indices (k au plus) des jours de `days` (triés) à max_gap jours au plus de `day`, les plus proches d'abord."""
    right = bisect_left(days, day)
    left = right - 1
    out: list[int] = []
    while len(out) < k:
        left_ok = left >= 0 and day - days[left] <= max_gap
        right_ok = right < len(days) and days[right] - day <= max_gap
        if right_ok and (not left_ok or days[right] - day <= day - days[left]):
            out.append(right)
            right += 1
        elif left_ok:
            out.append(left)
            left -= 1
        else:
            break
    return out


def link_internal_transfers(con: sqlite3.Connection) -> int:
    """Repère les virements entre ses propres comptes et les sort des revenus et des dépenses.
    Ne touche ni aux opérations corrigées à la main, ni à celles classées par une règle de l'utilisateur.
    Renvoie le nombre d'opérations reclassées."""
    accounts = {r["id"]: dict(r) for r in con.execute("SELECT id, institution, type FROM accounts")}
    eligible = {i for i, a in accounts.items() if a["type"] != "credit"}
    banks = {i: _bank_tokens(a["institution"]) for i, a in accounts.items()}
    holder = holder_tokens(con)
    rows = con.execute("SELECT id, account_id, date, label, extra, amount_cents, bank_category, category, category_source "
                       "FROM transactions WHERE category_source IN ('auto', 'transfert') AND amount_cents != 0").fetchall()
    groups: dict[int, tuple[list, list]] = defaultdict(lambda: ([], []))
    for r in rows:
        if r["account_id"] in eligible:
            groups[abs(r["amount_cents"])][0 if r["amount_cents"] < 0 else 1].append(r)
    texts: dict[int, tuple[str, set[str]]] = {}
    scores: dict[tuple[int, int], int] = {}

    def evidence(r: sqlite3.Row, other_account: int) -> int:
        """Indices de virement d'une opération face à un autre compte (mis en cache : une opération d'un montant
        courant est comparée à beaucoup d'autres)."""
        key = (r["id"], other_account)
        if key not in scores:
            if r["id"] not in texts:
                raw = normalize(f"{r['label']} {r['extra']}")
                texts[r["id"]] = raw, set(raw.split())
            raw, words = texts[r["id"]]
            scores[key] = _transfer_evidence(words, raw, holder, banks[other_account])
        return scores[key]

    targets: dict[int, str] = {}
    for debits, credits in groups.values():
        if not debits or not credits:
            continue
        by_account: dict[int, tuple[list, list[int]]] = {}       # entrées de chaque compte, triées par date
        for c in sorted(credits, key=lambda c: c["date"]):
            same, days = by_account.setdefault(c["account_id"], ([], []))
            same.append(c)
            days.append(date.fromisoformat(c["date"]).toordinal())
        by_id = {r["id"]: r for r in debits + credits}
        options = []
        for d in debits:
            d_day = date.fromisoformat(d["date"]).toordinal()
            for account_id, (same, days) in by_account.items():
                if account_id == d["account_id"]:
                    continue
                for i in _nearest(days, d_day, TRANSFER_DAYS, TRANSFER_CANDIDATES):
                    ev_d = evidence(d, account_id)
                    ev_c = ev_d and evidence(same[i], d["account_id"])
                    if ev_c:                     # les deux côtés ressemblent à un virement
                        options.append((-(ev_d + ev_c), abs(days[i] - d_day), d["id"], same[i]["id"]))
        used: set[int] = set()
        for _, _, d_id, c_id in sorted(options):
            if d_id in used or c_id in used:
                continue
            used |= {d_id, c_id}
            targets[d_id], targets[c_id] = _pair_categories(accounts[by_id[d_id]["account_id"]]["type"],
                                                            accounts[by_id[c_id]["account_id"]]["type"])
    changed = 0
    cz = None
    for r in rows:
        want = targets.get(r["id"])
        if want:
            if r["category"] != want or r["category_source"] != "transfert":
                con.execute("UPDATE transactions SET category = ?, category_source = 'transfert' WHERE id = ?",
                            (want, r["id"]))
                changed += 1
        elif r["category_source"] == "transfert":       # l'autre côté a disparu : classement habituel
            cz = cz or categorizer(con)
            cat, source = cz.categorize(f"{r['label']} {r['extra']}", r["amount_cents"], r["bank_category"])
            con.execute("UPDATE transactions SET category = ?, category_source = ? WHERE id = ?", (cat, source, r["id"]))
            changed += 1
    con.commit()
    return changed


# --------------------------------------------------------------------------- opérations
def import_rows(con: sqlite3.Connection, account_id: int, rows: list[Row], *, filename: str = "",
                fmt: str = "", balance_cents: int | None = None, balance_on: date | None = None) -> dict:
    """Ajoute les opérations d'un relevé en sautant celles déjà présentes.

    Deux opérations identiques le même jour (deux cafés à 2,50 €) sont gardées : on compare
    le nombre d'occurrences dans le fichier à celui déjà en base.
    """
    acc = get_account(con, account_id)
    if not rows:
        return {"added": 0, "duplicates": 0, "rows": 0}
    dmin, dmax = min(r.date for r in rows), max(r.date for r in rows)
    existing = Counter({r["dedupe_key"]: r["n"] for r in con.execute(
        "SELECT dedupe_key, COUNT(*) AS n FROM transactions WHERE account_id = ? AND date BETWEEN ? AND ? "
        "GROUP BY dedupe_key", (account_id, dmin, dmax))})
    seen: Counter = Counter()
    cz = categorizer(con)
    cur = con.execute("INSERT INTO imports(account_id, filename, format, rows, added, duplicates, date_min, date_max, "
                      "created_at) VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?)",
                      (account_id, filename, fmt, len(rows), dmin, dmax, now_iso()))
    import_id = cur.lastrowid
    added = 0
    stamp = now_iso()
    for r in rows:
        key = r.key or dedupe_key(r.date, r.amount_cents, r.label)
        seen[key] += 1
        if seen[key] <= existing.get(key, 0):
            continue
        cat, source = cz.categorize(f"{r.label} {r.extra}", r.amount_cents, r.bank_category)
        con.execute("INSERT INTO transactions(account_id, date, label, extra, amount_cents, category, category_source, "
                    "bank_category, dedupe_key, import_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (account_id, r.date, r.label, r.extra, r.amount_cents, cat, source, r.bank_category, key,
                     import_id, stamp))
        added += 1
    duplicates = len(rows) - added
    con.execute("UPDATE imports SET added = ?, duplicates = ? WHERE id = ?", (added, duplicates, import_id))
    # solde : celui donné par l'utilisateur, sinon celui du fichier s'il est plus récent que l'ancre actuelle
    if balance_cents is not None:
        on = balance_on or date.fromisoformat(dmax)
        if balance_on is not None or not acc["balance_known"] or on.isoformat() >= acc["balance_date"]:
            set_balance(con, account_id, balance_cents, on, commit=False)
    elif not acc["balance_known"]:
        # solde inconnu : on ancre à 0 à la dernière opération ; l'interface invite à le renseigner
        con.execute("UPDATE accounts SET balance_date = ? WHERE id = ?", (dmax, account_id))
    con.commit()
    if added:
        link_internal_transfers(con)
    return {"added": added, "duplicates": duplicates, "rows": len(rows), "import_id": import_id,
            "date_min": dmin, "date_max": dmax}


def _tx_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["amount"] = euros(d.pop("amount_cents"))
    d["pretty"] = pretty_label(d["label"])
    d["pattern"] = suggested_pattern(f"{d['label']}")
    d["category_label"] = cats.label(d["category"])
    d["kind"] = cats.kind(d["category"])
    return d


def list_transactions(con: sqlite3.Connection, *, month: str | None = None, q: str = "", category: str = "",
                      account_id: int | None = None, kind: str = "", limit: int = 100, offset: int = 0) -> dict:
    where, params = [], []
    if month:
        where.append("t.date LIKE ?")
        params.append(f"{month}-%")
    if category:
        where.append("t.category = ?")
        params.append(category)
    if kind:
        ids = [c.id for c in cats.CATEGORIES if c.kind == kind]
        where.append(f"t.category IN ({','.join('?' * len(ids))})")
        params += ids
    if account_id:
        where.append("t.account_id = ?")
        params.append(account_id)
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    rows = con.execute(f"""SELECT t.id, t.account_id, a.name AS account_name, t.date, t.label, t.extra, t.amount_cents,
                                  t.category, t.category_source, t.note
                           FROM transactions t JOIN accounts a ON a.id = t.account_id {sql_where}
                           ORDER BY t.date DESC, t.id DESC""", params).fetchall()  # nosec B608
    if q:
        needle = normalize(q)
        rows = [r for r in rows if needle in normalize(f"{r['label']} {r['extra']} {r['note']}")
                or needle in normalize(cats.label(r["category"]))]
    total = len(rows)
    total_cents = sum(r["amount_cents"] for r in rows)
    return {"total": total, "sum": euros(total_cents), "items": [_tx_dict(r) for r in rows[offset:offset + limit]]}


def update_transaction(con: sqlite3.Connection, tx_id: int, *, category: str | None = None,
                       note: str | None = None) -> dict:
    row = con.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    if row is None:
        raise KeyError(f"Opération {tx_id} introuvable")
    if category is not None:
        if category not in cats.BY_ID:
            raise ValueError(f"Catégorie inconnue : {category}")
        con.execute("UPDATE transactions SET category = ?, category_source = 'manuel' WHERE id = ?", (category, tx_id))
    if note is not None:
        con.execute("UPDATE transactions SET note = ? WHERE id = ?", (note.strip()[:500], tx_id))
    con.commit()
    out = con.execute("""SELECT t.id, t.account_id, a.name AS account_name, t.date, t.label, t.extra, t.amount_cents,
                                t.category, t.category_source, t.note
                         FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE t.id = ?""",
                      (tx_id,)).fetchone()
    return _tx_dict(out)


def delete_transaction(con: sqlite3.Connection, tx_id: int) -> None:
    con.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
    con.commit()
    link_internal_transfers(con)


def add_manual_transaction(con: sqlite3.Connection, account_id: int, on: date, label: str, amount_cents: int,
                           category: str | None = None) -> int:
    get_account(con, account_id)
    if category is None:
        category, source = categorizer(con).categorize(label, amount_cents)
    else:
        if category not in cats.BY_ID:
            raise ValueError(f"Catégorie inconnue : {category}")
        source = "manuel"
    cur = con.execute("INSERT INTO transactions(account_id, date, label, amount_cents, category, category_source, "
                      "dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (account_id, on.isoformat(), label.strip(), amount_cents, category, source,
                       dedupe_key(on.isoformat(), amount_cents, label), now_iso()))
    con.commit()
    return cur.lastrowid


# --------------------------------------------------------------------------- budgets
def get_budgets(con: sqlite3.Connection) -> dict[str, int]:
    return {r["category"]: r["amount_cents"] for r in con.execute("SELECT * FROM budgets")}


def set_budgets(con: sqlite3.Connection, budgets: dict[str, float | None]) -> dict[str, int]:
    for cat, amount in budgets.items():
        if cat not in cats.BY_ID or cats.kind(cat) != "depense":
            raise ValueError(f"Pas de budget possible pour : {cat}")
        if amount is None or float(amount) <= 0:
            con.execute("DELETE FROM budgets WHERE category = ?", (cat,))
        else:
            con.execute("INSERT INTO budgets(category, amount_cents) VALUES (?, ?) "
                        "ON CONFLICT(category) DO UPDATE SET amount_cents = excluded.amount_cents", (cat, cents(amount)))
    con.commit()
    return get_budgets(con)


# --------------------------------------------------------------------------- placements
def _holding_value(quantity: float | None, unit_price: float | None, value_cents: int | None) -> int:
    value = quantity * unit_price * 100 if quantity is not None and unit_price is not None else value_cents or 0
    if not math.isfinite(value) or abs(value) > MAX_CENTS:
        raise ValueError("Valeur de la ligne invraisemblable (plus de 1 000 milliards d'euros) : vérifie la quantité "
                         "et le cours.")
    return int(round(value))


def list_holdings(con: sqlite3.Connection) -> list[dict]:
    rows = con.execute("SELECT h.*, a.name AS account_name, a.type AS account_type FROM holdings h "
                       "JOIN accounts a ON a.id = h.account_id ORDER BY h.value_cents DESC").fetchall()
    return [dict(r) for r in rows]


def save_holding(con: sqlite3.Connection, data: dict, holding_id: int | None = None, on: date | None = None) -> int:
    account_id = int(data["account_id"])
    acc = get_account(con, account_id)
    if acc["type"] in ("courant", "credit"):
        raise ValueError("Les lignes de placement vont sur un compte d'investissement, une assurance-vie, "
                         "un compte crypto, un livret ou un bien immobilier.")
    asset_class = data.get("asset_class") or ACCOUNT_DEFAULT_CLASS.get(acc["type"]) or "autres"
    if asset_class not in ASSET_CLASSES:
        raise ValueError(f"Classe d'actif inconnue : {asset_class}")
    qty = data.get("quantity")
    price = data.get("unit_price")
    qty = float(qty) if qty not in (None, "") else None
    price = float(price) if price not in (None, "") else None
    pru = float(data["pru"]) if data.get("pru") not in (None, "") else None
    value_cents = _holding_value(qty, price, cents(data.get("value")) if data.get("value") not in (None, "") else None)
    invested = data.get("invested")
    invested_cents = cents(invested) if invested not in (None, "") else (
        _holding_value(qty, pru, None) if qty is not None and pru is not None else None)
    fees = float(data.get("fees_pct") or 0)
    values = (account_id, (data.get("name") or "").strip() or "Placement", (data.get("code") or "").strip().upper(),
              asset_class, qty, price, pru, value_cents, invested_cents, fees, now_iso())
    if holding_id is None:
        cur = con.execute("INSERT INTO holdings(account_id, name, code, asset_class, quantity, unit_price, pru, "
                          "value_cents, invested_cents, fees_pct, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          values)
        holding_id = cur.lastrowid
        old_account = None
    else:
        old = con.execute("SELECT account_id FROM holdings WHERE id = ?", (holding_id,)).fetchone()
        if old is None:
            raise KeyError(f"Ligne {holding_id} introuvable")
        old_account = old["account_id"]
        con.execute("UPDATE holdings SET account_id = ?, name = ?, code = ?, asset_class = ?, quantity = ?, "
                    "unit_price = ?, pru = ?, value_cents = ?, invested_cents = ?, fees_pct = ?, updated_at = ? "
                    "WHERE id = ?", values + (holding_id,))
    refresh_from_holdings(con, account_id, on)
    if old_account and old_account != account_id:
        refresh_from_holdings(con, old_account, on)
    con.commit()
    return holding_id


def delete_holding(con: sqlite3.Connection, holding_id: int, on: date | None = None) -> None:
    row = con.execute("SELECT account_id FROM holdings WHERE id = ?", (holding_id,)).fetchone()
    if row is None:
        return
    con.execute("DELETE FROM holdings WHERE id = ?", (holding_id,))
    refresh_from_holdings(con, row["account_id"], on)
    con.commit()


def refresh_from_holdings(con: sqlite3.Connection, account_id: int, on: date | None = None) -> None:
    """La valeur d'un compte qui a des lignes = somme des lignes ; on garde la trace du jour."""
    total = con.execute("SELECT COALESCE(SUM(value_cents), 0) AS s, COUNT(*) AS n FROM holdings WHERE account_id = ?",
                        (account_id,)).fetchone()
    if not total["n"]:
        return
    on = on or today()
    con.execute("UPDATE accounts SET balance_cents = ?, balance_date = ?, balance_known = 1 WHERE id = ?",
                (total["s"], on.isoformat(), account_id))
    upsert_valuation(con, account_id, on, total["s"])


# --------------------------------------------------------------------------- objectifs
def list_goals(con: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in con.execute("SELECT * FROM goals ORDER BY id")]


def save_goal(con: sqlite3.Connection, data: dict, goal_id: int | None = None) -> int:
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("Donne un nom à l'objectif.")
    target = cents(data.get("target"))
    if not target or target <= 0:
        raise ValueError("Le montant visé doit être positif.")
    account_id = int(data["account_id"]) if data.get("account_id") not in (None, "", 0, "0") else None
    if account_id:
        get_account(con, account_id)
    deadline = data.get("deadline") or None
    if deadline:
        deadline = str(deadline)[:7]
        date.fromisoformat(deadline + "-01")
    values = (name, target, cents(data.get("saved") or 0), account_id, deadline, cents(data.get("monthly") or 0))
    if goal_id is None:
        cur = con.execute("INSERT INTO goals(name, target_cents, saved_cents, account_id, deadline, monthly_cents, "
                          "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)", values + (now_iso(),))
        goal_id = cur.lastrowid
    else:
        con.execute("UPDATE goals SET name = ?, target_cents = ?, saved_cents = ?, account_id = ?, deadline = ?, "
                    "monthly_cents = ? WHERE id = ?", values + (goal_id,))
    con.commit()
    return goal_id


def delete_goal(con: sqlite3.Connection, goal_id: int) -> None:
    con.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
    con.commit()


# --------------------------------------------------------------------------- sauvegarde
def export_all(con: sqlite3.Connection) -> dict:
    from patrimoine import __version__
    from patrimoine.db import BACKUP_TABLES
    return {"application": "patrimoine", "version": __version__, "exported_at": now_iso(),
            "tables": {t: [dict(r) for r in con.execute(f"SELECT * FROM {t}")]  # nosec B608
                       for t in BACKUP_TABLES}}


def wipe(con: sqlite3.Connection, keep_settings: bool = False, commit: bool = True) -> None:
    """Efface les données. keep_settings garde le prénom, les objectifs chiffrés et la configuration
    de la connexion bancaire (« Tout effacer » et « Effacer la démo »). Le verrou (tables auth_*) n'est
    jamais touché."""
    from patrimoine.db import TABLES
    for t in reversed(TABLES):
        if keep_settings and t == "settings":
            continue
        con.execute(f"DELETE FROM {t}")  # nosec B608
    con.execute("DELETE FROM sqlite_sequence WHERE name NOT LIKE 'auth_%'")
    if commit:
        con.commit()


DEMO_FORMAT = "Données de démonstration"


def has_data(con: sqlite3.Connection) -> bool:
    """Y a-t-il quelque chose à perdre : comptes, objectifs, règles ou budgets (saisis, importés ou de démo) ?"""
    return any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()  # nosec B608
               for t in ("accounts", "goals", "rules", "budgets"))


def data_origin(con: sqlite3.Connection) -> dict:
    """Y a-t-il des données de démo, des données réelles ? Sans démo chargée, tout ce qui existe a été saisi ou
    importé par l'utilisateur : ce sont des données réelles, même sans relevé ni banque (comptes tapés à la main)."""
    demo = con.execute("SELECT COUNT(*) FROM imports WHERE format = ?", (DEMO_FORMAT,)).fetchone()[0] > 0
    real = (con.execute("SELECT COUNT(*) FROM imports WHERE format != ?", (DEMO_FORMAT,)).fetchone()[0] > 0
            or con.execute("SELECT COUNT(*) FROM bank_links").fetchone()[0] > 0
            or (not demo and has_data(con)))
    return {"demo": demo, "real": real}


def account_history(con: sqlite3.Connection, account_id: int) -> int:
    """Opérations, lignes de placement et soldes enregistrés d'un compte : ce que sa suppression effacerait pour de
    bon. Un compte suivi à la main (livret dont on tape le solde) n'a que ses soldes : c'est tout son historique."""
    return sum(con.execute(f"SELECT COUNT(*) FROM {t} WHERE account_id = ?", (account_id,)).fetchone()[0]  # nosec B608
               for t in ("transactions", "holdings", "valuations"))


BANK_SETTINGS = ("eb_app_id", "eb_redirect_url")     # réglés seulement par /api/banques/config


def _restorable_setting(key: str, raw: str) -> bool:
    try:
        return setting_problem(key, json.loads(raw)) is None
    except ValueError:
        return False


# Sens des valeurs d'une sauvegarde : c'est un fichier qu'on peut modifier à la main ou recevoir d'un tiers. Une valeur
# hors de son domaine casserait des pages (date illisible) ou finirait dans l'interface (catégorie inventée) : les
# dates doivent être de vraies dates ; une catégorie, un type ou une classe inconnus reprennent la valeur neutre.
_RESTORE_DATES = {("accounts", "balance_date"), ("transactions", "date"), ("valuations", "date"),
                  ("imports", "date_min"), ("imports", "date_max")}
_RESTORE_MONTHS = {("goals", "deadline")}                       # échéance d'un objectif : « 2027-06 »
_RESTORE_STAMPS = {("accounts", "created_at"), ("imports", "created_at"), ("transactions", "created_at"),
                   ("holdings", "updated_at"), ("rules", "created_at"), ("goals", "created_at")}
_RESTORE_FALLBACK = {("accounts", "type"): (ACCOUNT_TYPES, "autre"),
                     ("transactions", "category"): (cats.BY_ID, "autres"),
                     ("transactions", "category_source"): ({"auto", "regle", "manuel", "transfert"}, "auto"),
                     ("holdings", "asset_class"): (ASSET_CLASSES, "autres")}
_RESTORE_REQUIRED = {("rules", "category"): cats.BY_ID,          # règle ou budget sans catégorie connue : ignoré
                     ("budgets", "category"): {c.id for c in cats.CATEGORIES if c.kind == "depense"}}
MAX_RESTORED_TEXT = 10_000


def _is_date(value: str) -> bool:
    try:
        return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)) and 1900 <= date.fromisoformat(value).year <= 2200
    except ValueError:
        return False


def _is_month(value: str) -> bool:
    return bool(re.fullmatch(r"\d{4}-\d{2}", value)) and _is_date(value + "-01")


def _is_stamp(value) -> bool:
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _check_value(table: str, column: str, kind: str, value) -> None:
    """Type attendu, et nombres plausibles : ni infini ni NaN (le lecteur JSON les accepte), ni montant de plus
    de 1 000 milliards d'euros ; textes bornés, dates lisibles."""
    kind = kind.upper()
    ok = (value is None or (kind.startswith("INTEGER") and isinstance(value, int)
                            and abs(value) <= (MAX_CENTS if column.endswith("_cents") else 2**62))
          or (kind.startswith("REAL") and isinstance(value, (int, float))
              and math.isfinite(value) and abs(value) <= MAX_EUROS)
          or (kind.startswith("TEXT") and isinstance(value, str) and len(value) <= MAX_RESTORED_TEXT))
    if ok and isinstance(value, str) and (table, column) in _RESTORE_DATES:
        ok = _is_date(value)
    if ok and isinstance(value, str) and (table, column) in _RESTORE_MONTHS:
        ok = _is_month(value)
    if not ok:
        raise ValueError(f"Sauvegarde abîmée : valeur inattendue dans {table}.{column}.")


def _restorable_row(table: str, row: dict) -> dict | None:
    """Ligne d'une sauvegarde ramenée aux valeurs que l'application sait afficher (None : ligne ignorée)."""
    row = dict(row)
    for (t, column), known in _RESTORE_REQUIRED.items():
        if t == table and row.get(column) not in known:
            return None
    for (t, column), (known, neutral) in _RESTORE_FALLBACK.items():
        if t == table and column in row and row[column] not in known:
            row[column] = neutral
    for t, column in _RESTORE_STAMPS:
        if t == table and column in row and not _is_stamp(row[column]):
            row[column] = now_iso()
    return row


def restore_all(con: sqlite3.Connection, data: dict) -> dict:
    """Remplace les données par celles d'une sauvegarde, en une seule transaction : si le fichier est abîmé,
    rien n'est effacé. La configuration bancaire en place est gardée (elle ne fait pas partie des sauvegardes)."""
    from patrimoine.db import BACKUP_TABLES
    if not isinstance(data, dict) or data.get("application") != "patrimoine" or not isinstance(data.get("tables"), dict):
        raise ValueError("Ce fichier n'est pas une sauvegarde de Patrimoine.")
    plan: dict[str, list[dict]] = {}
    for t in BACKUP_TABLES:
        rows = data["tables"].get(t) or []
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError(f"Sauvegarde abîmée : la table « {t} » est illisible. Rien n'a été modifié.")
        if t == "settings":
            rows = [r for r in rows if r.get("key") in DEFAULT_SETTINGS and r.get("key") not in BANK_SETTINGS
                    and isinstance(r.get("value"), str) and _restorable_setting(r["key"], r["value"])]
        else:
            rows = [r for r in (_restorable_row(t, r) for r in rows) if r is not None]
        plan[t] = rows
    bank = {k: v for k, v in get_settings(con).items() if k in BANK_SETTINGS}
    counts = {}
    try:
        wipe(con, commit=False)
        for t in BACKUP_TABLES:   # ordre des tables : les comptes avant ce qui en dépend
            columns = {r[1]: r[2] for r in con.execute(f"PRAGMA table_info({t})")}
            for row in plan[t]:
                keys = [k for k in row if k in columns]
                for k in keys:
                    _check_value(t, k, columns[k], row[k])
                # colonnes : seulement celles du schéma (PRAGMA), valeurs passées en paramètres
                con.execute(f"INSERT INTO {t}({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",  # nosec B608
                            [row[k] for k in keys])
            counts[t] = len(plan[t])
        for key, value in bank.items():
            con.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value)))
        con.commit()
    except (sqlite3.Error, ValueError, TypeError) as exc:
        con.rollback()
        detail = str(exc) if isinstance(exc, ValueError) else f"Sauvegarde abîmée ({exc})."
        raise ValueError(f"{detail} Rien n'a été modifié.") from exc
    return counts
