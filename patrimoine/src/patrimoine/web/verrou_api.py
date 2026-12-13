"""Routes du verrouillage : /api/verrou/… (voir verrou.py et guard.py pour ce qui est public).

Les refus (verrou.LockError) sont transformés en réponses JSON par le gestionnaire déclaré dans api.py :
{"detail": message, …précisions} avec le bon code HTTP (401, 403 confirmation, 423, 429…).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from patrimoine import db, verrou
from patrimoine.web.schemas import Strict

router = APIRouter(prefix="/api/verrou")


def get_con():
    """Base du verrou (verrou.sqlite) : lisible avant le déverrouillage, sans aucune donnée financière."""
    con = db.connect_auth()
    try:
        yield con
    finally:
        con.close()


def session(request: Request) -> verrou.Session:
    s = getattr(request.state, "session", None)
    if s is None:                       # garde-fou : guard.py a déjà refusé la requête
        raise HTTPException(401, "Patrimoine est verrouillé.")
    return s


def confirmed(s: verrou.Session = Depends(session)) -> verrou.Session:
    """Actions sensibles : le PIN doit avoir été tapé il y a peu (déverrouillage ou confirmation)."""
    verrou.require_confirmed(s)
    return s


def origin(request: Request) -> str:
    """Origine attendue pour la biométrie : le port où ce serveur écoute vraiment et le schéma de la connexion
    (http, ou https avec le cadenas), jamais l'en-tête Host ni un en-tête X-Forwarded-* (ignorés, voir cli.py)."""
    verrou.check_host(request.headers.get("host", ""))
    server = request.scope.get("server") or ("localhost", 80)
    return verrou.expected_origin(server[1] or 80, request.scope.get("scheme", "http"))


def unlocked(con, result: dict) -> dict:
    return result | {"status": verrou.status(con)}


class PinIn(Strict):
    pin: str = Field(max_length=32)


class SetupIn(Strict):
    pin: str = Field(max_length=32)
    confirmation: str = Field(max_length=32)


class RecoveryIn(Strict):
    code: str = Field(max_length=64)


class ChangeIn(Strict):
    current: str | None = Field(default=None, max_length=32)
    new: str = Field(max_length=32)
    confirmation: str = Field(max_length=32)


class SettingsIn(Strict):
    idle_minutes: int | None = None
    background_seconds: int | None = None
    preferred: str | None = Field(default=None, max_length=20)


class CredentialIn(Strict):
    credential: dict[str, Any]
    attachment: str = Field(default="", max_length=20)
    prf: str | None = Field(default=None, max_length=64)      # secret PRF de l'appareil (base64url), s'il en donne un


class ConfirmIn(Strict):
    pin: str | None = Field(default=None, max_length=32)
    credential: dict[str, Any] | None = None
    prf: str | None = Field(default=None, max_length=64)


class LockIn(Strict):
    everywhere: bool = False


@router.get("")
def lock_status(con=Depends(get_con)) -> dict:
    return verrou.status(con)


@router.post("/creer")
def lock_setup(body: SetupIn, con=Depends(get_con)) -> dict:
    return unlocked(con, verrou.setup(con, body.pin, body.confirmation))


@router.post("/pin")
def lock_pin(body: PinIn, con=Depends(get_con)) -> dict:
    return unlocked(con, verrou.unlock_pin(con, body.pin))


@router.post("/secours")
def lock_recovery(body: RecoveryIn, con=Depends(get_con)) -> dict:
    return unlocked(con, verrou.unlock_recovery(con, body.code))


@router.post("/verrouiller")
def lock_now(request: Request, body: LockIn | None = None, con=Depends(get_con)) -> dict:
    """Ferme la session du jeton présenté ; « partout » (bouton Verrouiller) ferme aussi les autres onglets."""
    from patrimoine.web.guard import bearer
    token = bearer(request.headers)
    if body and body.everywhere and verrou.session_for(token, touch=False):
        verrou.close_all_sessions()
        verrou.log_event(con, "verrouillage_partout")
    verrou.close_session(token)
    return {"ok": True}


@router.get("/session")
def lock_session(s: verrou.Session = Depends(session)) -> dict:
    """Vérification régulière par l'interface (ne compte pas comme une activité : voir guard.py)."""
    return {"ok": True, "confirmed_for": max(0, int(s.confirmed_until - verrou.mono()))}


@router.post("/actif")
def heartbeat(_s=Depends(session), con=Depends(get_con)) -> dict:
    """L'interface signale une activité sans requête (lecture, défilement) : la session reste ouverte."""
    return {"ok": True, "idle_minutes": verrou.status(con)["idle_minutes"]}


@router.post("/confirmer")
def lock_confirm(body: ConfirmIn, request: Request, s=Depends(session), con=Depends(get_con)) -> dict:
    """Mode confirmé pour quelques minutes, par le PIN ou la biométrie."""
    if body.credential is not None:
        verrou.confirm_passkey(con, s, body.credential, origin(request), body.prf)
    else:
        verrou.confirm_pin(con, s, body.pin or "")
    return {"ok": True, "confirmed_for": verrou.CONFIRM_TTL}


@router.put("/reglages")
def lock_settings(body: SettingsIn, s=Depends(session), con=Depends(get_con)) -> dict:
    return verrou.update_settings(con, s, idle_minutes=body.idle_minutes, background_seconds=body.background_seconds,
                                  preferred=body.preferred)


@router.post("/changer")
def lock_change(body: ChangeIn, request: Request, s=Depends(session), con=Depends(get_con)) -> dict:
    recovery = verrou.change_pin(con, s, request.state.token, body.current, body.new, body.confirmation)
    return {"ok": True, "status": verrou.status(con)} | ({"recovery_code": recovery} if recovery else {})


@router.post("/secours/nouveau")
def lock_new_recovery(body: PinIn, _s=Depends(session), con=Depends(get_con)) -> dict:
    return {"recovery_code": verrou.regenerate_recovery(con, body.pin)}


@router.get("/journal")
def lock_journal(_s=Depends(session), con=Depends(get_con)) -> list[dict]:
    return verrou.journal(con)


# ---------------------------------------------------------------- biométrie (WebAuthn)
@router.get("/biometrie")
def passkeys(_s=Depends(session), con=Depends(get_con)) -> list[dict]:
    return verrou.list_passkeys(con)


@router.post("/biometrie/inscription/options")
def passkey_registration_options(request: Request, _s=Depends(confirmed), con=Depends(get_con)) -> dict:
    origin(request)
    return verrou.registration_options(con)


@router.post("/biometrie/inscription")
def passkey_register(body: CredentialIn, request: Request, _s=Depends(confirmed), con=Depends(get_con)) -> dict:
    return verrou.register_passkey(con, body.credential, origin(request), body.attachment, body.prf)


@router.delete("/biometrie/{passkey_id}")
def passkey_delete(passkey_id: int, _s=Depends(confirmed), con=Depends(get_con)) -> dict:
    verrou.delete_passkey(con, passkey_id)
    return {"ok": True, "status": verrou.status(con)}


@router.post("/biometrie/options")
def passkey_options(request: Request, con=Depends(get_con)) -> dict:
    origin(request)
    return verrou.authentication_options(con)


@router.post("/biometrie/verifier")
def passkey_unlock(body: CredentialIn, request: Request, con=Depends(get_con)) -> dict:
    return unlocked(con, verrou.unlock_passkey(con, body.credential, origin(request), body.prf))
