"""Coffre : la base financière chiffrée sur le disque, déchiffrée en mémoire après le déverrouillage.

Sur le disque, un seul fichier, patrimoine.coffre : la base SQLite entière, chiffrée en AES-256-GCM avec une
clé de données tirée au hasard. Cette clé n'est jamais écrite telle quelle : verrou.py la garde enveloppée deux
fois, par une clé dérivée du code PIN et par une clé dérivée du code de secours (argon2id). Sans l'un des deux,
un programme qui lit le disque, un terminal ou une sauvegarde du conteneur Linux ne voient que des octets
chiffrés ; une modification du fichier est détectée (GCM) au lieu de passer inaperçue.

Après le premier déverrouillage, la base vit dans la mémoire du serveur (SQLite « memdb », partagée par les
connexions de ce processus seulement) et chaque modification est réécrite chiffrée sur le disque (fichier
temporaire puis remplacement atomique) : à la fin de chaque requête, et au plus tard deux secondes après pour ce
qui se passe en arrière-plan (synchronisation bancaire).

Un seul programme à la fois tient le coffre ouvert (verrou de fichier) : la ligne de commande refuse d'écrire
pendant que l'application déverrouillée tourne, sinon l'un écraserait le travail de l'autre.
"""
from __future__ import annotations

import fcntl
import hmac
import logging
import os
import secrets
import sqlite3
import threading
from pathlib import Path
from typing import Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from patrimoine import config

log = logging.getLogger("patrimoine.coffre")

MIN_SQLITE = (3, 36, 0)                # base en mémoire partagée entre connexions (« memdb »)
MAGIC = b"PATRIMOINE-COFFRE-1\n"      # en-tête (et données associées du chiffrement : un autre format est refusé)
NONCE_LEN = 12
KEY_LEN = 32
WATCH_EVERY = 2.0                      # secondes entre deux vérifications en arrière-plan
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)  # jamais d'écriture à travers un lien symbolique


class Ferme(Exception):
    """Le coffre n'est pas ouvert : Patrimoine n'a pas encore été déverrouillé depuis son lancement."""

    def __init__(self, message: str = "Patrimoine est verrouillé : déverrouille-le d'abord avec ton code PIN."):
        super().__init__(message)


class Occupe(Exception):
    """Un autre programme (l'application ou la ligne de commande) tient déjà le coffre ouvert."""

    def __init__(self, message: str = "Patrimoine est déjà ouvert et déverrouillé dans un autre programme : "
                                      "ferme-le d'abord (ou fais-le depuis l'interface)."):
        super().__init__(message)


class Existe(Exception):
    """Un fichier de données chiffrées existe déjà : des données neuves ne le remplacent jamais."""

    def __init__(self, message: str = "Des données chiffrées existent déjà : elles ne sont jamais remplacées par des "
                                      "données neuves. Déverrouille avec ton code PIN ou ton code de secours."):
        super().__init__(message)


class Illisible(Exception):
    """Fichier chiffré illisible : clé fausse, fichier abîmé ou modifié."""

    def __init__(self, message: str = "Le fichier chiffré des données est illisible (abîmé ou modifié). Restaure "
                                      "une sauvegarde exportée si tu en as une."):
        super().__init__(message)


def path() -> Path:
    return config.data_dir() / "patrimoine.coffre"


def legacy_path() -> Path:
    """Base des versions précédentes, en clair : chiffrée puis supprimée au premier déverrouillage."""
    return config.data_dir() / "patrimoine.sqlite"


def _legacy_pending_path() -> Path:
    """Repère posé juste avant de chiffrer la base en clair, retiré avec elle : s'il reste, cette base est déjà dans
    le coffre mais n'a pas pu être supprimée (arrêt brutal, erreur), et le sera au prochain déverrouillage."""
    return config.data_dir() / ".ancienne-base-a-effacer"


def legacy_left_behind() -> bool:
    return _legacy_pending_path().exists()


def _lock_path() -> Path:
    return config.data_dir() / ".coffre.verrou"


# --------------------------------------------------------------------------- état (un coffre par processus)
_state = threading.RLock()            # ouverture et fermeture
_persist_lock = threading.Lock()      # une écriture du fichier à la fois
_key: bytearray | None = None
_name: str | None = None              # nom de la base memdb partagée (tiré au hasard à chaque ouverture)
_anchor: sqlite3.Connection | None = None   # garde la base en mémoire tant que le coffre est ouvert
_persisted: int | None = None         # PRAGMA data_version au dernier enregistrement
_lock_file = None
_file: Path | None = None             # fichier ouvert (fixé à l'ouverture : un changement de dossier n'y change rien)
_stop: threading.Event | None = None
_hooks: list[Callable[[sqlite3.Connection], None]] = []


def on_open(hook: Callable[[sqlite3.Connection], None]) -> None:
    """Action à faire à chaque ouverture (rangement des anciennes données, virements internes…)."""
    if hook not in _hooks:
        _hooks.append(hook)


def is_open() -> bool:
    return _name is not None


def exists() -> bool:
    return path().exists()


def key() -> bytes:
    """Clé de données (pour l'envelopper à nouveau quand le PIN ou le code de secours changent)."""
    k = _key
    if k is None:
        raise Ferme()
    return bytes(k)


def same_key(k: bytes) -> bool:
    current = _key
    return current is not None and hmac.compare_digest(bytes(current), bytes(k))


def _prepare_dir() -> Path:
    d = config.data_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)            # données financières : lisibles par soi seul
    except OSError:
        pass
    return d


def _acquire_file_lock():
    _prepare_dir()
    fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT | NOFOLLOW, 0o600)
    f = os.fdopen(fd, "r+b")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        f.close()
        raise Occupe() from exc
    return f


def held_elsewhere() -> bool:
    """Un autre programme tient-il le coffre ouvert ? (pour la ligne de commande)"""
    if is_open():
        return False
    try:
        f = _acquire_file_lock()
    except Occupe:
        return True
    f.close()
    return False


# --------------------------------------------------------------------------- chiffrement
def new_key() -> bytes:
    return secrets.token_bytes(KEY_LEN)


def seal(k: bytes, data: bytes) -> bytes:
    nonce = secrets.token_bytes(NONCE_LEN)
    return MAGIC + nonce + AESGCM(bytes(k)).encrypt(nonce, data, MAGIC)


def unseal(k: bytes, blob: bytes) -> bytes:
    if not blob.startswith(MAGIC) or len(blob) < len(MAGIC) + NONCE_LEN + 16:
        raise Illisible()
    nonce, sealed = blob[len(MAGIC):len(MAGIC) + NONCE_LEN], blob[len(MAGIC) + NONCE_LEN:]
    try:
        return AESGCM(bytes(k)).decrypt(nonce, sealed, MAGIC)
    except InvalidTag as exc:
        raise Illisible() from exc


def _write(blob: bytes, target: Path) -> None:
    """Écriture atomique : fichier temporaire neuf (lisible par soi seul), synchronisé, puis remplacement.
    Le temporaire est toujours créé de zéro (O_EXCL, O_NOFOLLOW) : un lien symbolique posé à sa place ne ferait
    pas écrire le coffre ailleurs, ni tronquer le fichier qu'il désigne."""
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.unlink()                    # reste d'une écriture interrompue (ou lien posé là)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    try:
        dfd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


# --------------------------------------------------------------------------- ouverture et fermeture
def _load(anchor: sqlite3.Connection, data: bytes) -> None:
    """Copie une base sérialisée dans la base en mémoire. Une base venue du disque peut être en mode WAL (octets 18
    et 19 de l'en-tête à 2) : la mémoire ne le gère pas, on la marque en journal classique (1), sans rien perdre :
    la sérialisation contient déjà les pages du journal WAL."""
    data = bytearray(data)
    if len(data) >= 100 and data[18] == 2 and data[19] == 2:
        data[18] = data[19] = 1
    tmp = sqlite3.connect(":memory:")
    try:
        tmp.deserialize(bytes(data))
        tmp.backup(anchor)
    finally:
        tmp.close()


def _memdb() -> str:
    return f"file:/patrimoine-{secrets.token_hex(12)}?vfs=memdb"


def _install(k: bytes, fill: Callable[[sqlite3.Connection], None]) -> None:
    """Base en mémoire remplie par `fill`, schéma à jour, puis coffre déclaré ouvert et enregistré."""
    global _key, _name, _anchor, _persisted, _lock_file, _stop, _file
    from patrimoine import db
    if sqlite3.sqlite_version_info < MIN_SQLITE:
        raise RuntimeError(f"Patrimoine a besoin de SQLite {'.'.join(map(str, MIN_SQLITE))} ou plus récent "
                           f"(installé : {sqlite3.sqlite_version}) : mets à jour le système (sudo apt upgrade).")
    lock_file = _acquire_file_lock()
    name = _memdb()
    anchor = None
    try:
        anchor = sqlite3.connect(name, uri=True, check_same_thread=False, timeout=10)
        fill(anchor)
        for table in ("auth_lock", "auth_events", "auth_passkeys"):     # verrou : ailleurs (verrou.sqlite)
            anchor.execute(f"DROP TABLE IF EXISTS {table}")
        if anchor.execute("SELECT 1 FROM sqlite_master WHERE name = 'sqlite_sequence'").fetchone():
            anchor.execute("DELETE FROM sqlite_sequence WHERE name LIKE 'auth_%'")
        anchor.executescript(db.SCHEMA_DATA)
        anchor.commit()
    except BaseException:
        if anchor is not None:
            anchor.close()
        lock_file.close()
        raise
    _key, _name, _anchor, _lock_file, _persisted, _file = bytearray(k), name, anchor, lock_file, None, path()
    try:
        persist(force=True)
    except BaseException:
        close()
        raise
    _stop = threading.Event()
    threading.Thread(target=_watch, args=(_stop,), daemon=True, name="coffre").start()
    for hook in list(_hooks):
        try:
            con = db.connect()
            try:
                hook(con)
            finally:
                con.close()
        except Exception:                 # une action d'ouverture ratée ne doit pas bloquer l'accès aux données
            log.exception("action à l'ouverture du coffre")
    persist()


def create(k: bytes, plain: Path | None = None) -> None:
    """Nouveau coffre (création du PIN) : vide, ou rempli avec la base en clair d'une version précédente. Jamais à la
    place d'un fichier chiffré existant (Existe) : seule la clé de ce fichier l'ouvre et le réécrit (A2-58)."""
    with _state:
        if is_open() or exists():
            raise Existe()
        close()
        if plain is not None and plain.exists():
            _prepare_dir()
            _write(b"", _legacy_pending_path())   # avant le fichier chiffré : la suppression sera refaite au besoin
        else:
            _legacy_pending_path().unlink(missing_ok=True)

        def fill(anchor: sqlite3.Connection) -> None:
            if plain is not None and plain.exists():
                src = sqlite3.connect(str(plain), timeout=10)
                try:
                    data = src.serialize()            # pages à jour, journal WAL compris
                finally:
                    src.close()
                _load(anchor, data)

        _install(k, fill)


def open(k: bytes) -> None:   # noqa: A001 - « ouvrir le coffre »
    """Déchiffre le fichier du disque en mémoire. Illisible si la clé est fausse ou le fichier modifié."""
    with _state:
        if is_open():
            if same_key(k):
                return
            close()
        data = unseal(k, path().read_bytes())

        def fill(anchor: sqlite3.Connection) -> None:
            _load(anchor, data)

        _install(k, fill)


def close() -> None:
    """Enregistre une dernière fois, puis oublie la clé et la base en mémoire."""
    global _key, _name, _anchor, _persisted, _lock_file, _stop, _file
    with _state:
        if _name is None:
            return
        if _stop is not None:
            _stop.set()
        try:
            persist()
        except Exception:
            log.exception("dernier enregistrement du coffre")
        with _persist_lock:
            if _anchor is not None:
                _anchor.close()
            if _key is not None:
                _key[:] = bytes(len(_key))        # effacement de la clé en mémoire (au mieux)
            _key, _name, _anchor, _persisted, _stop, _file = None, None, None, None, None, None
            if _lock_file is not None:
                _lock_file.close()
                _lock_file = None


def destroy() -> None:
    """Réinitialisation sans PIN ni code de secours : le coffre devient inutilisable, on le supprime.
    Occupe si un autre programme le tient ouvert (il le réécrirait aussitôt)."""
    with _state:
        close()
        lock_file = _acquire_file_lock()
        try:
            for p in (path(), path().with_name(path().name + ".tmp"), _legacy_pending_path()):
                p.unlink(missing_ok=True)
        finally:
            lock_file.close()


def remove_legacy() -> None:
    """Supprime l'ancienne base en clair (et ses fichiers -wal / -shm) une fois ses données dans le coffre, puis le
    repère posé avant sa conversion."""
    base = legacy_path()
    for p in (base, base.with_name(base.name + "-wal"), base.with_name(base.name + "-shm"),
              base.with_name(base.name + "-journal"), _legacy_pending_path()):   # le repère en dernier
        p.unlink(missing_ok=True)


# --------------------------------------------------------------------------- connexions et enregistrement
_readonly_ok = True                    # « mode=ro » sur la base en mémoire (selon la version de SQLite)


def connect(readonly: bool = False) -> sqlite3.Connection:
    """Connexion à la base en mémoire. En lecture seule : mode=ro si SQLite le permet ici ; dans tous les cas
    db.connect_readonly ajoute PRAGMA query_only."""
    global _readonly_ok
    name = _name
    if name is None:
        raise Ferme()
    con = None
    if readonly and _readonly_ok:
        try:
            con = sqlite3.connect(name + "&mode=ro", uri=True, check_same_thread=False, timeout=10)
            con.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        except sqlite3.Error:
            if con is not None:
                con.close()
            con, _readonly_ok = None, False
            log.warning("SQLite %s : lecture seule par query_only uniquement", sqlite3.sqlite_version)
    if con is None:
        con = sqlite3.connect(name, uri=True, check_same_thread=False, timeout=10)
    if _name != name:                      # fermé entre-temps : surtout ne pas créer une base vide
        con.close()
        raise Ferme()
    return con


def persist(force: bool = False) -> bool:
    """Réécrit le fichier chiffré si la base a changé depuis le dernier enregistrement."""
    global _persisted
    with _persist_lock:
        anchor, k, target = _anchor, _key, _file
        if anchor is None or k is None or target is None:
            return False
        version = anchor.execute("PRAGMA data_version").fetchone()[0]
        if not force and version == _persisted:
            return False
        snap = sqlite3.connect(":memory:")
        try:
            anchor.backup(snap)               # copie cohérente (attend la fin d'une écriture en cours)
            data = snap.serialize()
        finally:
            snap.close()
        _write(seal(bytes(k), data), target)
        _persisted = version
        return True


def _watch(stop: threading.Event) -> None:
    while not stop.wait(WATCH_EVERY):
        try:
            persist()
        except Exception:
            log.exception("enregistrement du coffre")
