"""Application web : API JSON + interface (static/). Lancée par `patrimoine dashboard`.

Écoute uniquement sur l'ordinateur (127.0.0.1) : les données ne quittent jamais la machine.
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import secrets
import subprocess
import threading
import time
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal

from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from patrimoine import __version__, analytics, cadenas, coffre, config, db, demo, store, verrou
from patrimoine import categories as cats
from patrimoine.importers import csvbank
from patrimoine.sync import enablebanking as eb
from patrimoine.web import verrou_api
from patrimoine.web.guard import Guard
from patrimoine.web.schemas import Strict
from patrimoine.web.verrou_api import confirmed, session as current_session

log = logging.getLogger("patrimoine")

STATIC = Path(__file__).parent / "static"
PROJECT = Path(__file__).resolve().parents[3]
MAX_UPLOAD = 15 * 1024 * 1024


GIT = ("/usr/bin/git", "/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git")


def code_version() -> str:
    """Identifiant de la version du code (commit git), comparé par scripts/lancer.sh. git est cherché à des
    emplacements fixes, pas dans le PATH : un « git » posé dans un dossier du PATH ne serait pas lancé."""
    git = next((g for g in GIT if os.path.isfile(g) and os.access(g, os.X_OK)), None)
    if git is None:
        return __version__
    try:
        out = subprocess.run([git, "log", "-1", "--format=%h", "--", "src", "pyproject.toml", "scripts"],
                             cwd=PROJECT, capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return __version__


VERSION = code_version()
_sync_lock = threading.Lock()       # une synchronisation bancaire à la fois


def autosync_loop(stop: threading.Event) -> None:
    """Synchronise les banques connectées peu après le premier déverrouillage, puis toutes les 6 heures tant que
    l'application reste ouverte. Avant le premier déverrouillage, les données sont encore chiffrées : on attend."""
    if stop.wait(20):
        return
    while True:
        delay = 60
        try:
            if coffre.is_open():
                delay = 1800
                con = db.connect()
                try:
                    if eb.due(con) and _sync_lock.acquire(blocking=False):
                        try:
                            eb.sync(con, eb.client_for(con))
                        finally:
                            _sync_lock.release()
                finally:
                    con.close()
                    coffre.persist()
        except coffre.Ferme:   # refermé entre-temps (arrêt de l'application)
            delay = 60
        except Exception:      # une panne réseau ne doit pas arrêter l'application
            log.exception("synchronisation automatique")
        if stop.wait(delay):
            return


# à chaque ouverture du coffre (premier déverrouillage depuis le lancement) : les virements entre ses propres
# comptes déjà enregistrés sortent des revenus et dépenses ; la clé bancaire d'une version précédente, en clair
# sur le disque, entre dans le coffre
coffre.on_open(store.link_internal_transfers)
coffre.on_open(eb.adopt_key_file)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    stop = threading.Event()
    if not os.environ.get("PATRIMOINE_NO_AUTOSYNC"):
        threading.Thread(target=autosync_loop, args=(stop,), daemon=True, name="autosync").start()
    yield
    stop.set()
    coffre.close()                     # dernier enregistrement, clé oubliée


app = FastAPI(title="Patrimoine", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# --------------------------------------------------------------------------- protections du serveur local
# - noms d'hôte autorisés : bloque le « DNS rebinding » (un domaine qui pointe soudain vers 127.0.0.1) ;
# - guard.py : anti-CSRF, verrou (jeton obligatoire sur /api), taille des requêtes, en-têtes de sécurité.
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
app.include_router(verrou_api.router)
app.add_middleware(Guard)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)     # ajouté en dernier : passe en premier


def save_vault() -> None:
    """Réécrit le fichier chiffré si la requête a modifié les données (sinon rien)."""
    try:
        coffre.persist()
    except Exception:                  # disque plein… : nouvel essai toutes les 2 s (coffre.py), noté au journal
        log.exception("enregistrement du coffre")


def get_con():
    con = db.connect()
    try:
        yield con
    finally:
        con.close()
        save_vault()


def get_ro():
    """Pages qui ne font que lire : connexion en lecture seule (moindre privilège)."""
    con = db.connect_readonly()
    try:
        yield con
    finally:
        con.close()


@app.exception_handler(verrou.LockError)
async def lock_refused(_: Request, exc: verrou.LockError):
    return JSONResponse({"detail": str(exc), **exc.extra}, status_code=exc.status)


@app.exception_handler(coffre.Ferme)
async def vault_closed(_: Request, exc: coffre.Ferme):
    """Données encore chiffrées (pas de déverrouillage par le PIN depuis le lancement) : écran de verrouillage."""
    return JSONResponse({"detail": str(exc), "locked": True}, status_code=401)


# bornes des entrées : montants finis et raisonnables, textes courts, mois au format AAAA-MM
Money = Annotated[float, Field(allow_inf_nan=False, ge=-1e12, le=1e12)]
Month = Annotated[str | None, Query(pattern=analytics.MONTH_PATTERN)]       # \d acceptait « 𝟐𝟎𝟐𝟓 » (A6-05)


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


# --------------------------------------------------------------------------- cadenas (https://localhost, facultatif)
@app.get("/api/https/sonde")
def https_probe(request: Request) -> Response:
    """Réponse vide, en https seulement : si la page http://localhost:8502 la reçoit, le navigateur reconnaît le
    certificat et la page peut passer en https sans tomber sur un avertissement (guard.https_probe)."""
    if request.url.scheme != "https":
        raise HTTPException(404, "Introuvable")
    return Response(status_code=204, headers={"Access-Control-Allow-Origin": f"http://{request.headers.get('host', '')}",
                                              "Vary": "Origin"})


@app.get("/api/https")
def https_state() -> dict:
    return cadenas.state()


@app.post("/api/https")
def https_create() -> dict:
    """Crée le certificat (autorité à usage unique, limitée à localhost) : à importer ensuite dans le navigateur."""
    return cadenas.create()


@app.delete("/api/https")
def https_remove() -> dict:
    cadenas.remove()
    return cadenas.state()


@app.get("/api/https/certificat")
def https_authority() -> Response:
    """L'autorité à importer dans le navigateur (certificat public, sans clé), vérifiée avant chaque envoi."""
    try:
        pem = cadenas.authority_pem()
    except FileNotFoundError:
        raise HTTPException(404, "Pas de certificat : active d'abord le cadenas.")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return Response(pem, media_type="application/x-x509-ca-cert",
                    headers={"Content-Disposition": f'attachment; filename="{cadenas.FILENAME}"'})


@app.get("/api/meta")
def meta(con=Depends(get_ro)) -> dict:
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
        "origin": store.data_origin(con),
        "bank": {"configured": eb.configured(con),
                 "links": con.execute("SELECT COUNT(*) FROM bank_links WHERE status != 'en_attente'").fetchone()[0],
                 "last_sync": con.execute("SELECT MAX(last_sync) FROM bank_links").fetchone()[0]},
        "counts": {"transactions": con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0],
                   "accounts": con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]},
    }


@app.get("/api/overview")
def overview(month: Month = None, con=Depends(get_ro)) -> dict:
    return analytics.overview(con, month)


@app.get("/api/spending")
def spending(month: Month = None, con=Depends(get_ro)) -> dict:
    return analytics.spending(con, month)


@app.get("/api/investments")
def investments(con=Depends(get_ro)) -> dict:
    return analytics.investments(con)


@app.get("/api/goals")
def goals(con=Depends(get_ro)) -> dict:
    return analytics.goals_page(con)


@app.get("/api/accounts")
def accounts(con=Depends(get_ro)) -> dict:
    return analytics.accounts_page(con)


# --------------------------------------------------------------------------- opérations
@app.get("/api/transactions")
def transactions(month: Month = None, q: Annotated[str, Query(max_length=200)] = "",
                 category: Annotated[str, Query(max_length=40)] = "", account: int | None = None,
                 kind: Annotated[str, Query(max_length=20)] = "", limit: int = 100, offset: int = 0,
                 con=Depends(get_ro)) -> dict:
    return store.list_transactions(con, month=month, q=q, category=category, account_id=account, kind=kind,
                                   limit=max(1, min(limit, 1000)), offset=max(offset, 0))


class TxPatch(Strict):
    category: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=500)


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


class TxNew(Strict):
    account_id: int
    date: str = Field(max_length=10)
    label: str = Field(max_length=300)
    amount: Money
    category: str | None = Field(default=None, max_length=40)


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
class RuleNew(Strict):
    pattern: str = Field(max_length=100)
    category: str = Field(max_length=40)
    apply: bool = True


@app.get("/api/rules")
def rules(con=Depends(get_ro)) -> list[dict]:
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
class AccountIn(Strict):
    name: str | None = Field(default=None, max_length=80)
    institution: str | None = Field(default=None, max_length=80)
    type: str | None = Field(default=None, max_length=20)
    balance: Money | None = None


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
def remove_account(account_id: int, s=Depends(current_session), con=Depends(get_con)) -> dict:
    """Un compte qui a un historique (opérations, lignes de placement, soldes enregistrés) part avec lui, pour de
    bon : comme pour « Tout effacer », le PIN doit avoir été tapé il y a peu. Un compte vide se supprime librement."""
    try:
        history = store.account_history(con, account_id)
        if history:
            verrou.require_confirmed(s)
        store.delete_account(con, account_id)
    except KeyError as exc:
        raise bad(exc) from exc
    if history:
        verrou.log_event(con, "compte_supprime", f"{history} élément{'s' if history > 1 else ''} d'historique "
                                                 "(opérations, placements, soldes)")
    return {"ok": True}


# --------------------------------------------------------------------------- import de relevés
class ImportIn(Strict):
    filename: str = Field(default="", max_length=255)
    content: str                      # fichier encodé en base64 (taille bornée par guard.py)
    mapping: dict[str, int | None] | None = Field(default=None, max_length=20)
    account_id: int | None = None
    new_account: AccountIn | None = None
    balance: Money | None = None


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
def import_preview(body: ImportIn, con=Depends(get_ro)) -> dict:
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
        "roles": csvbank.ROLE_LABELS, "warnings": res.warnings, "notes": res.notes, "count": len(res.rows),
        "skipped": res.skipped,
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
class HoldingIn(Strict):
    account_id: int
    name: str = Field(default="", max_length=120)
    code: str = Field(default="", max_length=30)
    asset_class: str | None = Field(default=None, max_length=30)
    quantity: Money | None = None
    unit_price: Money | None = None
    pru: Money | None = None
    value: Money | None = None
    invested: Money | None = None
    fees_pct: Annotated[float, Field(allow_inf_nan=False, ge=0, le=100)] | None = 0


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
class GoalIn(Strict):
    name: str = Field(max_length=80)
    target: Money
    saved: Money | None = 0
    account_id: int | None = None
    deadline: str | None = Field(default=None, max_length=10)
    monthly: Money | None = 0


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
def settings(con=Depends(get_ro)) -> dict:
    return store.get_settings(con)


@app.put("/api/settings")
def put_settings(body: dict[str, Any], con=Depends(get_con)) -> dict:
    # la connexion bancaire se règle par /api/banques/config, qui vérifie l'identifiant et l'adresse de retour
    if any(k in store.BANK_SETTINGS for k in body):
        raise HTTPException(400, "La connexion bancaire se règle dans Comptes → Connexion automatique.")
    try:
        return store.set_settings(con, body)
    except ValueError as exc:
        raise bad(exc) from exc


@app.put("/api/budgets")
def put_budgets(body: Annotated[dict[str, Annotated[float, Field(allow_inf_nan=False, ge=0, le=1e9)] | None],
                                Field(max_length=60)], con=Depends(get_con)) -> dict:
    try:
        return {k: store.euros(v) for k, v in store.set_budgets(con, body).items()}
    except ValueError as exc:
        raise bad(exc) from exc


@app.get("/api/export")
def export(_s=Depends(confirmed), con=Depends(get_con)) -> Response:
    verrou.log_event(con, "export")
    payload = json.dumps(store.export_all(con), ensure_ascii=False, indent=1)
    name = f"patrimoine-sauvegarde-{date.today().isoformat()}.json"
    return Response(payload, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/restore")
def restore(body: dict[str, Any], _s=Depends(confirmed), con=Depends(get_con)) -> dict:
    try:
        restored = store.restore_all(con, body)
    except (ValueError, KeyError) as exc:
        raise bad(exc) from exc
    verrou.log_event(con, "restauration", f"{restored.get('transactions', 0)} opérations")
    return {"restored": restored}


class DemoIn(Strict):
    confirm: str = ""


@app.post("/api/demo")
def load_demo(body: DemoIn, s=Depends(current_session), con=Depends(get_con)) -> dict:
    """La démo remplace toutes les données : dès qu'il y en a (même seulement saisies à la main), le PIN doit avoir
    été tapé il y a peu ; s'il s'agit de données réelles, il faut en plus taper DEMO."""
    if store.has_data(con):
        if store.data_origin(con)["real"] and body.confirm != "DEMO":
            raise HTTPException(400, "Des données réelles existent : la démo les remplacerait. Confirmation manquante.")
        verrou.require_confirmed(s)
        verrou.log_event(con, "demo")
    return demo.load_demo(con)


class WipeIn(Strict):
    confirm: str


@app.post("/api/wipe")
def wipe(body: WipeIn, _s=Depends(confirmed), con=Depends(get_con)) -> dict:
    """Efface toutes les données ; garde le prénom, les objectifs chiffrés et la connexion bancaire configurée."""
    if body.confirm != "EFFACER":
        raise HTTPException(400, "Confirmation manquante.")
    store.wipe(con, keep_settings=True)
    verrou.log_event(con, "effacement")
    return {"ok": True}


@app.post("/api/demo/effacer")
def clear_demo(s=Depends(current_session), con=Depends(get_con)) -> dict:
    """Efface la démo. Refusé s'il y a des données réelles (relevés, banques, ou comptes saisis à la main sans
    démo) : « Tout effacer » sert à ça. Comme tout effacement, le PIN doit avoir été tapé il y a peu."""
    if store.data_origin(con)["real"]:
        raise HTTPException(400, "Des données réelles (relevés, banques connectées ou comptes saisis à la main) "
                                 "existent : utilise « Tout effacer » dans Réglages si tu veux vraiment repartir de zéro.")
    if store.has_data(con):
        verrou.require_confirmed(s)
        verrou.log_event(con, "demo_effacee")
    store.wipe(con, keep_settings=True)
    return {"ok": True}


# --------------------------------------------------------------------------- connexion automatique (Enable Banking)
def _bank(exc: Exception) -> HTTPException:
    return HTTPException(400, str(exc))


@app.get("/api/banques")
def banques(con=Depends(get_ro)) -> dict:
    return eb.overview(con)


class BankConfigIn(Strict):
    app_id: str = Field(max_length=64)
    private_key: str | None = Field(default=None, max_length=20000)
    redirect_url: str = Field(default="", max_length=300)


@app.post("/api/banques/config")
def bank_config(body: BankConfigIn, _s=Depends(confirmed), con=Depends(get_con)) -> dict:
    try:
        eb.save_credentials(con, body.app_id, body.private_key, body.redirect_url)
    except eb.BankError as exc:
        raise _bank(exc) from exc
    verrou.log_event(con, "banque_config", "nouvelle clé" if body.private_key else "clé gardée")
    try:
        application = eb.client_for(con).application()
    except eb.BankError as exc:
        return {"ok": False, "message": str(exc)}
    adopted = eb.adopt_redirect(con, application)
    return {"ok": True, "adopted_redirect": adopted, "warnings": eb.check_application(application, eb.redirect_url(con)),
            "application": {k: application.get(k) for k in ("name", "environment", "active", "redirect_urls")
                            if k in application}}


@app.delete("/api/banques/config")
def bank_forget(_s=Depends(confirmed), con=Depends(get_con)) -> dict:
    eb.forget_credentials(con)
    verrou.log_event(con, "banque_oubli")
    return {"ok": True}


_aspsp_cache: dict[str, list] = {}
COUNTRY = r"^[A-Za-z]{2}$"         # code pays ISO à deux lettres : rien d'autre ne part vers la banque


@app.get("/api/banques/aspsps")
def bank_list(country: Annotated[str, Query(pattern=COUNTRY)] = "FR", con=Depends(get_ro)) -> list[dict]:
    country = country.upper()
    if country not in _aspsp_cache:
        try:
            items = eb.client_for(con).aspsps(country)
        except eb.BankError as exc:
            raise _bank(exc) from exc
        def personal(a: dict) -> bool:          # « personal » / « PERSONAL » ; absent = on suppose que oui
            types = [str(t).lower() for t in (a.get("psu_types") or [])]
            return not types or "personal" in types
        _aspsp_cache[country] = sorted(
            ({"name": a.get("name"), "country": a.get("country") or country, "logo": a.get("logo"),
              "beta": a.get("beta", False), "max_validity": a.get("maximum_consent_validity"),
              "personal": personal(a)} for a in items if a.get("name")),
            key=lambda a: a["name"].lower())
    return _aspsp_cache[country]


class BankConnectIn(Strict):
    name: str = Field(max_length=200)
    country: str = Field(pattern=COUNTRY)
    link_id: int | None = None
    max_validity: int | None = Field(default=None, ge=0, le=10**9)


@app.post("/api/banques/connexion")
def bank_connect(body: BankConnectIn, con=Depends(get_con)) -> dict:
    try:
        url = eb.start(con, eb.client_for(con), body.name, body.country, link_id=body.link_id,
                       max_validity_s=body.max_validity)
    except eb.BankError as exc:
        raise _bank(exc) from exc
    return {"url": url}


# résultat d'un retour de la banque, gardé ici et lu une seule fois par l'interface déverrouillée
_bank_returns: dict[str, tuple[float, dict]] = {}
_bank_returns_lock = threading.Lock()
BANK_RETURN_TTL = 900


def _keep_bank_return(result: dict) -> str:
    key = secrets.token_urlsafe(16)
    t = time.monotonic()
    with _bank_returns_lock:
        for old in [k for k, (at, _) in _bank_returns.items() if t - at > BANK_RETURN_TTL]:
            del _bank_returns[old]
        while len(_bank_returns) >= 20:
            _bank_returns.pop(next(iter(_bank_returns)))
        _bank_returns[key] = (t, result)
    return key


@app.get("/api/banques/retour")
def bank_return(code: Annotated[str, Query(max_length=2048)] = "", state: Annotated[str, Query(max_length=200)] = "",
                error: Annotated[str, Query(max_length=200)] = "",
                error_description: Annotated[str, Query(max_length=500)] = ""):
    """Adresse de retour déclarée chez Enable Banking : la banque y renvoie après l'identification. Elle s'ouvre
    avant le déverrouillage, donc n'importe quel site peut y envoyer le navigateur : sans demande en cours (« state »
    tiré au hasard ici), message fixe. Sinon, le résultat reste sur le serveur et l'adresse n'emporte qu'un numéro
    à usage unique : aucun texte ni numéro de lien choisi par un tiers n'arrive dans l'interface.
    Données encore chiffrées (l'application a redémarré pendant le passage à la banque) : la demande est perdue,
    même message fixe."""
    try:
        con = db.connect()
    except coffre.Ferme:
        return RedirectResponse("/#/comptes?retour=inconnu", status_code=303)
    try:
        if not eb.pending(con, state):
            return RedirectResponse("/#/comptes?retour=inconnu", status_code=303)
        try:
            result = {"link_id": eb.finish(con, code, state, error, error_description)}
        except eb.BankError as exc:
            result = {"error": str(exc)}
    finally:
        con.close()
        save_vault()
    return RedirectResponse(f"/#/comptes?retour={_keep_bank_return(result)}", status_code=303)


@app.get("/api/banques/retour/{key}")
def bank_return_result(key: str) -> dict:
    """Résultat d'un retour de la banque (lien ouvert ou refus expliqué), lu une seule fois après déverrouillage."""
    with _bank_returns_lock:
        item = _bank_returns.pop(key, None)
    if item is None or time.monotonic() - item[0] > BANK_RETURN_TTL:
        raise HTTPException(404, "Ce retour de la banque a déjà été affiché ou a expiré.")
    return item[1]


class BankPasteIn(Strict):
    url: str = Field(max_length=4096)


@app.post("/api/banques/retour")
def bank_return_pasted(body: BankPasteIn, con=Depends(get_con)) -> dict:
    """Quand la page de retour ne s'affiche pas : l'utilisateur colle l'adresse où la banque l'a renvoyé."""
    try:
        return {"link_id": eb.finish_pasted(con, body.url)}
    except eb.BankError as exc:
        raise _bank(exc) from exc


class BankChoiceIn(Strict):
    """Un compte bancaire et sa destination : un compte existant (son numéro), « new » ou « none »."""
    uid: str = Field(min_length=1, max_length=200)
    account_id: int | Literal["new", "none", ""] | None = None
    name: str | None = Field(default=None, max_length=80)
    type: str | None = Field(default=None, max_length=20)


class BankMapIn(Strict):
    link_id: int
    accounts: list[BankChoiceIn] = Field(max_length=50)


@app.post("/api/banques/comptes")
def bank_map(body: BankMapIn, con=Depends(get_con)) -> dict:
    try:
        eb.map_accounts(con, [a.model_dump() for a in body.accounts])
        with _sync_lock:
            return eb.sync(con, eb.client_for(con), link_id=body.link_id)
    except (eb.BankError, KeyError, ValueError) as exc:
        raise _bank(exc) from exc


class BankSyncIn(Strict):
    link_id: int | None = None


@app.post("/api/banques/synchroniser")
def bank_sync(body: BankSyncIn, con=Depends(get_con)) -> dict:
    if not _sync_lock.acquire(timeout=120):
        raise HTTPException(409, "Une synchronisation est déjà en cours.")
    try:
        return eb.sync(con, eb.client_for(con), link_id=body.link_id)
    except eb.BankError as exc:
        raise _bank(exc) from exc
    finally:
        _sync_lock.release()


@app.delete("/api/banques/liens/{link_id}")
def bank_remove(link_id: int, con=Depends(get_con)) -> dict:
    try:
        client = eb.client_for(con)
    except eb.BankError:
        client = None
    eb.remove_link(con, link_id, client)
    return {"ok": True}
