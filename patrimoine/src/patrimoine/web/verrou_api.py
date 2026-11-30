"""Routes du verrouillage : /api/verrou/… (voir verrou.py et guard.py pour ce qui est public)."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from patrimoine import db, verrou

router = APIRouter(prefix="/api/verrou")


def get_con():
    con = db.connect()
    try:
        yield con
    finally:
        con.close()


def session(request: Request) -> verrou.Session:
    s = getattr(request.state, "session", None)
    if s is None:                       # garde-fou : guard.py a déjà refusé la requête
        raise HTTPException(401, "Patrimoine est verrouillé.")
    return s


def refused(exc: verrou.LockError) -> JSONResponse:
    return JSONResponse({"detail": str(exc), **exc.extra}, status_code=exc.status)


def unlocked(con, result: dict) -> dict:
    return result | {"status": verrou.status(con)}


class PinIn(BaseModel):
    pin: str = Field(max_length=32)


class SetupIn(BaseModel):
    pin: str = Field(max_length=32)
    confirmation: str = Field(max_length=32)


class RecoveryIn(BaseModel):
    code: str = Field(max_length=64)


class ChangeIn(BaseModel):
    current: str | None = Field(default=None, max_length=32)
    new: str = Field(max_length=32)
    confirmation: str = Field(max_length=32)


class SettingsIn(BaseModel):
    idle_minutes: int | None = None
    background_seconds: int | None = None
    preferred: str | None = None


class CredentialIn(BaseModel):
    credential: dict[str, Any]
    attachment: str = Field(default="", max_length=20)


@router.get("")
def lock_status(con=Depends(get_con)) -> dict:
    return verrou.status(con)


@router.post("/creer")
def lock_setup(body: SetupIn, con=Depends(get_con)):
    try:
        return unlocked(con, verrou.setup(con, body.pin, body.confirmation))
    except verrou.LockError as exc:
        return refused(exc)


@router.post("/pin")
def lock_pin(body: PinIn, con=Depends(get_con)):
    try:
        return unlocked(con, verrou.unlock_pin(con, body.pin))
    except verrou.LockError as exc:
        return refused(exc)


@router.post("/secours")
def lock_recovery(body: RecoveryIn, con=Depends(get_con)):
    try:
        return unlocked(con, verrou.unlock_recovery(con, body.code))
    except verrou.LockError as exc:
        return refused(exc)


@router.post("/verrouiller")
def lock_now(request: Request) -> dict:
    from patrimoine.web.guard import bearer
    verrou.close_session(bearer(request.headers))
    return {"ok": True}


@router.post("/actif")
def heartbeat(_s=Depends(session), con=Depends(get_con)) -> dict:
    """L'interface signale une activité sans requête (lecture, défilement) : la session reste ouverte."""
    return {"ok": True, "idle_minutes": verrou.status(con)["idle_minutes"]}


@router.put("/reglages")
def lock_settings(body: SettingsIn, _s=Depends(session), con=Depends(get_con)):
    try:
        return verrou.update_settings(con, idle_minutes=body.idle_minutes, background_seconds=body.background_seconds,
                                      preferred=body.preferred)
    except verrou.LockError as exc:
        return refused(exc)


@router.post("/changer")
def lock_change(body: ChangeIn, request: Request, s=Depends(session), con=Depends(get_con)):
    try:
        verrou.change_pin(con, s, request.state.token, body.current, body.new, body.confirmation)
    except verrou.LockError as exc:
        return refused(exc)
    return {"ok": True, "status": verrou.status(con)}


@router.post("/secours/nouveau")
def lock_new_recovery(body: PinIn, _s=Depends(session), con=Depends(get_con)):
    try:
        return {"recovery_code": verrou.regenerate_recovery(con, body.pin)}
    except verrou.LockError as exc:
        return refused(exc)


# ---------------------------------------------------------------- biométrie (WebAuthn)
@router.get("/biometrie")
def passkeys(_s=Depends(session), con=Depends(get_con)) -> list[dict]:
    return verrou.list_passkeys(con)


@router.post("/biometrie/inscription/options")
def passkey_registration_options(request: Request, _s=Depends(session), con=Depends(get_con)):
    try:
        verrou.origin_for(request.headers.get("host", ""))
        return verrou.registration_options(con)
    except verrou.LockError as exc:
        return refused(exc)


@router.post("/biometrie/inscription")
def passkey_register(body: CredentialIn, request: Request, _s=Depends(session), con=Depends(get_con)):
    try:
        return verrou.register_passkey(con, body.credential, verrou.origin_for(request.headers.get("host", "")),
                                       body.attachment)
    except verrou.LockError as exc:
        return refused(exc)


@router.delete("/biometrie/{passkey_id}")
def passkey_delete(passkey_id: int, _s=Depends(session), con=Depends(get_con)) -> dict:
    verrou.delete_passkey(con, passkey_id)
    return {"ok": True, "status": verrou.status(con)}


@router.post("/biometrie/options")
def passkey_options(request: Request, con=Depends(get_con)):
    try:
        verrou.origin_for(request.headers.get("host", ""))
        return verrou.authentication_options(con)
    except verrou.LockError as exc:
        return refused(exc)


@router.post("/biometrie/verifier")
def passkey_unlock(body: CredentialIn, request: Request, con=Depends(get_con)):
    try:
        return unlocked(con, verrou.unlock_passkey(con, body.credential,
                                                   verrou.origin_for(request.headers.get("host", ""))))
    except verrou.LockError as exc:
        return refused(exc)
