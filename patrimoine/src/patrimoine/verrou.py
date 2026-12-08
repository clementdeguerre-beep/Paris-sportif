"""Verrouillage de l'interface : code PIN à 6 chiffres, code de secours et biométrie (WebAuthn).

Ce que le verrou protège : l'accès à l'interface et à l'API (http://localhost:8502) par une autre
personne devant l'ordinateur déverrouillé, ou par un programme qui appellerait l'API.
Ce qu'il ne protège pas : les fichiers eux-mêmes (base SQLite, clé .pem) pour qui a déjà la main sur
la session Linux. Ceux-là sont protégés par les droits du système (lisibles par soi seul) et par le
chiffrement du dossier personnel de ChromeOS.

- Le PIN et le code de secours ne sont jamais stockés : seulement leur empreinte argon2id salée.
- Les essais sont comptés côté serveur (y compris après un redémarrage) : 5 essais libres, puis des
  blocages de plus en plus longs, puis, au 10e échec, le PIN est désactivé jusqu'au code de secours
  (ou à la biométrie).
- La biométrie passe par WebAuthn (clés d'accès) : l'empreinte ou le visage restent dans l'appareil
  (capteur du Chromebook, Windows Hello, Face ID du téléphone…). Patrimoine ne reçoit qu'une
  signature, vérifiée avec la clé publique enregistrée.
- Les sessions vivent en mémoire du serveur : un redémarrage verrouille tout. Le jeton n'est gardé
  par l'interface qu'en mémoire de l'onglet (ni cookie, ni stockage du navigateur).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from patrimoine import db

PIN_LENGTH = 6
FREE_TRIES = 5                                    # échecs avant le premier blocage
BLOCKS = {5: 30, 6: 60, 7: 300, 8: 900, 9: 3600}  # n-ième échec d'affilée -> attente (secondes)
PIN_DISABLED_AFTER = 10                           # au 10e échec : code de secours ou biométrie
RECOVERY_BLOCKS = {5: 60, 6: 300, 7: 900}         # puis 1 heure par échec
IDLE_CHOICES = (1, 2, 5, 10, 15, 30)              # minutes sans activité avant verrouillage
BACKGROUND_CHOICES = (0, 60, 300)                 # secondes en arrière-plan avant verrouillage
IDLE_GRACE = 60                                   # marge côté serveur (l'interface signale l'activité chaque minute)
SESSION_MAX_AGE = 12 * 3600                       # au-delà, on redemande le code même en activité
CHALLENGE_TTL = 300                               # durée de validité d'une demande biométrique
RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # ni 0/O ni 1/I/L : pas de confusion à la relecture
RECOVERY_LENGTH = 16                              # 31^16 ≈ 2^79 combinaisons
RP_ID = "localhost"                               # la biométrie n'existe que sur http://localhost:<port>
RP_NAME = "Patrimoine"
SETUP_CONFIRM_TTL = 600                           # juste après la création du PIN : le temps d'activer la biométrie
JOURNAL_PER_EVENT = 200                           # lignes gardées par type d'événement de sécurité


def _confirm_ttl() -> int:
    """Durée du « mode confirmé » après une saisie du PIN (5 min ; PATRIMOINE_CONFIRM_TTL pour les essais)."""
    try:
        return max(1, min(3600, int(os.environ.get("PATRIMOINE_CONFIRM_TTL") or 300)))
    except ValueError:
        return 300


CONFIRM_TTL = _confirm_ttl()



def make_hasher() -> PasswordHasher:
    """argon2id (RFC 9106, profil 64 Mio) : 3 passes, 64 Mio de mémoire, 4 fils, sel aléatoire de 16 octets."""
    return PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4, hash_len=32, salt_len=16)


HASHER = make_hasher()


def now() -> float:
    return time.time()


class LockError(Exception):
    """Refus expliqué à l'utilisateur ; `status` est le code HTTP, `extra` des précisions pour l'écran."""

    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


# --------------------------------------------------------------------------- codes trop simples
# codes très fréquents que les règles ci-dessous ne couvrent pas (motifs du pavé, nombres connus)
COMMON = {
    "147258", "258369", "369258", "963852", "852741", "741852", "147852", "258147", "852963", "369147",
    "159753", "357159", "951357", "753951", "159357", "357951", "147369", "963741", "741963", "789456",
    "456123", "123789", "789123", "321654", "654987", "987321", "102030", "010203", "112358", "314159",
    "271828", "142857", "100200", "200300", "520131", "520521", "201314", "131420", "123654", "654123",
    "123987", "121314", "212223", "135790", "246810", "142536", "123465", "123457", "123458", "123459",
    "123450", "012346", "741258", "852369", "258456", "456852", "753159", "202122", "123124", "123412",
    "123451", "124578", "125478", "134679", "147896", "963214", "321456", "987456", "741236", "236987",
    "159632", "357896", "951236", "102938", "019283", "564738", "918273", "123698", "987123", "369852",
}


def _valid_day(day: int, month: int) -> bool:
    if not 1 <= month <= 12:
        return False
    return 1 <= day <= (29 if month == 2 else 30 if month in (4, 6, 9, 11) else 31)


def looks_like_date(pin: str) -> bool:
    """JJMMAA, MMJJAA, AAMMJJ, AAAAMM ou MMAAAA : anniversaires et années se devinent vite."""
    a, b, c = int(pin[:2]), int(pin[2:4]), int(pin[4:])
    if _valid_day(a, b) or _valid_day(b, a) or _valid_day(c, b):
        return True
    year_first, year_last = int(pin[:4]), int(pin[2:])
    return (1930 <= year_first <= 2039 and 1 <= c <= 12) or (1 <= a <= 12 and 1930 <= year_last <= 2039)


def pin_problem(pin: str) -> str | None:
    """Pourquoi ce code est refusé (None s'il convient). Mêmes règles dans static/verrou.js."""
    if not isinstance(pin, str) or not re.fullmatch(r"\d{6}", pin):
        return "Le code PIN fait exactement 6 chiffres."
    if len(set(pin)) <= 2:
        return "Trop peu de chiffres différents (comme 111111 ou 121212) : choisis un code moins prévisible."
    digits = [int(ch) for ch in pin]
    steps = {(digits[i + 1] - digits[i]) % 10 for i in range(PIN_LENGTH - 1)}
    if len(steps) == 1 and steps <= {1, 2, 8, 9}:
        return "C'est une suite de chiffres (comme 123456 ou 654321) : trop facile à deviner."
    if pin == pin[::-1]:
        return "C'est un code miroir (comme 123321) : trop facile à deviner."
    if pin[:3] == pin[3:] or (pin[0] == pin[1] and pin[2] == pin[3] and pin[4] == pin[5]):
        return "Le code se répète (comme 123123 ou 112233) : trop facile à deviner."
    if pin in COMMON:
        return "Ce code fait partie des plus utilisés : choisis-en un autre."
    if looks_like_date(pin):
        return "Ce code ressemble à une date (anniversaire, année…) : choisis-en un autre."
    return None


# --------------------------------------------------------------------------- stockage
def _row(con: sqlite3.Connection) -> sqlite3.Row:
    """Ligne unique du verrou. Lecture seule d'ordinaire : aucune transaction d'écriture ne reste ouverte
    (sinon les requêtes simultanées s'attendraient les unes les autres)."""
    row = con.execute("SELECT * FROM auth_lock WHERE id = 1").fetchone()
    if row is None:
        con.execute("INSERT OR IGNORE INTO auth_lock(id) VALUES (1)")
        con.commit()
        row = con.execute("SELECT * FROM auth_lock WHERE id = 1").fetchone()
    return row


def _update(con: sqlite3.Connection, **values) -> None:
    values["updated_at"] = datetime.now().isoformat(timespec="seconds")
    sets = ", ".join(f"{k} = ?" for k in values)          # noms de colonnes : uniquement ceux de ce module
    con.execute(f"UPDATE auth_lock SET {sets} WHERE id = 1", list(values.values()))
    con.commit()
    invalidate_policy()


# --------------------------------------------------------------------------- journal de sécurité
EVENTS = {
    "creation": "Code PIN créé",
    "pin_ok": "Déverrouillé avec le code PIN",
    "pin_echec": "Code PIN incorrect",
    "pin_bloque": "Code PIN bloqué temporairement après plusieurs erreurs",
    "pin_desactive": "Code PIN bloqué après 10 erreurs",
    "secours_ok": "Déverrouillé avec le code de secours",
    "secours_echec": "Code de secours incorrect",
    "bio_ok": "Déverrouillé avec la biométrie",
    "bio_echec": "Biométrie refusée",
    "pin_change": "Code PIN modifié",
    "secours_nouveau": "Nouveau code de secours créé",
    "bio_ajout": "Appareil biométrique ajouté",
    "bio_retrait": "Appareil biométrique retiré",
    "reglages": "Réglages du verrouillage modifiés",
    "confirmation": "Action sensible confirmée",
    "verrouillage_partout": "Verrouillé sur tous les onglets",
    "reinitialisation": "Verrou réinitialisé en ligne de commande",
    "export": "Sauvegarde exportée",
    "restauration": "Sauvegarde restaurée",
    "effacement": "Toutes les données effacées",
    "demo": "Données remplacées par la démonstration",
    "demo_effacee": "Données de démonstration effacées",
    "compte_supprime": "Compte supprimé avec son historique",
    "banque_config": "Connexion Enable Banking configurée",
    "banque_oubli": "Connexion Enable Banking supprimée",
}
SUCCESS = ("creation", "pin_ok", "secours_ok", "bio_ok")
FAILURES = ("pin_echec", "secours_echec", "bio_echec")


def log_event(con: sqlite3.Connection, event: str, detail: str = "") -> None:
    """Trace d'une action sensible (jamais de code, de jeton ni de donnée bancaire).

    Chaque type d'événement garde ses JOURNAL_PER_EVENT dernières lignes (le journal reste borné : quelques
    milliers de lignes au plus). Une rafale d'échecs, que n'importe quel programme de l'ordinateur peut provoquer
    sans déverrouiller (réponses biométriques bidon), ne chasse donc que des échecs du même type : jamais la trace
    d'un export, d'un effacement, d'un changement de PIN ni des essais de PIN ratés."""
    con.execute("INSERT INTO auth_events(at, event, detail) VALUES (?, ?, ?)",
                (datetime.now().isoformat(timespec="seconds"), event, (detail or "")[:200]))
    con.execute("DELETE FROM auth_events WHERE event = ? AND id <= "
                "(SELECT MAX(id) FROM auth_events WHERE event = ?) - ?", (event, event, JOURNAL_PER_EVENT))
    con.commit()


def journal(con: sqlite3.Connection, limit: int = 50) -> list[dict]:
    rows = con.execute("SELECT at, event, detail FROM auth_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"at": r["at"], "event": r["event"], "label": EVENTS.get(r["event"], r["event"]), "detail": r["detail"]}
            for r in rows]


def failures_since_last_success(con: sqlite3.Connection) -> int:
    marks = ",".join("?" * len(SUCCESS))
    last = con.execute(f"SELECT MAX(id) FROM auth_events WHERE event IN ({marks})", SUCCESS).fetchone()[0] or 0
    marks = ",".join("?" * len(FAILURES))
    return con.execute(f"SELECT COUNT(*) FROM auth_events WHERE id > ? AND event IN ({marks})",
                       (last, *FAILURES)).fetchone()[0]


def configured(con: sqlite3.Connection) -> bool:
    return bool(_row(con)["pin_hash"])


def _hash(secret: str) -> str:
    return HASHER.hash(secret)


def _matches(stored: str | None, secret: str) -> bool:
    if not stored:
        return False
    try:
        return HASHER.verify(stored, secret)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def normalize_recovery(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def new_recovery_code() -> tuple[str, str]:
    """(code affiché une seule fois, empreinte stockée)."""
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH))
    shown = "-".join(raw[i:i + 4] for i in range(0, RECOVERY_LENGTH, 4))
    return shown, _hash(raw)


# --------------------------------------------------------------------------- état et réglages
def _pin_state(row: sqlite3.Row, t: float) -> dict:
    failures = row["pin_failures"]
    wait = max(0, int(round(row["pin_blocked_until"] - t)))
    return {"failures": failures, "wait": wait, "disabled": failures >= PIN_DISABLED_AFTER,
            "tries_before_block": max(0, FREE_TRIES - failures),
            "tries_before_disable": max(0, PIN_DISABLED_AFTER - failures)}


def status(con: sqlite3.Connection) -> dict:
    """État public du verrou : ce que l'écran de verrouillage doit afficher (aucune donnée personnelle)."""
    row = _row(con)
    count = con.execute("SELECT COUNT(*) FROM auth_passkeys").fetchone()[0]
    return {"configured": bool(row["pin_hash"]), "pin": _pin_state(row, now()), "passkeys": count,
            "preferred": row["preferred"] if count else "pin", "idle_minutes": row["idle_minutes"],
            "background_seconds": row["background_seconds"], "has_recovery": bool(row["recovery_hash"]),
            "recovery_wait": max(0, int(round(row["recovery_blocked_until"] - now())))}


def update_settings(con: sqlite3.Connection, session: "Session | None" = None, *, idle_minutes: int | None = None,
                    background_seconds: int | None = None, preferred: str | None = None) -> dict:
    values: dict = {}
    row = _row(con)
    if idle_minutes is not None:
        if idle_minutes not in IDLE_CHOICES:
            raise LockError(400, "Délai d'inactivité non proposé.")
        values["idle_minutes"] = idle_minutes
    if background_seconds is not None:
        if background_seconds not in BACKGROUND_CHOICES:
            raise LockError(400, "Délai en arrière-plan non proposé.")
        values["background_seconds"] = background_seconds
    if preferred is not None:
        if preferred not in ("pin", "biometrie"):
            raise LockError(400, "Méthode de déverrouillage inconnue.")
        values["preferred"] = preferred
    weaker = (values.get("idle_minutes", 0) > row["idle_minutes"]
              or values.get("background_seconds", -1) > row["background_seconds"])
    if weaker and session is not None:
        require_confirmed(session)              # verrouiller plus tard : seulement après avoir retapé le PIN
    if values:
        _update(con, **values)
        log_event(con, "reglages", ", ".join(f"{k}={v}" for k, v in values.items()))
    return status(con)


# --------------------------------------------------------------------------- sessions (en mémoire)
@dataclass
class Session:
    created: float
    last_seen: float
    method: str                 # creation | pin | secours | biometrie
    epoch: int
    must_change: bool = False   # après le code de secours : nouveau PIN obligatoire
    confirmed_until: float = 0  # « mode confirmé » : actions sensibles permises jusqu'à cette date


@dataclass
class Policy:
    epoch: int
    idle_minutes: int
    configured: bool
    read_at: float


_sessions: dict[str, Session] = {}
_lock = threading.Lock()            # sessions et défis biométriques
_attempts = threading.Lock()        # un seul essai de code à la fois : pas de rafale en parallèle
_policy: Policy | None = None
POLICY_TTL = 2.0                    # une réinitialisation faite en ligne de commande s'applique en 2 s


def _key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invalidate_policy() -> None:
    global _policy
    _policy = None


def policy() -> Policy:
    global _policy
    if _policy is None or now() - _policy.read_at > POLICY_TTL:
        con = db.connect()
        try:
            row = _row(con)
            _policy = Policy(row["epoch"], row["idle_minutes"], bool(row["pin_hash"]), now())
        finally:
            con.close()
    return _policy


def open_session(con: sqlite3.Connection, method: str, must_change: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    t = now()
    epoch = _row(con)["epoch"]
    # déverrouiller vaut confirmation pendant quelques minutes (sauf code de secours : nouveau PIN d'abord)
    confirmed = 0 if must_change else t + (SETUP_CONFIRM_TTL if method == "creation" else CONFIRM_TTL)
    with _lock:
        for key in [k for k, s in _sessions.items() if t - s.created > SESSION_MAX_AGE]:
            del _sessions[key]
        _sessions[_key(token)] = Session(t, t, method, epoch, must_change, confirmed)
    return token


def require_confirmed(session: Session) -> None:
    """Actions sensibles (export, restauration, effacement, banque, biométrie, verrou affaibli) : PIN récent."""
    if session.must_change or session.confirmed_until < now():
        raise LockError(403, "Confirme avec ton code PIN pour continuer.", confirm=True)


def confirm_pin(con: sqlite3.Connection, session: Session, pin: str) -> None:
    with _attempts:
        _check_pin(con, pin)
        session.confirmed_until = now() + CONFIRM_TTL
        log_event(con, "confirmation", "code PIN")


def session_for(token: str | None, touch: bool = True) -> Session | None:
    """La session de ce jeton si elle est encore valable (et on note l'activité)."""
    if not token or len(token) > 200:
        return None
    pol = policy()
    key = _key(token)
    t = now()
    with _lock:
        s = _sessions.get(key)
        if s is None:
            return None
        if (not pol.configured or s.epoch != pol.epoch or t - s.created > SESSION_MAX_AGE
                or t - s.last_seen > pol.idle_minutes * 60 + IDLE_GRACE):
            del _sessions[key]
            return None
        if touch:
            s.last_seen = t
        return s


def close_session(token: str | None) -> None:
    if token:
        with _lock:
            _sessions.pop(_key(token), None)


def close_other_sessions(token: str | None) -> None:
    keep = _key(token) if token else None
    with _lock:
        for key in [k for k in _sessions if k != keep]:
            del _sessions[key]


def close_all_sessions() -> None:
    with _lock:
        _sessions.clear()
        _challenges.clear()


# --------------------------------------------------------------------------- création, PIN, secours
def setup(con: sqlite3.Connection, pin: str, confirmation: str) -> dict:
    """Premier lancement : choix du PIN. Refusé dès qu'un PIN existe."""
    with _attempts:
        if configured(con):
            raise LockError(409, "Un code PIN existe déjà : déverrouille avec lui.")
        if pin != confirmation:
            raise LockError(400, "Les deux codes ne correspondent pas.")
        why = pin_problem(pin)
        if why:
            raise LockError(400, why)
        shown, recovery_hash = new_recovery_code()
        row = _row(con)
        _update(con, pin_hash=_hash(pin), recovery_hash=recovery_hash, pin_failures=0, pin_blocked_until=0,
                recovery_failures=0, recovery_blocked_until=0, epoch=row["epoch"] + 1,
                webauthn_user_id=row["webauthn_user_id"] or secrets.token_urlsafe(16),
                created_at=datetime.now().isoformat(timespec="seconds"))
        close_all_sessions()
        log_event(con, "creation")
        return {"token": open_session(con, "creation"), "recovery_code": shown}


def _register_failure(con: sqlite3.Connection, row: sqlite3.Row, t: float) -> LockError:
    failures = row["pin_failures"] + 1
    log_event(con, "pin_echec", f"{failures} d'affilée")
    if failures >= PIN_DISABLED_AFTER:
        _update(con, pin_failures=failures, pin_blocked_until=0)
        log_event(con, "pin_desactive")
        return LockError(423, f"Code incorrect. Après {PIN_DISABLED_AFTER} essais, le code PIN est bloqué : "
                              "déverrouille avec ton code de secours ou la biométrie.", disabled=True)
    wait = BLOCKS.get(failures, 0)
    _update(con, pin_failures=failures, pin_blocked_until=t + wait if wait else 0)
    if wait:
        log_event(con, "pin_bloque", _duration(wait))
        left = PIN_DISABLED_AFTER - failures
        return LockError(429, f"Code incorrect, trop d'essais d'affilée : attends {_duration(wait)} avant de réessayer. "
                              f"Encore {left} essai{'s' if left > 1 else ''} avant le blocage du code PIN.",
                         wait=wait, tries_before_disable=left)
    left = FREE_TRIES - failures
    return LockError(401, f"Code incorrect. Encore {left} essai{'s' if left > 1 else ''} avant un blocage temporaire.",
                     tries_before_block=left)


def _duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


def _check_pin(con: sqlite3.Connection, pin: str) -> None:
    """Vérifie le PIN en comptant l'essai ; lève LockError en cas d'échec ou de blocage."""
    row = _row(con)
    if not row["pin_hash"]:
        raise LockError(409, "Aucun code PIN n'est encore défini.")
    t = now()
    state = _pin_state(row, t)
    if state["disabled"]:
        raise LockError(423, "Le code PIN est bloqué après trop d'essais : déverrouille avec ton code de secours "
                             "ou la biométrie.", disabled=True)
    if state["wait"]:
        raise LockError(429, f"Trop d'essais : réessaie dans {_duration(state['wait'])}.", wait=state["wait"])
    if not isinstance(pin, str) or not re.fullmatch(r"\d{6}", pin) or not _matches(row["pin_hash"], pin):
        raise _register_failure(con, row, t)
    if row["pin_failures"] or row["pin_blocked_until"]:
        _update(con, pin_failures=0, pin_blocked_until=0)
    if HASHER.check_needs_rehash(row["pin_hash"]):
        _update(con, pin_hash=_hash(pin))


def _opened(con: sqlite3.Connection, event: str, method: str, must_change: bool = False) -> dict:
    """Session ouverte ; on signale les essais ratés depuis la dernière ouverture (tentative d'intrusion ?)."""
    failed = failures_since_last_success(con)
    log_event(con, event)
    return {"token": open_session(con, method, must_change=must_change), "must_change": must_change,
            "failed_attempts": failed}


def unlock_pin(con: sqlite3.Connection, pin: str) -> dict:
    with _attempts:
        _check_pin(con, pin)
        return _opened(con, "pin_ok", "pin")


def unlock_recovery(con: sqlite3.Connection, code: str) -> dict:
    with _attempts:
        row = _row(con)
        if not row["pin_hash"] or not row["recovery_hash"]:
            raise LockError(409, "Aucun code de secours n'est défini.")
        t = now()
        wait = max(0, int(round(row["recovery_blocked_until"] - t)))
        if wait:
            raise LockError(429, f"Trop d'essais : réessaie dans {_duration(wait)}.", wait=wait)
        raw = normalize_recovery(code)
        if len(raw) != RECOVERY_LENGTH or not _matches(row["recovery_hash"], raw):
            failures = row["recovery_failures"] + 1
            log_event(con, "secours_echec")
            wait = RECOVERY_BLOCKS.get(failures, 3600 if failures > max(RECOVERY_BLOCKS) else 0)
            _update(con, recovery_failures=failures, recovery_blocked_until=t + wait if wait else 0)
            if wait:
                raise LockError(429, f"Code de secours incorrect. Réessaie dans {_duration(wait)}.", wait=wait)
            raise LockError(401, "Code de secours incorrect.")
        # le code de secours prouve l'identité ; il est consommé (usage unique) et un nouveau PIN est exigé,
        # avec un nouveau code de secours donné à ce moment-là
        _update(con, recovery_hash=None, recovery_failures=0, recovery_blocked_until=0, pin_failures=0,
                pin_blocked_until=0)
        return _opened(con, "secours_ok", "secours", must_change=True)


def change_pin(con: sqlite3.Connection, session: Session, token: str, current: str | None, new: str,
               confirmation: str) -> str | None:
    """Nouveau PIN ; après un code de secours, renvoie le nouveau code de secours (l'ancien a été consommé)."""
    with _attempts:
        if not session.must_change:
            _check_pin(con, current or "")
        if new != confirmation:
            raise LockError(400, "Les deux nouveaux codes ne correspondent pas.")
        why = pin_problem(new)
        if why:
            raise LockError(400, why)
        if _matches(_row(con)["pin_hash"], new):
            raise LockError(400, "Choisis un code différent de l'ancien.")
        recovery = None
        if session.must_change:
            recovery, recovery_hash = new_recovery_code()
            _update(con, pin_hash=_hash(new), pin_failures=0, pin_blocked_until=0, recovery_hash=recovery_hash)
        else:
            _update(con, pin_hash=_hash(new), pin_failures=0, pin_blocked_until=0)
        session.must_change = False
        session.confirmed_until = now() + CONFIRM_TTL
        close_other_sessions(token)
        log_event(con, "pin_change")
        if recovery:
            log_event(con, "secours_nouveau")
        return recovery


def regenerate_recovery(con: sqlite3.Connection, pin: str) -> str:
    with _attempts:
        _check_pin(con, pin)
        shown, recovery_hash = new_recovery_code()
        _update(con, recovery_hash=recovery_hash, recovery_failures=0, recovery_blocked_until=0)
        log_event(con, "secours_nouveau")
        return shown


def reset(con: sqlite3.Connection) -> None:
    """Ligne de commande (« code oublié » sans code de secours) : efface PIN, secours et biométrie.
    Les données restent ; l'interface redemande un nouveau PIN au prochain affichage."""
    with _attempts:
        row = _row(con)
        con.execute("DELETE FROM auth_passkeys")
        _update(con, pin_hash=None, recovery_hash=None, pin_failures=0, pin_blocked_until=0, recovery_failures=0,
                recovery_blocked_until=0, preferred="pin", epoch=row["epoch"] + 1)
        close_all_sessions()
        log_event(con, "reinitialisation")


# --------------------------------------------------------------------------- biométrie (WebAuthn)
_challenges: dict[str, float] = {}      # défi (base64url) -> date limite ; un défi ne sert qu'une fois


def _remember_challenge(challenge: bytes, purpose: str) -> None:
    from webauthn.helpers import bytes_to_base64url
    t = now()
    with _lock:
        for key in [k for k, exp in _challenges.items() if exp < t]:
            del _challenges[key]
        while len(_challenges) >= 20:                     # garde-fou mémoire
            _challenges.pop(next(iter(_challenges)))
        _challenges[f"{purpose}:{bytes_to_base64url(challenge)}"] = t + CHALLENGE_TTL


def _take_challenge(credential: dict, purpose: str) -> bytes:
    """Défi présent dans la réponse du navigateur, s'il a bien été émis ici et n'a pas encore servi."""
    from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, parse_client_data_json
    try:
        client_data = parse_client_data_json(base64url_to_bytes(credential["response"]["clientDataJSON"]))
        challenge = client_data.challenge
    except Exception as exc:
        raise LockError(400, "Réponse biométrique illisible.") from exc
    with _lock:
        expires = _challenges.pop(f"{purpose}:{bytes_to_base64url(challenge)}", None)
    if not expires or expires < now():
        raise LockError(400, "Demande biométrique expirée ou déjà utilisée : réessaie.")
    return challenge


def expected_origin(port: int) -> str:
    """Origine attendue dans la réponse du navigateur : http://localhost et le port où CE serveur écoute.
    Jamais déduite de l'en-tête Host, que n'importe quel programme peut falsifier (une page piégée sur un
    autre port de localhost pourrait sinon faire valider sa propre réponse biométrique)."""
    return f"http://{RP_ID}:{int(port)}"


def check_host(host: str) -> None:
    if (host or "").split(":")[0] != RP_ID:
        raise LockError(400, f"La biométrie fonctionne seulement à l'adresse http://localhost (pas {host}).")


def list_passkeys(con: sqlite3.Connection) -> list[dict]:
    return [{"id": r["id"], "name": r["name"], "created_at": r["created_at"], "last_used_at": r["last_used_at"]}
            for r in con.execute("SELECT id, name, created_at, last_used_at FROM auth_passkeys ORDER BY id")]


def registration_options(con: sqlite3.Connection) -> dict:
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, AuthenticatorTransport,
                                          PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                          UserVerificationRequirement)
    row = _row(con)
    if not row["webauthn_user_id"]:
        _update(con, webauthn_user_id=secrets.token_urlsafe(16))
        row = _row(con)
    exclude = []
    for p in con.execute("SELECT credential_id, transports FROM auth_passkeys"):
        transports = []
        for t in json.loads(p["transports"] or "[]"):
            try:
                transports.append(AuthenticatorTransport(t))
            except ValueError:
                pass
        exclude.append(PublicKeyCredentialDescriptor(id=base64url_to_bytes(p["credential_id"]),
                                                     transports=transports or None))
    options = generate_registration_options(
        rp_id=RP_ID, rp_name=RP_NAME, user_name="patrimoine", user_display_name="Patrimoine",
        user_id=row["webauthn_user_id"].encode(), timeout=120000, exclude_credentials=exclude,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED))
    _remember_challenge(options.challenge, "inscription")
    return json.loads(options_to_json(options))


def register_passkey(con: sqlite3.Connection, credential: dict, origin: str, attachment: str = "") -> dict:
    from webauthn import verify_registration_response
    from webauthn.helpers import bytes_to_base64url
    from webauthn.helpers.exceptions import WebAuthnException
    if not isinstance(credential, dict):
        raise LockError(400, "Réponse biométrique illisible.")
    challenge = _take_challenge(credential, "inscription")
    try:
        verified = verify_registration_response(credential=credential, expected_challenge=challenge,
                                                expected_rp_id=RP_ID, expected_origin=origin,
                                                require_user_verification=True)
    except Exception as exc:                    # aucune trace interne renvoyée
        raise LockError(400, "La biométrie n'a pas pu être vérifiée : recommence.") from exc
    transports = [t for t in ((credential.get("response") or {}).get("transports") or [])
                  if t in ("usb", "nfc", "ble", "smart-card", "internal", "cable", "hybrid")]
    label = "Cet appareil" if attachment == "platform" else (
        "Téléphone ou clé de sécurité" if attachment == "cross-platform" else "Clé d'accès")
    name = f"{label} · ajoutée le {date.today().strftime('%d/%m/%Y')}"
    try:
        cur = con.execute("INSERT INTO auth_passkeys(credential_id, public_key, sign_count, transports, name, created_at) "
                          "VALUES (?, ?, ?, ?, ?, ?)",
                          (bytes_to_base64url(verified.credential_id), verified.credential_public_key,
                           verified.sign_count, json.dumps(transports), name,
                           datetime.now().isoformat(timespec="seconds")))
    except sqlite3.IntegrityError as exc:
        raise LockError(409, "Cette clé d'accès est déjà enregistrée.") from exc
    con.commit()
    log_event(con, "bio_ajout", label)
    return {"id": cur.lastrowid, "name": name}


def delete_passkey(con: sqlite3.Connection, passkey_id: int) -> None:
    deleted = con.execute("DELETE FROM auth_passkeys WHERE id = ?", (passkey_id,)).rowcount
    if not con.execute("SELECT COUNT(*) FROM auth_passkeys").fetchone()[0]:
        _update(con, preferred="pin")
    con.commit()
    if deleted:
        log_event(con, "bio_retrait")


def authentication_options(con: sqlite3.Connection) -> dict:
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import (AuthenticatorTransport, PublicKeyCredentialDescriptor,
                                          UserVerificationRequirement)
    if not configured(con):
        raise LockError(409, "Aucun code PIN n'est encore défini.")
    allow = []
    for p in con.execute("SELECT credential_id, transports FROM auth_passkeys"):
        transports = []
        for t in json.loads(p["transports"] or "[]"):
            try:
                transports.append(AuthenticatorTransport(t))
            except ValueError:
                pass
        allow.append(PublicKeyCredentialDescriptor(id=base64url_to_bytes(p["credential_id"]),
                                                   transports=transports or None))
    if not allow:
        raise LockError(404, "Aucune biométrie n'est enregistrée : utilise ton code PIN.")
    options = generate_authentication_options(rp_id=RP_ID, allow_credentials=allow, timeout=120000,
                                              user_verification=UserVerificationRequirement.REQUIRED)
    _remember_challenge(options.challenge, "deverrouillage")
    return json.loads(options_to_json(options))


def _verify_assertion(con: sqlite3.Connection, credential: dict, origin: str) -> None:
    """Vérifie une réponse biométrique (défi émis ici, origine, signature, vérification de l'utilisateur)."""
    from webauthn import verify_authentication_response
    from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
    if not isinstance(credential, dict):
        raise LockError(400, "Réponse biométrique illisible.")
    challenge = _take_challenge(credential, "deverrouillage")
    try:
        cred_id = bytes_to_base64url(base64url_to_bytes(str(credential.get("rawId") or credential.get("id") or "")))
    except Exception as exc:
        raise LockError(400, "Réponse biométrique illisible.") from exc
    row = con.execute("SELECT * FROM auth_passkeys WHERE credential_id = ?", (cred_id,)).fetchone()
    if row is None:
        log_event(con, "bio_echec", "clé inconnue")
        raise LockError(401, "Cette clé d'accès n'est pas (ou plus) enregistrée dans Patrimoine.")
    try:
        verified = verify_authentication_response(credential=credential, expected_challenge=challenge,
                                                  expected_rp_id=RP_ID, expected_origin=origin,
                                                  credential_public_key=row["public_key"],
                                                  credential_current_sign_count=row["sign_count"],
                                                  require_user_verification=True)
    except Exception as exc:                    # signature, origine, site, vérification absente…
        log_event(con, "bio_echec", "vérification refusée")
        raise LockError(401, "Biométrie refusée : la vérification a échoué. Utilise ton code PIN.") from exc
    con.execute("UPDATE auth_passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?",
                (verified.new_sign_count, datetime.now().isoformat(timespec="seconds"), row["id"]))
    con.commit()


def unlock_passkey(con: sqlite3.Connection, credential: dict, origin: str) -> dict:
    with _attempts:
        _verify_assertion(con, credential, origin)
        # la biométrie prouve l'identité : le PIN redevient utilisable s'il était bloqué
        if _row(con)["pin_failures"]:
            _update(con, pin_failures=0, pin_blocked_until=0)
        return _opened(con, "bio_ok", "biometrie")


def confirm_passkey(con: sqlite3.Connection, session: Session, credential: dict, origin: str) -> None:
    with _attempts:
        _verify_assertion(con, credential, origin)
        session.confirmed_until = now() + CONFIRM_TTL
        log_event(con, "confirmation", "biométrie")
