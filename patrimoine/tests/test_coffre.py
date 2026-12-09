"""Coffre : données chiffrées sur le disque, ouvertes par le code PIN ou le code de secours (voir coffre.py)."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import TEST_PIN, unlock
from patrimoine import coffre, db, verrou
from test_verrou import OTHER_PIN, WRONG_PIN, SoftKey, enroll, locked_out

SRC = Path(__file__).resolve().parents[1] / "src"
SECRET_LABEL = "LIBELLE-TRES-PERSONNEL-4242"


def restart() -> None:
    """Comme un redémarrage de l'application : sessions perdues, données refermées (chiffrées sur le disque)."""
    verrou.close_all_sessions()
    coffre.close()
    verrou.invalidate_policy()


def add_secret_account(client) -> int:
    r = client.post("/api/accounts", json={"name": SECRET_LABEL, "institution": "Banque", "type": "courant",
                                           "balance": 1234.56})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def decrypted(path: Path, key: bytes) -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.deserialize(coffre.unseal(key, path.read_bytes()))
    return con


def files(home: Path) -> set[str]:
    return {p.name for p in home.iterdir()}


# --------------------------------------------------------------------------- rien de lisible sur le disque
def test_nothing_readable_on_disk(client, home):
    add_secret_account(client)
    restart()
    assert "patrimoine.sqlite" not in files(home)                         # plus de base en clair
    blob = (home / "patrimoine.coffre").read_bytes()
    assert blob.startswith(coffre.MAGIC) and SECRET_LABEL.encode() not in blob and b"SQLite format" not in blob
    assert SECRET_LABEL.encode() not in (home / "verrou.sqlite").read_bytes()    # le verrou : aucune donnée
    for name in ("patrimoine.coffre", "verrou.sqlite"):
        assert stat.S_IMODE((home / name).stat().st_mode) == 0o600
    assert stat.S_IMODE(home.stat().st_mode) == 0o700


def test_each_change_is_on_disk_when_the_request_ends(client, home):
    """Pas d'attente : la réponse revient quand le fichier chiffré est déjà réécrit."""
    add_secret_account(client)
    names = [r[0] for r in decrypted(home / "patrimoine.coffre", coffre.key()).execute("SELECT name FROM accounts")]
    assert SECRET_LABEL in names


def test_data_survive_a_restart_and_reopen_with_the_pin(client):
    account = add_secret_account(client)
    restart()
    r = locked_out(client).get("/api/accounts")
    assert r.status_code == 401 and r.json()["locked"] is True
    assert client.get("/api/verrou").json()["vault_open"] is False
    unlock(client)
    assert client.get("/api/verrou").json()["vault_open"] is True
    assert SECRET_LABEL in client.get("/api/accounts").text
    con = db.connect()
    assert con.execute("SELECT name FROM accounts WHERE id = ?", (account,)).fetchone()[0] == SECRET_LABEL


# --------------------------------------------------------------------------- fichier ou enveloppe modifiés
def test_modified_file_is_detected_and_nothing_is_overwritten(client, home):
    add_secret_account(client)
    restart()
    path = home / "patrimoine.coffre"
    good = path.read_bytes()
    bad = bytearray(good)
    bad[len(bad) // 2] ^= 0x01
    path.write_bytes(bytes(bad))
    r = locked_out(client).post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 409 and r.json()["unreadable"] is True and "illisible" in r.json()["detail"]
    assert not coffre.is_open() and path.read_bytes() == bytes(bad)         # rien d'écrasé
    path.write_bytes(good)                                                    # copie intacte remise
    unlock(client)
    assert db.connect().execute("SELECT COUNT(*) FROM accounts WHERE name = ?", (SECRET_LABEL,)).fetchone()[0] == 1


def test_wrong_key_never_opens_the_file(con):
    con.close()
    with pytest.raises(coffre.Illisible):
        coffre.unseal(coffre.new_key(), coffre.path().read_bytes())
    with pytest.raises(coffre.Illisible):
        coffre.unseal(coffre.key(), b"PATRIMOINE-COFFRE-2\n" + coffre.path().read_bytes()[20:])   # autre format


def test_tampered_slot_cannot_demand_gigabytes_of_memory(anon):
    unlock(anon)
    restart()
    auth = db.connect_auth()
    slot = json.loads(auth.execute("SELECT pin_slot FROM auth_lock").fetchone()[0])
    auth.execute("UPDATE auth_lock SET pin_slot = ?", (json.dumps(slot | {"m": 64 * 1024 * 1024, "t": 10_000}),))
    auth.commit()
    r = locked_out(anon).post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 401                         # refusé tout de suite (bornes), compté comme un échec
    assert verrou.open_slot("pas du json", TEST_PIN) is None and verrou.open_slot(None, TEST_PIN) is None


def test_deleting_the_lock_does_not_hand_over_the_data(client, home):
    """Effacer les enveloppes (ou tout verrou.sqlite) ne permet ni de choisir un nouveau PIN ni d'effacer les données."""
    add_secret_account(client)
    restart()
    before = (home / "patrimoine.coffre").read_bytes()
    auth = db.connect_auth()
    auth.execute("UPDATE auth_lock SET pin_slot = NULL, recovery_slot = NULL")
    auth.commit()
    verrou.invalidate_policy()
    assert locked_out(client).get("/api/verrou").json()["configured"] is False
    r = client.post("/api/verrou/creer", json={"pin": OTHER_PIN, "confirmation": OTHER_PIN})
    assert r.status_code == 409 and "reinitialiser" in r.json()["detail"]
    assert (home / "patrimoine.coffre").read_bytes() == before and not coffre.is_open()


def test_missing_file_gives_an_empty_vault_noted_in_the_journal(client, home):
    add_secret_account(client)
    restart()
    (home / "patrimoine.coffre").unlink()
    unlock(client)
    assert db.connect().execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
    assert "coffre_recree" in [e["event"] for e in client.get("/api/verrou/journal").json()]


# --------------------------------------------------------------------------- biométrie après un redémarrage
def test_biometrics_need_the_pin_once_after_a_restart(client):
    key = SoftKey()
    enroll(client, key)
    client.put("/api/verrou/reglages", json={"preferred": "biometrie"})
    restart()
    locked_out(client)
    r = client.post("/api/verrou/biometrie/options")
    assert r.status_code == 409 and r.json()["pin_first"] is True
    assert client.post("/api/verrou/biometrie/verifier", json={"credential": {}}).json()["pin_first"] is True
    unlock(client)                                                     # le PIN ouvre les données…
    locked_out(client)
    opts = client.post("/api/verrou/biometrie/options").json()        # … ensuite la biométrie suffit
    assert client.post("/api/verrou/biometrie/verifier", json={"credential": key.sign_in(opts)}).status_code == 200


# --------------------------------------------------------------------------- code de secours
def test_recovery_code_opens_the_data_after_a_restart(anon):
    recovery = unlock(anon)["recovery_code"]
    restart()
    r = locked_out(anon).post("/api/verrou/secours", json={"code": recovery})
    assert r.status_code == 200 and r.json()["must_change"] is True and coffre.is_open()
    auth = {"Authorization": f"Bearer {r.json()['token']}"}
    fresh = anon.post("/api/verrou/changer", json={"new": OTHER_PIN, "confirmation": OTHER_PIN}, headers=auth).json()
    restart()
    assert anon.post("/api/verrou/secours", json={"code": recovery}).status_code == 401      # l'ancien : fini
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 401
    assert anon.post("/api/verrou/pin", json={"pin": OTHER_PIN}).status_code == 200
    restart()
    assert anon.post("/api/verrou/secours", json={"code": fresh["recovery_code"]}).status_code == 200


def test_unfinished_recovery_survives_a_restart(anon):
    """Code de secours tapé, puis redémarrage avant le nouveau PIN : le même code rouvre les données."""
    recovery = unlock(anon)["recovery_code"]
    restart()
    assert locked_out(anon).post("/api/verrou/secours", json={"code": recovery}).status_code == 200
    restart()
    assert anon.post("/api/verrou/secours", json={"code": recovery}).status_code == 200


# --------------------------------------------------------------------------- versions précédentes (en clair)
LEGACY_AUTH = """
CREATE TABLE auth_lock (id INTEGER PRIMARY KEY CHECK (id = 1), pin_hash TEXT, recovery_hash TEXT,
    pin_failures INTEGER NOT NULL DEFAULT 0, pin_blocked_until REAL NOT NULL DEFAULT 0,
    recovery_failures INTEGER NOT NULL DEFAULT 0, recovery_blocked_until REAL NOT NULL DEFAULT 0,
    idle_minutes INTEGER NOT NULL DEFAULT 5, background_seconds INTEGER NOT NULL DEFAULT 0,
    preferred TEXT NOT NULL DEFAULT 'pin', webauthn_user_id TEXT, epoch INTEGER NOT NULL DEFAULT 0,
    created_at TEXT, updated_at TEXT);
CREATE TABLE auth_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, event TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '');
CREATE TABLE auth_passkeys (id INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL UNIQUE,
    public_key BLOB NOT NULL, sign_count INTEGER NOT NULL DEFAULT 0, transports TEXT NOT NULL DEFAULT '[]',
    name TEXT NOT NULL, created_at TEXT NOT NULL, last_used_at TEXT);
"""
OLD_RECOVERY = "ABCD-EFGH-JKMN-PQRS"


def legacy_install(home: Path) -> str:
    """Dossier d'une version sans coffre : base en clair (données + verrou en empreintes) et clé .pem en clair."""
    home.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(home / "patrimoine.sqlite")
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(db.SCHEMA_DATA.replace("CREATE TABLE IF NOT EXISTS bank_secret", "CREATE TABLE IF NOT EXISTS ancienne_inutile")
                      + LEGACY_AUTH)
    con.execute("INSERT INTO auth_lock(id, pin_hash, recovery_hash, epoch) VALUES (1, ?, ?, 3)",
                (verrou.HASHER.hash(TEST_PIN), verrou.HASHER.hash(verrou.normalize_recovery(OLD_RECOVERY))))
    con.execute("INSERT INTO auth_events(at, event) VALUES ('2026-11-01T10:00:00', 'creation')")
    con.execute("INSERT INTO accounts(name, institution, type, balance_cents, balance_date, created_at) "
                "VALUES (?, 'Banque', 'courant', 123456, '2026-11-01', '2026-11-01')", (SECRET_LABEL,))
    con.execute("INSERT INTO settings(key, value) VALUES ('eb_app_id', ?)", (json.dumps("11111111-2222-4333-8444-555555555555"),))
    con.commit()
    con.close()
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    (home / "enablebanking.pem").write_text(pem)
    os.chmod(home / "enablebanking.pem", 0o600)
    return pem


def test_previous_version_is_encrypted_at_the_first_pin_unlock(anon, home):
    pem = legacy_install(home)
    st = anon.get("/api/verrou").json()
    assert st["configured"] is True and st["vault_open"] is False and st["has_recovery"] is True
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 200, r.text
    fresh = r.json()["recovery_code"]                     # nouveau code de secours, à montrer une fois
    anon.headers["Authorization"] = f"Bearer {r.json()['token']}"
    assert {"patrimoine.sqlite", "patrimoine.sqlite-wal", "patrimoine.sqlite-shm", "enablebanking.pem"}.isdisjoint(files(home))
    assert SECRET_LABEL.encode() not in (home / "patrimoine.coffre").read_bytes()
    con = db.connect()
    assert con.execute("SELECT name FROM accounts").fetchone()[0] == SECRET_LABEL
    assert con.execute("SELECT private_key FROM bank_secret").fetchone()[0].strip() == pem.strip()
    assert anon.get("/api/meta").json()["bank"]["configured"] is True
    events = [e["event"] for e in anon.get("/api/verrou/journal").json()]
    assert "chiffrement" in events and "creation" in events               # ancien journal repris
    auth = db.connect_auth().execute("SELECT * FROM auth_lock").fetchone()
    assert auth["pin_hash"] is None and auth["recovery_hash"] is None and auth["epoch"] == 3
    restart()
    assert anon.post("/api/verrou/secours", json={"code": OLD_RECOVERY}).status_code == 401
    assert anon.post("/api/verrou/secours", json={"code": fresh}).status_code == 200


def test_previous_version_with_a_forgotten_pin(anon, home):
    legacy_install(home)
    r = anon.post("/api/verrou/secours", json={"code": OLD_RECOVERY})
    assert r.status_code == 200 and r.json()["must_change"] is True and "patrimoine.sqlite" not in files(home)
    assert r.json()["status"]["has_recovery"] is False                  # vient de servir
    restart()                                                           # redémarrage avant le nouveau PIN
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 423 and r.json()["disabled"] is True        # l'ancien PIN n'ouvre rien
    assert anon.get("/api/verrou").json()["pin"]["disabled"] is True
    r = anon.post("/api/verrou/secours", json={"code": OLD_RECOVERY})   # l'ancien code de secours, toujours
    assert r.status_code == 200
    auth = {"Authorization": f"Bearer {r.json()['token']}"}
    fresh = anon.post("/api/verrou/changer", json={"new": OTHER_PIN, "confirmation": OTHER_PIN}, headers=auth).json()
    assert fresh["recovery_code"] and fresh["status"]["pin"]["disabled"] is False
    restart()
    assert anon.post("/api/verrou/secours", json={"code": OLD_RECOVERY}).status_code == 401
    assert anon.post("/api/verrou/pin", json={"pin": OTHER_PIN}).status_code == 200
    assert db.connect().execute("SELECT name FROM accounts").fetchone()[0] == SECRET_LABEL


def test_interrupted_conversion_is_finished_at_the_next_unlock(anon, home):
    """Coupure entre l'écriture des enveloppes et celle du fichier chiffré : la base en clair est encore là."""
    legacy_install(home)
    key = coffre.new_key()
    auth = db.connect_auth()
    auth.execute("UPDATE auth_lock SET pin_slot = ?, recovery_slot = ?, pin_hash = NULL, recovery_hash = NULL",
                 (verrou.make_slot(key, TEST_PIN), verrou.make_slot(key, "ABCDEFGHJKMNPQRS")))
    auth.commit()
    unlock(anon)
    assert "patrimoine.sqlite" not in files(home) and coffre.same_key(key)
    assert db.connect().execute("SELECT name FROM accounts").fetchone()[0] == SECRET_LABEL
    assert "coffre_recree" not in [e["event"] for e in anon.get("/api/verrou/journal").json()]


def test_plaintext_left_by_a_conversion_is_erased_at_the_next_unlock(anon, home, monkeypatch):
    """Coupure (ou erreur) entre l'écriture du fichier chiffré et la suppression de la base en clair : celle-ci ne
    doit pas rester sur le disque pour toujours."""
    legacy_install(home)

    def cut(*_):
        raise OSError("coupure de courant simulée")

    with monkeypatch.context() as m:                                  # (ne défait que ce remplacement)
        m.setattr(coffre, "remove_legacy", cut)
        unlock(anon)                                                   # conversion faite, suppression ratée
    assert {"patrimoine.coffre", "patrimoine.sqlite", ".ancienne-base-a-effacer"} <= files(home)
    restart()
    unlock(anon)
    assert {"patrimoine.sqlite", "patrimoine.sqlite-wal", ".ancienne-base-a-effacer"}.isdisjoint(files(home))
    assert db.connect().execute("SELECT name FROM accounts").fetchone()[0] == SECRET_LABEL


def test_plaintext_found_next_to_the_vault_is_neither_read_nor_erased(client, home):
    """Base en clair apparue à côté du coffre sans conversion en cours (retour à une ancienne version, fichier
    déposé par un autre programme) : jamais adoptée, et pas effacée (elle peut contenir des saisies à garder)."""
    add_secret_account(client)
    restart()
    other = sqlite3.connect(home / "patrimoine.sqlite")
    other.executescript(db.SCHEMA_DATA)
    other.execute("INSERT INTO accounts(name, institution, type, balance_cents, balance_date, created_at) "
                  "VALUES ('COMPTE DEPOSE', 'x', 'courant', 1, '2026-11-01', '2026-11-01')")
    other.commit()
    other.close()
    unlock(client)
    names = [a["name"] for a in client.get("/api/meta").json()["accounts"]]
    assert names == [SECRET_LABEL] and "patrimoine.sqlite" in files(home)


def test_first_pin_on_a_previous_version_without_lock_imports_its_data(anon, home):
    legacy_install(home)
    con = sqlite3.connect(home / "patrimoine.sqlite")
    con.execute("DELETE FROM auth_lock")
    con.commit()
    con.close()
    created = unlock(anon)                                             # premier code PIN : données reprises
    assert created["recovery_code"] and "patrimoine.sqlite" not in files(home)
    assert db.connect().execute("SELECT name FROM accounts").fetchone()[0] == SECRET_LABEL


# --------------------------------------------------------------------------- ligne de commande
def run_cli(home: Path, *args: str, pin: str | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "PATRIMOINE_HOME": str(home), "PYTHONPATH": str(SRC)}
    return subprocess.run([sys.executable, "-m", "patrimoine.cli", *args], env=env, capture_output=True, text=True,
                          input=(pin + "\n") if pin else "", timeout=60)


def test_cli_waits_while_the_app_holds_the_data(client, home):
    """L'application déverrouillée tient les données : la ligne de commande n'écrit pas par-dessus."""
    add_secret_account(client)
    for args in (("info",), ("export", str(home / "s.json")), ("verrou", "reinitialiser", "--oui")):
        out = run_cli(home, *args)
        assert out.returncode != 0 and "ouvert et déverrouillé" in (out.stderr + out.stdout), out
    assert (home / "patrimoine.coffre").exists() and not (home / "s.json").exists()
    assert client.get("/api/verrou").json()["configured"] is True


def test_cli_data_commands_ask_for_the_pin(con, home, monkeypatch, capsys):
    from patrimoine import cli
    con.execute("INSERT INTO accounts(name, institution, type, balance_cents, balance_date, created_at) "
                "VALUES (?, 'Banque', 'courant', 100, '2026-11-01', '2026-11-01')", (SECRET_LABEL,))
    con.commit()
    con.close()
    restart()
    monkeypatch.setattr("getpass.getpass", lambda prompt="": WRONG_PIN)
    with pytest.raises(SystemExit, match="Code incorrect"):
        cli.main(["info"])
    assert not coffre.is_open()
    monkeypatch.setattr("getpass.getpass", lambda prompt="": TEST_PIN)
    cli.main(["info"])
    assert "Comptes : 1" in capsys.readouterr().out and not coffre.is_open()     # refermé après la commande
    auth = db.connect_auth()
    assert verrou.status(auth)["pin"]["failures"] == 0
    assert [r[0] for r in auth.execute("SELECT detail FROM auth_events WHERE event = 'pin_ok'")][-1] == "ligne de commande"


def test_cli_reset_erases_the_unreadable_data(con, home):
    con.close()
    restart()
    out = run_cli(home, "verrou", "reinitialiser", "--oui")
    assert out.returncode == 0, out.stderr
    assert "patrimoine.coffre" not in files(home)
    auth = db.connect_auth()
    assert verrou.status(auth)["configured"] is False
    verrou.setup(auth, OTHER_PIN, OTHER_PIN)                              # nouveau départ, coffre vide
    assert db.connect().execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0


def test_guesses_from_parallel_programs_are_counted_one_by_one(home):
    """Plusieurs programmes qui essaient des codes en même temps : chaque essai compte (verrou entre processus)."""
    auth = db.connect_auth()
    verrou.KDF.update({"t": 2, "m": 32 * 1024, "p": 1})                  # dérivation assez longue pour se chevaucher
    verrou.setup(auth, TEST_PIN, TEST_PIN)
    restart()
    script = ("import sys; from patrimoine import db, verrou\n"
              "try:\n    verrou.open_vault_with_pin(db.connect_auth(), sys.argv[1]); print(200)\n"
              "except verrou.LockError as e:\n    print(e.status)\n")
    env = {**os.environ, "PATRIMOINE_HOME": str(home), "PYTHONPATH": str(SRC)}
    procs = [subprocess.Popen([sys.executable, "-c", script, WRONG_PIN], env=env, stdout=subprocess.PIPE, text=True)
             for _ in range(7)]
    codes = sorted(int(p.communicate(timeout=120)[0].strip()) for p in procs)
    assert codes == [401, 401, 401, 401, 429, 429, 429]
    assert verrou.status(auth)["pin"]["failures"] == 5
