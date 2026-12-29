"""Appareils biométriques (clés d'accès WebAuthn) posés par un autre programme du même compte.

Ce qui est attaqué ici : un programme qui écrit dans verrou.sqlite ajoute SA clé d'accès (clé publique qu'il
contrôle), ou remplace la clé publique d'un appareil inscrit. Seul un appareil inscrit par Patrimoine, données
ouvertes, est reconnu : son étiquette est calculée avec la clé des données, que ce programme n'a pas.
"""
import os
import sqlite3

import pytest

from conftest import TEST_PIN, unlock
from patrimoine import coffre, db, verrou
from test_audit4 import PrfKey
from test_coffre import restart
from test_verrou import SoftKey, b64u, enroll, locked_out


def plant(key: SoftKey, **extra) -> None:
    """Ligne ajoutée directement dans verrou.sqlite, sans passer par Patrimoine."""
    cols = {"credential_id": b64u(key.cred_id), "public_key": key.cose(), "sign_count": 0,
            "transports": '["internal"]', "name": "Cet appareil · ajoutée le 01/01/2026",
            "created_at": "2026-01-01T00:00:00"} | extra
    con = sqlite3.connect(db.auth_path())
    try:
        con.execute(f"INSERT INTO auth_passkeys({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    list(cols.values()))
        con.commit()
    finally:
        con.close()


def sign_in(client, key: SoftKey) -> dict:
    return key.sign_in(client.post("/api/verrou/biometrie/options").json())


def challenge_then_plant(client, *, locked: bool = False) -> tuple[SoftKey, dict]:
    """L'attaquant demande d'abord un défi (un appareil est inscrit, données ouvertes), puis pose SA clé d'accès
    et signe ce défi avec elle."""
    enroll(client, SoftKey())
    if locked:
        locked_out(client)
    opts = client.post("/api/verrou/biometrie/options").json()
    intruder = SoftKey()
    plant(intruder)
    return intruder, intruder.sign_in(opts)


def events() -> list[str]:
    return [e["event"] for e in verrou.journal(db.connect_auth())]


def test_a_planted_device_opens_no_session(client):
    """A2-38. Avant : une clé d'accès ajoutée dans verrou.sqlite ouvrait une session dès que les données étaient
    ouvertes (dans un autre onglet, par exemple), sans PIN."""
    session_token = client.headers["Authorization"]
    intruder, answer = challenge_then_plant(client, locked=True)
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": answer})
    assert r.status_code == 401 and "token" not in r.json(), r.text
    client.headers["Authorization"] = session_token
    assert len(client.get("/api/verrou/biometrie").json()) == 1         # retirée (l'appareil inscrit reste)
    assert "bio_echec" in events() and "bio_retrait" in events()


def test_a_planted_device_confirms_nothing(client):
    """A2-38, reconfirmation (I9) : export, effacement ou ajout d'un appareil restent derrière le vrai PIN."""
    session = verrou.session_for(client.headers["Authorization"].split()[1], touch=False)
    intruder, answer = challenge_then_plant(client)
    session.confirmed_until = 0
    r = client.post("/api/verrou/confirmer", json={"credential": answer})
    assert r.status_code == 401, r.text
    with pytest.raises(verrou.LockError):
        verrou.require_confirmed(session)
    assert client.post("/api/verrou/biometrie/inscription/options").status_code == 403


def test_a_device_whose_public_key_was_swapped_is_refused(client):
    """L'identifiant d'un appareil inscrit est gardé, sa clé publique remplacée par celle de l'attaquant."""
    real = SoftKey()
    enroll(client, real)
    locked_out(client)
    opts = client.post("/api/verrou/biometrie/options").json()
    intruder = SoftKey()
    intruder.cred_id = real.cred_id
    con = sqlite3.connect(db.auth_path())
    con.execute("UPDATE auth_passkeys SET public_key = ?", (intruder.cose(),))
    con.commit()
    con.close()
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": intruder.sign_in(opts)})
    assert r.status_code == 401 and "token" not in r.json(), r.text


def test_a_planted_device_is_never_offered(client):
    """Données ouvertes : un appareil posé à côté n'est ni proposé au navigateur ni montré dans Réglages."""
    real = SoftKey()
    enroll(client, real)
    plant(SoftKey())
    assert [p["name"] for p in client.get("/api/verrou/biometrie").json()] == [
        verrou.list_passkeys(db.connect_auth())[0]["name"]]
    plant(SoftKey())
    opts = locked_out(client).post("/api/verrou/biometrie/options").json()
    assert [c["id"] for c in opts["allowCredentials"]] == [b64u(real.cred_id)]


def test_a_planted_device_with_its_own_envelope_opens_nothing_after_a_restart(client):
    """Données fermées : l'appareil posé apporte une enveloppe PRF de SA clé et une étiquette calculée avec
    elle. Elle ne prouve rien : ce n'est pas la clé des données."""
    intruder = PrfKey()
    own_key = coffre.new_key()
    salt = client.post("/api/verrou/biometrie/inscription/options").json()["extensions"]["prf"]["eval"]["first"]
    secret = verrou.prf_output(intruder.prf(salt))
    plant(intruder, prf_salt=salt, prf_slot=verrou.make_prf_slot(own_key, secret, b64u(intruder.cred_id)),
          **({"tag": verrou.passkey_tag(own_key, b64u(intruder.cred_id), intruder.cose())}
             if hasattr(verrou, "passkey_tag") else {}))
    restart()
    locked_out(client)
    r = intruder.unlock(client)
    assert r.status_code in (401, 409) and "token" not in r.json() and not coffre.is_open(), r.text


def test_devices_enrolled_before_this_check_are_removed_once_then_enrolled_again(client):
    """C2 : un appareil sans étiquette (inscrit par une version précédente, ou posé par un autre programme) ne
    peut pas être prouvé. Il est retiré au premier déverrouillage par le code, qui le signale ; l'appareil se
    réinscrit ensuite et marche de nouveau."""
    key = PrfKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    salt = opts["extensions"]["prf"]["eval"]["first"]
    client.post("/api/verrou/biometrie/inscription",
                json={"credential": key.register(opts), "attachment": "platform", "prf": key.prf(salt)})
    con = sqlite3.connect(db.auth_path())
    con.execute("UPDATE auth_passkeys SET tag = NULL")              # comme une inscription d'avant ce correctif
    con.commit()
    con.close()
    restart()                                                          # mise à jour installée, application relancée
    locked_out(client)
    r = key.unlock(client)                                             # son secret PRF ouvre l'enveloppe…
    assert r.status_code == 401 and "réglages" in r.json()["detail"].lower() and not coffre.is_open(), r.text
    plant(SoftKey())                                                   # … et un autre est posé à côté
    r = client.post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 200 and r.json()["removed_devices"] == 2, r.text
    client.headers["Authorization"] = f"Bearer {r.json()['token']}"
    assert client.get("/api/verrou/biometrie").json() == []
    again = SoftKey()
    enroll(client, again)
    locked_out(client)
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": sign_in(client, again)})
    assert r.status_code == 200 and "removed_devices" not in r.json()


def test_a_device_enrolled_by_patrimoine_keeps_working(client):
    """Non-régression : inscription, déverrouillage, reconfirmation, et ouverture des données après un
    redémarrage par le secret PRF de l'appareil."""
    key = PrfKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    salt = opts["extensions"]["prf"]["eval"]["first"]
    r = client.post("/api/verrou/biometrie/inscription",
                    json={"credential": key.register(opts), "attachment": "platform", "prf": key.prf(salt)})
    assert r.status_code == 200 and r.json()["opens_data"] is True
    session = verrou.session_for(client.headers["Authorization"].split()[1], touch=False)
    session.confirmed_until = 0
    assert client.post("/api/verrou/confirmer", json={"credential": sign_in(client, key)}).status_code == 200
    restart()
    locked_out(client)
    r = key.unlock(client)
    assert r.status_code == 200 and coffre.is_open() and "removed_devices" not in r.json(), r.text


def test_old_lock_databases_get_the_tag_column(home):
    coffre._prepare_dir()
    old = sqlite3.connect(db.auth_path())
    old.execute("CREATE TABLE auth_passkeys (id INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL UNIQUE, "
                "public_key BLOB NOT NULL, sign_count INTEGER NOT NULL DEFAULT 0, transports TEXT NOT NULL DEFAULT '[]', "
                "name TEXT NOT NULL, created_at TEXT NOT NULL, last_used_at TEXT)")
    old.commit()
    old.close()
    cols = {r[1] for r in db.connect_auth().execute("PRAGMA table_info(auth_passkeys)")}
    assert "tag" in cols


def test_the_tag_reveals_nothing_and_depends_on_the_data_key(client):
    key = SoftKey()
    enroll(client, key)
    row = db.connect_auth().execute("SELECT * FROM auth_passkeys").fetchone()
    assert row["tag"] and coffre.key().hex() not in row["tag"]
    assert row["tag"] == verrou.passkey_tag(coffre.key(), row["credential_id"], row["public_key"])
    assert row["tag"] != verrou.passkey_tag(os.urandom(32), row["credential_id"], row["public_key"])


@pytest.mark.parametrize("column, value", [("public_key", 10 ** 12), ("public_key", "texte"), ("credential_id", 7),
                                           ("tag", "é" * 64), ("tag", b"\x00" * 32)])
def test_foreign_values_in_a_device_row_are_refused_without_error(client, column, value):
    """Valeurs qu'aucune version de Patrimoine n'écrit : l'appareil n'est pas reconnu, sans erreur 500 ni
    mémoire réservée sans fin (un nombre à la place de la clé publique)."""
    real = SoftKey()
    enroll(client, real)
    opts = locked_out(client).post("/api/verrou/biometrie/options").json()
    con = sqlite3.connect(db.auth_path())
    con.execute(f"UPDATE auth_passkeys SET {column} = ?", (value,))
    con.commit()
    con.close()
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": real.sign_in(opts)})
    assert r.status_code == 401 and "token" not in r.json(), r.text
