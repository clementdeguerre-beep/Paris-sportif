"""Base SQLite (un seul fichier, dans le dossier de données de l'utilisateur).

Les montants sont stockés en centimes (entiers) : pas d'erreurs d'arrondi en additionnant
des milliers d'opérations.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from patrimoine import config

SCHEMA = """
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
-- verrouillage de l'interface (voir verrou.py) : jamais sauvegardé, restauré ni effacé avec les données
CREATE TABLE IF NOT EXISTS auth_lock (
    id                     INTEGER PRIMARY KEY CHECK (id = 1),
    pin_hash               TEXT,                     -- empreinte argon2id, jamais le code
    recovery_hash          TEXT,                     -- empreinte argon2id du code de secours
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
    last_used_at  TEXT
);
"""

TABLES = ["settings", "accounts", "imports", "transactions", "holdings", "valuations", "rules", "budgets", "goals",
          "bank_links", "bank_accounts"]
# les sauvegardes n'emportent pas les sessions bancaires : on reconnecte la banque après une restauration
BACKUP_TABLES = [t for t in TABLES if not t.startswith("bank_")]
# les tables auth_* (verrou) ne figurent dans aucune de ces listes : ni exportées, ni restaurées, ni effacées


def connect_readonly(path: Path | str | None = None) -> sqlite3.Connection:
    """Connexion en lecture seule pour les pages qui ne font que lire (moindre privilège : une éventuelle
    injection n'y pourrait rien écrire). La base est créée au besoin par une connexion normale."""
    path = Path(path) if path else config.db_path()
    if not path.exists():
        connect(path).close()
    con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, check_same_thread=False, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only = ON")
    return con


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(path) if path else config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)       # données financières : lisibles par soi seul
    except OSError:
        pass
    new = not path.exists()
    con = sqlite3.connect(path, check_same_thread=False, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA)
    if new:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return con
