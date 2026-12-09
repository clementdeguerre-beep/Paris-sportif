"""Verrouillage de l'interface : code PIN à 6 chiffres, code de secours et biométrie (WebAuthn).

Ce que le verrou protège : l'accès à l'interface et à l'API (localhost:8502) par une autre
personne devant l'ordinateur déverrouillé, ou par un programme qui appellerait l'API ; et, avec le coffre
(coffre.py), les fichiers eux-mêmes : les données financières et la clé Enable Banking sont chiffrées sur le
disque avec une clé que seuls le PIN et le code de secours ouvrent.

- Le PIN et le code de secours ne sont jamais stockés. Chacun sert à dériver (argon2id, sel aléatoire) une clé
  qui enveloppe la clé des données (AES-256-GCM) : le bon code ouvre l'enveloppe, un mauvais échoue. Il n'y a
  donc rien d'autre à comparer, et deviner le PIN à partir des fichiers coûte une dérivation argon2id par essai.
- Après un redémarrage du serveur, le premier déverrouillage se fait avec le PIN ou le code de secours (comme
  un téléphone) : la biométrie prouve l'identité mais ne transporte aucune clé.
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

import base64
import fcntl
import hashlib
import json
import logging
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
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from patrimoine import cadenas, coffre, config, db

log = logging.getLogger("patrimoine.verrou")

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
    """Durée du « mode confirmé » après une saisie du PIN ou la biométrie (1 min : quelqu'un qui trouverait
    l'application ouverte juste après n'aurait que peu de temps ; PATRIMOINE_CONFIRM_TTL pour les essais)."""
    try:
        return max(1, min(3600, int(os.environ.get("PATRIMOINE_CONFIRM_TTL") or 60)))
    except ValueError:
        return 60


CONFIRM_TTL = _confirm_ttl()



def make_hasher() -> PasswordHasher:
    """argon2id (RFC 9106, profil 64 Mio) : vérifie encore les empreintes des versions sans coffre, le temps
    de les convertir au premier déverrouillage."""
    return PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4, hash_len=32, salt_len=16)


HASHER = make_hasher()

# dérivation de la clé qui enveloppe la clé des données : argon2id, 128 Mio, 3 passes, 4 fils (environ 0,1 à
# 0,5 s selon l'ordinateur, une fois par essai : c'est aussi le prix de chaque essai pour qui aurait copié les
# fichiers) ; bornes : une enveloppe modifiée sur le disque ne peut pas réclamer des gigaoctets de mémoire
KDF_DEFAULT = {"t": 3, "m": 128 * 1024, "p": 4}
KDF = dict(KDF_DEFAULT)
KDF_LIMITS = {"t": (1, 10), "m": (8, 1024 * 1024), "p": (1, 8)}
SLOT_AAD = b"patrimoine-cle-des-donnees-1"
PIN_FIRST = ("Patrimoine vient de démarrer : déverrouille une première fois avec ton code PIN (il ouvre tes "
             "données chiffrées). Ensuite, la biométrie suffit.")
VAULT_UNREADABLE = ("Le code est bon, mais le fichier chiffré des données (patrimoine.coffre) est illisible : abîmé "
                    "ou modifié. Remets une copie intacte de ce fichier si tu en as une ; sinon, « patrimoine verrou "
                    "reinitialiser » repart de zéro et tu pourras restaurer une sauvegarde exportée.")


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


# --------------------------------------------------------------------------- clé des données (enveloppes)
def _derive(secret: str, salt: bytes, kdf: dict) -> bytes:
    return hash_secret_raw(secret.encode(), salt, time_cost=kdf["t"], memory_cost=kdf["m"], parallelism=kdf["p"],
                           hash_len=32, type=Type.ID)


def make_slot(data_key: bytes, secret: str) -> str:
    """Enveloppe de la clé des données, ouverte par `secret` (PIN ou code de secours normalisé)."""
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    sealed = AESGCM(_derive(secret, salt, KDF)).encrypt(nonce, bytes(data_key), SLOT_AAD)
    return json.dumps({"v": 1, "kdf": "argon2id", **KDF, "salt": base64.b64encode(salt).decode(),
                       "nonce": base64.b64encode(nonce).decode(), "cle": base64.b64encode(sealed).decode()})


def open_slot(slot: str | None, secret: str) -> bytes | None:
    """Clé des données si `secret` est le bon (le chiffrement authentifié tient lieu de vérification), sinon None."""
    if not slot:
        return None
    try:
        d = json.loads(slot)
        kdf = {k: int(d[k]) for k in ("t", "m", "p")}
        if d.get("v") != 1 or any(not lo <= kdf[k] <= hi for k, (lo, hi) in KDF_LIMITS.items()):
            return None
        salt, nonce, sealed = (base64.b64decode(d[k], validate=True) for k in ("salt", "nonce", "cle"))
        return AESGCM(_derive(secret, salt, kdf)).decrypt(nonce, sealed, SLOT_AAD)
    except (InvalidTag, ValueError, KeyError, TypeError, AttributeError):
        return None


def _slot_outdated(slot: str) -> bool:
    try:
        d = json.loads(slot)
        return any(int(d[k]) != v for k, v in KDF.items())
    except (ValueError, KeyError, TypeError):
        return False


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
    "chiffrement": "Données chiffrées sur le disque (nouveau code de secours)",
    "coffre_recree": "Fichier chiffré introuvable : coffre vide recréé",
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


def _pin_usable(row: sqlite3.Row) -> bool:
    return bool(row["pin_slot"] or row["pin_hash"])


def _set_up(row: sqlite3.Row) -> bool:
    """Verrou en place : un PIN, ou seulement le code de secours (PIN oublié pendant la conversion d'une version
    sans coffre : le code de secours ouvre les données jusqu'au choix du nouveau PIN)."""
    return _pin_usable(row) or bool(row["recovery_slot"])


def configured(con: sqlite3.Connection) -> bool:
    return _set_up(_row(con))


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
    """(code affiché une seule fois, même code normalisé qui sert à envelopper la clé des données)."""
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH))
    shown = "-".join(raw[i:i + 4] for i in range(0, RECOVERY_LENGTH, 4))
    return shown, raw


# --------------------------------------------------------------------------- état et réglages
def _pin_state(row: sqlite3.Row, t: float) -> dict:
    failures = row["pin_failures"]
    wait = max(0, int(round(row["pin_blocked_until"] - t)))
    disabled = failures >= PIN_DISABLED_AFTER or (_set_up(row) and not _pin_usable(row))
    return {"failures": failures, "wait": wait, "disabled": disabled,
            "tries_before_block": max(0, FREE_TRIES - failures),
            "tries_before_disable": max(0, PIN_DISABLED_AFTER - failures)}


def status(con: sqlite3.Connection) -> dict:
    """État public du verrou : ce que l'écran de verrouillage doit afficher (aucune donnée personnelle)."""
    row = _row(con)
    count = con.execute("SELECT COUNT(*) FROM auth_passkeys").fetchone()[0]
    return {"configured": _set_up(row), "pin": _pin_state(row, now()), "passkeys": count,
            "preferred": row["preferred"] if count else "pin", "idle_minutes": row["idle_minutes"],
            "background_seconds": row["background_seconds"],
            # code de secours qui vient de servir : plus disponible (un nouveau vient avec le nouveau PIN)
            "has_recovery": bool(row["recovery_slot"] or row["recovery_hash"]) and not _recovery_in_progress(),
            "recovery_wait": max(0, int(round(row["recovery_blocked_until"] - now()))),
            "vault_open": coffre.is_open(),
            "https": cadenas.context() is not None}       # cadenas : la page passe en https si le navigateur le reconnaît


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


class _OneAttemptAtATime:
    """Un seul essai de code à la fois : entre les fils de ce processus, et entre processus (l'application et la
    ligne de commande lisent le même compteur d'échecs). Des essais lancés en parallèle ne passent donc pas entre
    deux mises à jour du compteur."""

    def __init__(self):
        self._thread = threading.Lock()
        self._fd: int | None = None

    def __enter__(self):
        self._thread.acquire()
        try:
            coffre._prepare_dir()
            fd = os.open(config.data_dir() / ".essais.verrou", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except BaseException:
                os.close(fd)
                raise
        except BaseException:
            self._thread.release()
            raise
        self._fd = fd
        return self

    def __exit__(self, *exc) -> None:
        fd, self._fd = self._fd, None
        try:
            if fd is not None:
                os.close(fd)                # libère aussi le verrou de fichier
        finally:
            self._thread.release()


_attempts = _OneAttemptAtATime()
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
        con = db.connect_auth()
        try:
            row = _row(con)
            _policy = Policy(row["epoch"], row["idle_minutes"], _set_up(row), now())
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


def _recovery_in_progress() -> bool:
    """Une session ouverte par le code de secours attend-elle encore son nouveau PIN ? Le code reste alors valable
    sur le disque (sans lui, un redémarrage avant le nouveau PIN rendrait les données illisibles), mais il ne doit
    pas servir une deuxième fois : à quelqu'un qui l'aurait vu taper, par exemple."""
    pol = policy()
    t = now()
    with _lock:
        return any(s.must_change and s.method == "secours" and s.epoch == pol.epoch
                   and t - s.created <= SESSION_MAX_AGE and t - s.last_seen <= pol.idle_minutes * 60 + IDLE_GRACE
                   for s in _sessions.values())


# --------------------------------------------------------------------------- coffre (données chiffrées)
def _forget_legacy() -> None:
    """Supprime l'ancienne base en clair une fois ses données dans le coffre (un échec ne bloque rien)."""
    try:
        coffre.remove_legacy()
    except OSError:
        log.exception("suppression de l'ancienne base en clair")


def _open_vault(con: sqlite3.Connection, key: bytes) -> None:
    """Ouvre le coffre avec la clé sortie d'une enveloppe. Sans fichier chiffré : conversion interrompue à terminer
    (base en clair encore là), ou fichier disparu (coffre vide recréé, noté au journal)."""
    try:
        if coffre.is_open():
            if not coffre.same_key(key):          # enveloppe remplacée sur le disque : on ne ferme rien
                raise coffre.Illisible()
            return
        if coffre.exists():
            coffre.open(key)
            # base en clair déjà chiffrée lors d'une conversion, mais pas supprimée (coupure, erreur) : on termine.
            # Une base en clair sans ce repère (retour à une ancienne version…) n'est ni lue ni effacée.
            if coffre.legacy_left_behind():
                _forget_legacy()
            return
        legacy = coffre.legacy_path()
        had_legacy = legacy.exists()
        coffre.create(key, legacy if had_legacy else None)
    except coffre.Illisible as exc:
        raise LockError(409, VAULT_UNREADABLE, unreadable=True) from exc
    except coffre.Occupe as exc:
        raise LockError(409, str(exc), busy=True) from exc
    if had_legacy:
        _forget_legacy()
    else:
        log_event(con, "coffre_recree")


def _restore(con: sqlite3.Connection, row: sqlite3.Row, *columns: str) -> None:
    _update(con, **{c: row[c] for c in columns})


def _encrypt_legacy(con: sqlite3.Connection, *, pin: str | None = None, recovery: str | None = None) -> str | None:
    """Premier déverrouillage après une version sans coffre (PIN et code de secours gardés en empreintes, base en
    clair) : nouvelle clé de données, enveloppée par le code qui vient d'être vérifié ; la base en clair est
    chiffrée puis supprimée.

    Avec le PIN : l'ancien code de secours n'était connu que par son empreinte, il ne peut pas envelopper la clé ;
    un nouveau est tiré et renvoyé (à montrer une fois). Avec le code de secours (PIN oublié) : c'est lui qui ouvre
    les données jusqu'au nouveau PIN, qui donnera aussi un nouveau code de secours."""
    row = _row(con)
    key = coffre.new_key()
    shown = None
    if pin is not None:
        shown, raw = new_recovery_code()
        slots = {"pin_slot": make_slot(key, pin), "recovery_slot": make_slot(key, raw)}
    else:
        slots = {"pin_slot": None, "recovery_slot": make_slot(key, recovery or "")}
    # enveloppes d'abord : après une coupure juste après, le prochain déverrouillage termine la conversion
    _update(con, **slots, pin_hash=None, recovery_hash=None)
    try:
        coffre.create(key, coffre.legacy_path())
    except BaseException as exc:
        _restore(con, row, "pin_slot", "recovery_slot", "pin_hash", "recovery_hash")
        if isinstance(exc, coffre.Occupe):
            raise LockError(409, str(exc), busy=True) from exc
        raise
    _forget_legacy()
    log_event(con, "chiffrement")
    return shown


def _unlock_with_pin(con: sqlite3.Connection, pin: str) -> str | None:
    key = _check_pin(con, pin)
    if key is None:
        return _encrypt_legacy(con, pin=pin)
    _open_vault(con, key)
    return None


def open_vault_with_pin(con: sqlite3.Connection, pin: str) -> str | None:
    """Ligne de commande : PIN vérifié (l'essai compte, comme dans l'interface) puis données ouvertes. Renvoie un
    nouveau code de secours quand ce déverrouillage vient de chiffrer les données d'une version précédente (à
    montrer une fois), sinon None."""
    with _attempts:
        recovery = _unlock_with_pin(con, pin)
        log_event(con, "pin_ok", "ligne de commande")
        return recovery


# --------------------------------------------------------------------------- création, PIN, secours
def setup(con: sqlite3.Connection, pin: str, confirmation: str) -> dict:
    """Premier lancement : choix du PIN et création du coffre (avec les données d'une version précédente, s'il y
    en a). Refusé dès qu'un PIN existe, et tant qu'un coffre existe : effacer le verrou ne donne pas les données."""
    with _attempts:
        if configured(con):
            raise LockError(409, "Un code PIN existe déjà : déverrouille avec lui.")
        if coffre.exists() or coffre.is_open():
            raise LockError(409, "Des données chiffrées existent déjà, mais plus aucun code pour les ouvrir. Si tu as "
                                 "perdu ton code PIN et ton code de secours, « patrimoine verrou reinitialiser » "
                                 "repart de zéro (tu pourras restaurer une sauvegarde exportée).")
        if pin != confirmation:
            raise LockError(400, "Les deux codes ne correspondent pas.")
        why = pin_problem(pin)
        if why:
            raise LockError(400, why)
        shown, raw = new_recovery_code()
        key = coffre.new_key()
        row = _row(con)
        _update(con, pin_slot=make_slot(key, pin), recovery_slot=make_slot(key, raw), pin_hash=None,
                recovery_hash=None, pin_failures=0, pin_blocked_until=0, recovery_failures=0,
                recovery_blocked_until=0, epoch=row["epoch"] + 1,
                webauthn_user_id=row["webauthn_user_id"] or secrets.token_urlsafe(16),
                created_at=datetime.now().isoformat(timespec="seconds"))
        try:
            coffre.create(key, coffre.legacy_path())
        except BaseException as exc:
            _restore(con, row, "pin_slot", "recovery_slot", "pin_hash", "recovery_hash")
            if isinstance(exc, coffre.Occupe):
                raise LockError(409, str(exc), busy=True) from exc
            raise
        _forget_legacy()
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


def _check_pin(con: sqlite3.Connection, pin: str) -> bytes | None:
    """Vérifie le PIN en comptant l'essai et renvoie la clé des données (None : PIN juste, mais gardé en empreinte
    par une version sans coffre). Lève LockError en cas d'échec ou de blocage."""
    row = _row(con)
    if not _pin_usable(row):
        if row["recovery_slot"]:
            raise LockError(423, "Ton nouveau code PIN n'a pas encore été choisi : déverrouille avec ton code de "
                                 "secours.", disabled=True)
        raise LockError(409, "Aucun code PIN n'est encore défini.")
    t = now()
    state = _pin_state(row, t)
    if state["disabled"]:
        raise LockError(423, "Le code PIN est bloqué après trop d'essais : déverrouille avec ton code de secours "
                             "ou la biométrie.", disabled=True)
    if state["wait"]:
        raise LockError(429, f"Trop d'essais : réessaie dans {_duration(state['wait'])}.", wait=state["wait"])
    key = None
    ok = isinstance(pin, str) and re.fullmatch(r"\d{6}", pin) is not None
    if ok and row["pin_slot"]:
        key = open_slot(row["pin_slot"], pin)
        ok = key is not None
    elif ok:
        ok = _matches(row["pin_hash"], pin)
    if not ok:
        raise _register_failure(con, row, t)
    if row["pin_failures"] or row["pin_blocked_until"]:
        _update(con, pin_failures=0, pin_blocked_until=0)
    if key is not None and _slot_outdated(row["pin_slot"]):
        _update(con, pin_slot=make_slot(key, pin))              # réglage de dérivation renforcé depuis
    return key


def _opened(con: sqlite3.Connection, event: str, method: str, must_change: bool = False) -> dict:
    """Session ouverte ; on signale les essais ratés depuis la dernière ouverture (tentative d'intrusion ?)."""
    failed = failures_since_last_success(con)
    log_event(con, event)
    return {"token": open_session(con, method, must_change=must_change), "must_change": must_change,
            "failed_attempts": failed}


def unlock_pin(con: sqlite3.Connection, pin: str) -> dict:
    with _attempts:
        recovery = _unlock_with_pin(con, pin)
        return _opened(con, "pin_ok", "pin") | ({"recovery_code": recovery} if recovery else {})


def unlock_recovery(con: sqlite3.Connection, code: str) -> dict:
    with _attempts:
        row = _row(con)
        if not (row["recovery_slot"] or row["recovery_hash"]):
            raise LockError(409, "Aucun code de secours n'est défini.")
        if _recovery_in_progress():
            raise LockError(409, "Ce code de secours vient déjà de servir : choisis ton nouveau code PIN dans la "
                                 "fenêtre où tu l'as tapé (un nouveau code de secours te sera donné).")
        t = now()
        wait = max(0, int(round(row["recovery_blocked_until"] - t)))
        if wait:
            raise LockError(429, f"Trop d'essais : réessaie dans {_duration(wait)}.", wait=wait)
        raw = normalize_recovery(code)
        key = None
        ok = len(raw) == RECOVERY_LENGTH
        if ok and row["recovery_slot"]:
            key = open_slot(row["recovery_slot"], raw)
            ok = key is not None
        elif ok:
            ok = _matches(row["recovery_hash"], raw)
        if not ok:
            failures = row["recovery_failures"] + 1
            log_event(con, "secours_echec")
            wait = RECOVERY_BLOCKS.get(failures, 3600 if failures > max(RECOVERY_BLOCKS) else 0)
            _update(con, recovery_failures=failures, recovery_blocked_until=t + wait if wait else 0)
            if wait:
                raise LockError(429, f"Code de secours incorrect. Réessaie dans {_duration(wait)}.", wait=wait)
            raise LockError(401, "Code de secours incorrect.")
        # le code de secours prouve l'identité : nouveau PIN obligatoire, qui viendra avec un nouveau code de secours ;
        # d'ici là il ne resservira pas (voir _recovery_in_progress)
        _update(con, recovery_failures=0, recovery_blocked_until=0, pin_failures=0, pin_blocked_until=0)
        if key is None:
            _encrypt_legacy(con, recovery=raw)
        else:
            _open_vault(con, key)
        return _opened(con, "secours_ok", "secours", must_change=True)


def change_pin(con: sqlite3.Connection, session: Session, token: str, current: str | None, new: str,
               confirmation: str) -> str | None:
    """Nouveau PIN (la clé des données est enveloppée à nouveau) ; après un code de secours, renvoie aussi le
    nouveau code de secours (l'ancien ne doit plus servir)."""
    with _attempts:
        key = coffre.key()                  # une session n'existe que coffre ouvert
        if not session.must_change:
            _check_pin(con, current or "")
        if new != confirmation:
            raise LockError(400, "Les deux nouveaux codes ne correspondent pas.")
        why = pin_problem(new)
        if why:
            raise LockError(400, why)
        row = _row(con)
        if open_slot(row["pin_slot"], new) is not None or _matches(row["pin_hash"], new):
            raise LockError(400, "Choisis un code différent de l'ancien.")
        values = {"pin_slot": make_slot(key, new), "pin_hash": None, "pin_failures": 0, "pin_blocked_until": 0}
        recovery = None
        if session.must_change:
            recovery, raw = new_recovery_code()
            values |= {"recovery_slot": make_slot(key, raw), "recovery_hash": None, "recovery_failures": 0,
                       "recovery_blocked_until": 0}
        _update(con, **values)
        session.must_change = False
        session.confirmed_until = now() + CONFIRM_TTL
        close_other_sessions(token)
        log_event(con, "pin_change")
        if recovery:
            log_event(con, "secours_nouveau")
        return recovery


def regenerate_recovery(con: sqlite3.Connection, pin: str) -> str:
    with _attempts:
        key = coffre.key()
        _check_pin(con, pin)
        shown, raw = new_recovery_code()
        _update(con, recovery_slot=make_slot(key, raw), recovery_hash=None, recovery_failures=0,
                recovery_blocked_until=0)
        log_event(con, "secours_nouveau")
        return shown


def reset(con: sqlite3.Connection) -> None:
    """Ligne de commande (« code oublié » sans code de secours) : efface PIN, secours et biométrie. La clé des
    données disparaît avec eux : le fichier chiffré, devenu illisible, est supprimé (une sauvegarde exportée se
    restaure ensuite). coffre.Occupe tant que l'application déverrouillée tourne : elle le réécrirait aussitôt."""
    with _attempts:
        row = _row(con)
        coffre.destroy()
        con.execute("DELETE FROM auth_passkeys")
        _update(con, pin_hash=None, recovery_hash=None, pin_slot=None, recovery_slot=None, pin_failures=0,
                pin_blocked_until=0, recovery_failures=0, recovery_blocked_until=0, preferred="pin",
                epoch=row["epoch"] + 1)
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


def expected_origin(port: int, scheme: str = "http") -> str:
    """Origine attendue dans la réponse du navigateur : localhost, le port où CE serveur écoute et le schéma de la
    connexion elle-même (https si elle est chiffrée, voir web/aiguillage.py). Jamais déduite de l'en-tête Host, que
    n'importe quel programme peut falsifier (une page piégée sur un autre port de localhost pourrait sinon faire
    valider sa propre réponse biométrique)."""
    return f"{'https' if scheme == 'https' else 'http'}://{RP_ID}:{int(port)}"


def check_host(host: str) -> None:
    if (host or "").split(":")[0] != RP_ID:
        raise LockError(400, f"La biométrie fonctionne seulement à l'adresse localhost (pas {host}).")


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
    if not coffre.is_open():        # la biométrie prouve l'identité mais n'ouvre pas les données chiffrées
        raise LockError(409, PIN_FIRST, pin_first=True)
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
        if not coffre.is_open():
            raise LockError(409, PIN_FIRST, pin_first=True)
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
