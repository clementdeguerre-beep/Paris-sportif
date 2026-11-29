"""Application web : API JSON + interface (static/). Lancée par `patrimoine dashboard`.

Écoute uniquement sur l'ordinateur (127.0.0.1) : les données ne quittent jamais la machine.
"""
from __future__ import annotations

import base64
import binascii
import json
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from patrimoine import __version__, analytics, config, db, demo, store
from patrimoine import categories as cats
from patrimoine.importers import csvbank

STATIC = Path(__file__).parent / "static"
PROJECT = Path(__file__).resolve().parents[3]
MAX_UPLOAD = 15 * 1024 * 1024


def code_version() -> str:
    """Identifiant de la version du code (commit git), comparé par scripts/lancer.sh."""
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%h", "--", "src", "pyproject.toml", "scripts"],
                             cwd=PROJECT, capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return __version__


VERSION = code_version()
app = FastAPI(title="Patrimoine", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


def get_con():
    con = db.connect()
    try:
        yield con
    finally:
        con.close()


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    fields = ", ".join(".".join(str(p) for p in e.get("loc", [])[1:]) for e in exc.errors())
    return JSONResponse({"detail": f"Valeur invalide : {fields or 'requête'}."}, status_code=422)


def bad(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(404, str(exc.args[0]) if exc.args else "Introuvable")
    return HTTPException(400, str(exc))


# --------------------------------------------------------------------------- pages
@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__VERSION__", VERSION)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": VERSION}


@app.get("/api/meta")
def meta(con=Depends(get_con)) -> dict:
    return {
        "version": VERSION,
        "categories": [{"id": c.id, "label": c.label, "kind": c.kind, "icon": c.icon} for c in cats.CATEGORIES],
        "account_types": store.ACCOUNT_TYPES,
        "asset_classes": store.ASSET_CLASSES,
        "accounts": [{"id": a["id"], "name": a["name"], "type": a["type"], "institution": a["institution"]}
                     for a in store.list_accounts(con)],
        "settings": store.get_settings(con),
        "budgets": {k: store.euros(v) for k, v in store.get_budgets(con).items()},
        "data_dir": str(config.data_dir()),
        "last_import": con.execute("SELECT MAX(created_at) FROM imports").fetchone()[0],
        "counts": {"transactions": con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],
                   "accounts": con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]},
    }


@app.get("/api/overview")
def overview(month: str | None = None, con=Depends(get_con)) -> dict:
    return analytics.overview(con, month)


@app.get("/api/spending")
def spending(month: str | None = None, con=Depends(get_con)) -> dict:
    return analytics.spending(con, month)


@app.get("/api/investments")
def investments(con=Depends(get_con)) -> dict:
    return analytics.investments(con)


@app.get("/api/goals")
def goals(con=Depends(get_con)) -> dict:
    return analytics.goals_page(con)


@app.get("/api/accounts")
def accounts(con=Depends(get_con)) -> dict:
    return analytics.accounts_page(con)


# --------------------------------------------------------------------------- opérations
@app.get("/api/transactions")
def transactions(month: str | None = None, q: str = "", category: str = "", account: int | None = None,
                 kind: str = "", limit: int = 100, offset: int = 0, con=Depends(get_con)) -> dict:
    return store.list_transactions(con, month=month, q=q, category=category, account_id=account, kind=kind,
                                   limit=max(1, min(limit, 1000)), offset=max(offset, 0))


class TxPatch(BaseModel):
    category: str | None = None
    note: str | None = None


@app.patch("/api/transactions/{tx_id}")
def patch_transaction(tx_id: int, body: TxPatch, con=Depends(get_con)) -> dict:
    try:
        return store.update_transaction(con, tx_id, category=body.category, note=body.note)
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc


@app.delete("/api/transactions/{tx_id}")
def remove_transaction(tx_id: int, con=Depends(get_con)) -> dict:
    store.delete_transaction(con, tx_id)
    return {"ok": True}


class TxNew(BaseModel):
    account_id: int
    date: str
    label: str
    amount: float
    category: str | None = None


@app.post("/api/transactions")
def new_transaction(body: TxNew, con=Depends(get_con)) -> dict:
    try:
        on = date.fromisoformat(body.date)
        if not body.label.strip():
            raise ValueError("Le libellé est vide.")
        tx_id = store.add_manual_transaction(con, body.account_id, on, body.label, store.cents(body.amount),
                                             body.category or None)
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc
    return {"id": tx_id}


# --------------------------------------------------------------------------- règles
class RuleNew(BaseModel):
    pattern: str
    category: str
    apply: bool = True


@app.get("/api/rules")
def rules(con=Depends(get_con)) -> list[dict]:
    return store.list_rules(con)


@app.post("/api/rules")
def new_rule(body: RuleNew, con=Depends(get_con)) -> dict:
    try:
        return store.add_rule(con, body.pattern, body.category, body.apply)
    except ValueError as exc:
        raise bad(exc) from exc


@app.delete("/api/rules/{rule_id}")
def remove_rule(rule_id: int, con=Depends(get_con)) -> dict:
    return {"updated": store.delete_rule(con, rule_id)}


# --------------------------------------------------------------------------- comptes
class AccountIn(BaseModel):
    name: str | None = None
    institution: str | None = None
    type: str | None = None
    balance: float | None = None


@app.post("/api/accounts")
def new_account(body: AccountIn, con=Depends(get_con)) -> dict:
    try:
        acc_id = store.create_account(con, body.name or "Compte", body.institution or "", body.type or "courant",
                                      store.cents(body.balance))
    except ValueError as exc:
        raise bad(exc) from exc
    return {"id": acc_id}


@app.patch("/api/accounts/{account_id}")
def patch_account(account_id: int, body: AccountIn, con=Depends(get_con)) -> dict:
    try:
        store.update_account(con, account_id, name=body.name, institution=body.institution, kind=body.type,
                             balance_cents=store.cents(body.balance))
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc
    return {"ok": True}


@app.delete("/api/accounts/{account_id}")
def remove_account(account_id: int, con=Depends(get_con)) -> dict:
    try:
        store.delete_account(con, account_id)
    except KeyError as exc:
        raise bad(exc) from exc
    return {"ok": True}


# --------------------------------------------------------------------------- import de relevés
class ImportIn(BaseModel):
    filename: str = ""
    content: str                      # fichier encodé en base64
    mapping: dict[str, Any] | None = None
    account_id: int | None = None
    new_account: AccountIn | None = None
    balance: float | None = None


def _decode_upload(body: ImportIn) -> bytes:
    try:
        data = base64.b64decode(body.content, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, "Fichier illisible.") from exc
    if len(data) > MAX_UPLOAD:
        raise HTTPException(400, "Fichier trop gros (15 Mo au plus).")
    return data


def _count_new(con, account_id: int | None, rows: list[csvbank.Row]) -> int | None:
    if not account_id or not rows:
        return None
    from collections import Counter
    dmin, dmax = min(r.date for r in rows), max(r.date for r in rows)
    existing = Counter({r["dedupe_key"]: r["n"] for r in con.execute(
        "SELECT dedupe_key, COUNT(*) AS n FROM transactions WHERE account_id = ? AND date BETWEEN ? AND ? "
        "GROUP BY dedupe_key", (account_id, dmin, dmax))})
    seen: Counter = Counter()
    new = 0
    for r in rows:
        key = csvbank.dedupe_key(r.date, r.amount_cents, r.label)
        seen[key] += 1
        new += seen[key] > existing.get(key, 0)
    return new


@app.post("/api/import/preview")
def import_preview(body: ImportIn, con=Depends(get_con)) -> dict:
    data = _decode_upload(body)
    try:
        res = csvbank.parse(data, body.mapping)
    except csvbank.ImportProblem as exc:
        raise HTTPException(400, str(exc)) from exc
    cz = store.categorizer(con)
    sample = []
    for r in sorted(res.rows, key=lambda r: r.date, reverse=True)[:12]:
        cat, _ = cz.categorize(f"{r.label} {r.extra}", r.amount_cents, r.bank_category)
        sample.append({"date": r.date, "label": r.label, "extra": r.extra, "amount": store.euros(r.amount_cents),
                       "category": cat, "category_label": cats.label(cat)})
    new = _count_new(con, body.account_id, res.rows)
    stem = Path(body.filename or "Compte").stem
    return {
        "format": res.format, "institution": res.institution, "encoding": res.encoding,
        "delimiter": {";": "point-virgule", ",": "virgule", "\t": "tabulation", "|": "barre"}.get(res.delimiter, res.delimiter),
        "decimal": res.decimal, "columns": res.columns, "mapping": res.mapping.as_dict(),
        "roles": csvbank.ROLE_LABELS, "warnings": res.warnings, "count": len(res.rows), "skipped": res.skipped,
        "date_min": res.date_min, "date_max": res.date_max, "balance": store.euros(res.balance_cents),
        "balance_source": res.balance_source, "sample": sample,
        "credits": store.euros(sum(r.amount_cents for r in res.rows if r.amount_cents > 0)),
        "debits": store.euros(sum(r.amount_cents for r in res.rows if r.amount_cents < 0)),
        "new": new, "duplicates": (len(res.rows) - new) if new is not None else None,
        "suggested_account": {"name": f"Compte {res.institution}" if res.institution else stem.replace("_", " ")[:40],
                              "institution": res.institution, "type": "courant"},
    }


@app.post("/api/import/commit")
def import_commit(body: ImportIn, con=Depends(get_con)) -> dict:
    data = _decode_upload(body)
    try:
        res = csvbank.parse(data, body.mapping)
    except csvbank.ImportProblem as exc:
        raise HTTPException(400, str(exc)) from exc
    if res.warnings or not res.rows:
        raise HTTPException(400, res.warnings[0] if res.warnings else "Aucune opération à importer.")
    try:
        if body.account_id:
            account_id = body.account_id
            store.get_account(con, account_id)
        else:
            na = body.new_account or AccountIn()
            account_id = store.create_account(con, na.name or "Compte", na.institution or res.institution,
                                              na.type or "courant", None)
        balance = store.cents(body.balance) if body.balance is not None else res.balance_cents
        stats = store.import_rows(con, account_id, res.rows, filename=body.filename, fmt=res.format,
                                  balance_cents=balance, balance_on=date.today() if body.balance is not None else None)
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc
    return stats | {"account_id": account_id}


# --------------------------------------------------------------------------- placements
class HoldingIn(BaseModel):
    account_id: int
    name: str = ""
    code: str = ""
    asset_class: str | None = None
    quantity: float | None = None
    unit_price: float | None = None
    pru: float | None = None
    value: float | None = None
    invested: float | None = None
    fees_pct: float | None = 0


@app.post("/api/holdings")
def new_holding(body: HoldingIn, con=Depends(get_con)) -> dict:
    try:
        return {"id": store.save_holding(con, body.model_dump())}
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc


@app.patch("/api/holdings/{holding_id}")
def patch_holding(holding_id: int, body: HoldingIn, con=Depends(get_con)) -> dict:
    try:
        return {"id": store.save_holding(con, body.model_dump(), holding_id)}
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc


@app.delete("/api/holdings/{holding_id}")
def remove_holding(holding_id: int, con=Depends(get_con)) -> dict:
    store.delete_holding(con, holding_id)
    return {"ok": True}


# --------------------------------------------------------------------------- objectifs
class GoalIn(BaseModel):
    name: str
    target: float
    saved: float | None = 0
    account_id: int | None = None
    deadline: str | None = None
    monthly: float | None = 0


@app.post("/api/goals")
def new_goal(body: GoalIn, con=Depends(get_con)) -> dict:
    try:
        return {"id": store.save_goal(con, body.model_dump())}
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc


@app.patch("/api/goals/{goal_id}")
def patch_goal(goal_id: int, body: GoalIn, con=Depends(get_con)) -> dict:
    try:
        return {"id": store.save_goal(con, body.model_dump(), goal_id)}
    except (KeyError, ValueError) as exc:
        raise bad(exc) from exc


@app.delete("/api/goals/{goal_id}")
def remove_goal(goal_id: int, con=Depends(get_con)) -> dict:
    store.delete_goal(con, goal_id)
    return {"ok": True}


# --------------------------------------------------------------------------- réglages et données
@app.get("/api/settings")
def settings(con=Depends(get_con)) -> dict:
    return store.get_settings(con)


@app.put("/api/settings")
def put_settings(body: dict[str, Any], con=Depends(get_con)) -> dict:
    try:
        return store.set_settings(con, body)
    except ValueError as exc:
        raise bad(exc) from exc


@app.put("/api/budgets")
def put_budgets(body: dict[str, float | None], con=Depends(get_con)) -> dict:
    try:
        return {k: store.euros(v) for k, v in store.set_budgets(con, body).items()}
    except ValueError as exc:
        raise bad(exc) from exc


@app.get("/api/export")
def export(con=Depends(get_con)) -> Response:
    payload = json.dumps(store.export_all(con), ensure_ascii=False, indent=1)
    name = f"patrimoine-sauvegarde-{date.today().isoformat()}.json"
    return Response(payload, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/restore")
def restore(body: dict[str, Any], con=Depends(get_con)) -> dict:
    try:
        return {"restored": store.restore_all(con, body)}
    except (ValueError, KeyError) as exc:
        raise bad(exc) from exc


@app.post("/api/demo")
def load_demo(con=Depends(get_con)) -> dict:
    return demo.load_demo(con)


class WipeIn(BaseModel):
    confirm: str


@app.post("/api/wipe")
def wipe(body: WipeIn, con=Depends(get_con)) -> dict:
    if body.confirm != "EFFACER":
        raise HTTPException(400, "Confirmation manquante.")
    store.wipe(con)
    return {"ok": True}
