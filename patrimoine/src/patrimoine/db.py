"""Bases SQLite, dans le dossier de données de l'utilisateur.

- Données financières : chiffrées sur le disque (coffre.py), ouvertes en mémoire après le déverrouillage.
- Verrou (verrou.sqlite, en clair) : ce qu'il faut lire AVANT de déverrouiller (empreintes, clés de données
  enveloppées par le PIN et le code de secours, clés publiques biométriques, journal de sécurité). Aucune donnée
  financière n'y figure.

Les montants sont stockés en centimes (entiers) : pas d'erreurs d'arrondi en additionnant
des milliers d'opérations.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path

from patrimoine import coffre, config

SCHEMA_DATA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                       -- JSON
);
CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    institution   TEXT NOT NULL DEFAULT '',
    type          TEXT NOT NULL DEFAULT 'courant',
    balance_cents INTEGER NOT NULL DEFAULT 0, -- solde connu à balance_date (ancre)
    balance_date  TEXT NOT NULL,
    balance_known INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    filename   TEXT NOT NULL DEFAULT '',
    format     TEXT NOT NULL DEFAULT '',
    rows       INTEGER NOT NULL,
    added      INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    date_min   TEXT,
    date_max   TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date            TEXT NOT NULL,
    label           TEXT NOT NULL,
    extra           TEXT NOT NULL DEFAULT '',
    amount_cents    INTEGER NOT NULL,
    category        TEXT NOT NULL,
    category_source TEXT NOT NULL DEFAULT 'auto',   -- auto | regle | manuel
    bank_category   TEXT NOT NULL DEFAULT '',
    note            TEXT NOT NULL DEFAULT '',
    dedupe_key      TEXT NOT NULL,
    import_id       INTEGER REFERENCES imports(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tx_account_date ON transactions(account_id, date);
CREATE INDEX IF NOT EXISTS tx_date ON transactions(date);
CREATE INDEX IF NOT EXISTS tx_dedupe ON transactions(account_id, dedupe_key);
CREATE TABLE IF NOT EXISTS holdings (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id     INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    code           TEXT NOT NULL DEFAULT '',
    asset_class    TEXT NOT NULL DEFAULT 'actions',
    quantity       REAL,
    unit_price     REAL,
    pru            REAL,
    value_cents    INTEGER NOT NULL DEFAULT 0,
    invested_cents INTEGER,
    fees_pct       REAL NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS valuations (
    account_id  INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    date        TEXT NOT NULL,
    value_cents INTEGER NOT NULL,
    PRIMARY KEY (account_id, date)
);
CREATE TABLE IF NOT EXISTS rules (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern    TEXT NOT NULL,
    category   TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS budgets (
    category     TEXT PRIMARY KEY,
    amount_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_links (          -- connexions automatiques (Enable Banking)
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    provider      TEXT NOT NULL DEFAULT 'enablebanking',
    aspsp_name    TEXT NOT NULL,
    aspsp_country TEXT NOT NULL,
    session_id    TEXT,
    valid_until   TEXT,
    state         TEXT,                              -- jeton anti-falsification pendant l'autorisation
    status        TEXT NOT NULL DEFAULT 'en_attente', -- en_attente | actif | reconnexion | erreur | expire
    last_sync     TEXT,
    last_error    TEXT,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_accounts (
    uid        TEXT PRIMARY KEY,                     -- identifiant du compte dans la session
    link_id    INTEGER NOT NULL REFERENCES bank_links(id) ON DELETE CASCADE,
    account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    name       TEXT NOT NULL DEFAULT '',
    iban       TEXT NOT NULL DEFAULT '',
    currency   TEXT NOT NULL DEFAULT 'EUR',
    kind       TEXT NOT NULL DEFAULT 'courant',
    last_sync  TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    target_cents  INTEGER NOT NULL,
    saved_cents   INTEGER NOT NULL DEFAULT 0,
    account_id    INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    deadline      TEXT,
    monthly_cents INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_secret (          -- clé privée Enable Banking : dans le coffre, jamais exportée
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    private_key TEXT NOT NULL
);
"""

# verrouillage de l'interface (voir verrou.py) : jamais sauvegardé, restauré ni effacé avec les données
SCHEMA_AUTH = """
CREATE TABLE IF NOT EXISTS auth_lock (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    pin_hash               TEXT,                     -- (versions précédentes) empreinte argon2id du PIN
    recovery_hash          TEXT,                     -- (versions précédentes) empreinte du code de secours
    pin_slot               TEXT,                     -- clé des données enveloppée par une clé tirée du PIN
    recovery_slot          TEXT,                     -- la même, enveloppée par une clé tirée du code de secours
    pin_failures           INTEGER NOT NULL DEFAULT 0,
    pin_blocked_until      REAL NOT NULL DEFAULT 0,  -- horodatage (secondes)
    recovery_failures      INTEGER NOT NULL DEFAULT 0,
    recovery_blocked_until REAL NOT NULL DEFAULT 0,
    idle_minutes           INTEGER NOT NULL DEFAULT 5,
    background_seconds     INTEGER NOT NULL DEFAULT 0,
    preferred              TEXT NOT NULL DEFAULT 'pin',   -- pin | biometrie
    webauthn_user_id       TEXT,
    epoch                  INTEGER NOT NULL DEFAULT 0,    -- change à chaque réinitialisation : sessions invalidées
    created_at             TEXT,
    updated_at             TEXT
);
CREATE TABLE IF NOT EXISTS auth_events (         -- journal de sécurité (déverrouillages, échecs, actions sensibles)
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     TEXT NOT NULL,
    event  TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS auth_events_par_type ON auth_events(event, id);
CREATE TABLE IF NOT EXISTS auth_passkeys (       -- biométrie : clé publique seulement, rien de biométrique
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    credential_id TEXT NOT NULL UNIQUE,              -- base64url
    public_key    BLOB NOT NULL,                     -- clé publique COSE
    sign_count    INTEGER NOT NULL DEFAULT 0,
    transports    TEXT NOT NULL DEFAULT '[]',
    name          TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    last_used_at  TEXT,
    prf_salt      TEXT,                              -- « sel » PRF demandé à l'appareil (non secret)
    prf_slot      TEXT,                              -- clé des données enveloppée grâce au secret PRF de l'appareil
    tag           TEXT                               -- étiquette calculée avec la clé des données (inscrit par Patrimoine)
);
"""
# colonnes ajoutées depuis la création de verrou.sqlite (ALTER TABLE au premier accès d'une base plus ancienne)
AUTH_ADDED = {"auth_passkeys": {"prf_salt": "TEXT", "prf_slot": "TEXT", "tag": "TEXT"}}

TABLES = ["settings", "accounts", "imports", "transactions", "holdings", "valuations", "rules", "budgets", "goals",
          "bank_links", "bank_accounts"]
# les sauvegardes n'emportent pas les sessions bancaires : on reconnecte la banque après une restauration
BACKUP_TABLES = [t for t in TABLES if not t.startswith("bank_")]
# les tables auth_* (verrou) ne figurent dans aucune de ces listes : ni exportées, ni restaurées, ni effacées


def auth_path() -> Path:
    return config.data_dir() / "verrou.sqlite"


_auth_init = threading.Lock()


def _init_auth() -> None:
    """Crée verrou.sqlite ; reprend le verrou d'une version précédente (tables auth_* de l'ancienne base)."""
    target = auth_path()
    tmp = target.with_name(target.name + ".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA_AUTH)
        old = coffre.legacy_path()
        if old.exists():
            con.execute("ATTACH DATABASE ? AS ancienne", (str(old),))
            for table in ("auth_lock", "auth_events", "auth_passkeys"):
                if not con.execute("SELECT 1 FROM ancienne.sqlite_master WHERE type = 'table' AND name = ?",
                                   (table,)).fetchone():
                    continue
                cols = [r[1] for r in con.execute(f"PRAGMA ancienne.table_info({table})")]
                keep = [c for c in cols if c in {r[1] for r in con.execute(f"PRAGMA main.table_info({table})")}]
                names = ", ".join(keep)                      # noms lus dans les deux schémas, jamais saisis
                con.execute(f"INSERT INTO main.{table}({names}) SELECT {names} FROM ancienne.{table}")  # nosec B608
            con.commit()
            con.execute("DETACH DATABASE ancienne")
        con.commit()
    finally:
        con.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def connect_auth() -> sqlite3.Connection:
    """Base du verrou (en clair, lisible par soi seul) : lue avant le déverrouillage."""
    path = auth_path()
    if not path.exists():
        coffre._prepare_dir()
        with _auth_init:
            if not path.exists():
                _init_auth()
    con = sqlite3.connect(path, check_same_thread=False, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA_AUTH)
    _upgrade_auth(con)
    return con


def _upgrade_auth(con: sqlite3.Connection) -> None:
    for table, columns in AUTH_ADDED.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}   # noms fixes, jamais saisis
        for name, kind in columns.items():
            if name in have:
                continue
            try:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError as exc:      # ajoutée entre-temps par une autre connexion
                if "duplicate column" not in str(exc):
                    raise
    con.commit()


def _attach_auth(con: sqlite3.Connection, readonly: bool) -> None:
    """Le journal de sécurité reste joignable depuis une connexion aux données (verrou.log_event) : les tables
    auth_* n'existent pas dans le coffre, leurs noms désignent donc celles de verrou.sqlite."""
    if not auth_path().exists():
        connect_auth().close()                               # crée verrou.sqlite au besoin
    # vfs=unix : sans lui, la base jointe hériterait du stockage en mémoire du coffre (une base vide)
    uri = auth_path().as_uri() + "?vfs=unix" + ("&mode=ro" if readonly else "")
    con.execute("ATTACH DATABASE ? AS verrou", (uri,))
    if not con.execute("SELECT 1 FROM verrou.sqlite_master WHERE name = 'auth_lock'").fetchone():
        con.close()
        raise RuntimeError("verrou.sqlite n'a pas pu être joint à la connexion aux données.")


def connect_readonly() -> sqlite3.Connection:
    """Connexion en lecture seule pour les pages qui ne font que lire (moindre privilège : une éventuelle
    injection n'y pourrait rien écrire)."""
    con = coffre.connect(readonly=True)
    con.row_factory = sqlite3.Row
    _attach_auth(con, readonly=True)
    con.execute("PRAGMA query_only = ON")
    return con


def connect() -> sqlite3.Connection:
    """Connexion aux données financières (coffre ouvert : sinon coffre.Ferme)."""
    con = coffre.connect()
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    _attach_auth(con, readonly=False)
    return con
