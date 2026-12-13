"""Verrouillage : code PIN, blocages progressifs, code de secours, sessions, biométrie (WebAuthn) et routes protégées."""
import base64
import hashlib
import json
import os
import re
import threading

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from conftest import TEST_PIN, unlock
from patrimoine import db, verrou

OTHER_PIN = "385027"
WRONG_PIN = "590271"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SoftKey:
    """Authentificateur logiciel minimal (clé P-256), pour tester le serveur sans navigateur ni capteur."""

    def __init__(self, rp_id="localhost", origin="http://localhost:8502"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.rp_id, self.origin, self.count = rp_id, origin, 0

    def cose(self) -> bytes:
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def client_data(self, kind, challenge, origin=None) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin or self.origin,
                           "crossOrigin": False}).encode()

    def register(self, options, *, uv=True, origin=None) -> dict:
        cdj = self.client_data("webauthn.create", options["challenge"], origin)
        flags = 0x01 | (0x04 if uv else 0) | 0x40                       # présence, vérification, clé jointe
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + self.count.to_bytes(4, "big")
                + bytes(16) + len(self.cred_id).to_bytes(2, "big") + self.cred_id + self.cose())
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(att), "transports": ["internal"]},
                "clientExtensionResults": {}, "authenticatorAttachment": "platform"}

    def sign_in(self, options, *, uv=True, origin=None, rp_id=None) -> dict:
        self.count += 1
        cdj = self.client_data("webauthn.get", options["challenge"], origin)
        flags = 0x01 | (0x04 if uv else 0)
        auth = hashlib.sha256((rp_id or self.rp_id).encode()).digest() + bytes([flags]) + self.count.to_bytes(4, "big")
        sig = self.key.sign(auth + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(auth), "signature": b64u(sig)},
                "clientExtensionResults": {}, "authenticatorAttachment": "platform"}


@pytest.fixture
def clock(monkeypatch):
    t = [1_800_000_000.0]
    monkeypatch.setattr(verrou, "now", lambda: t[0])
    monkeypatch.setattr(verrou, "mono", lambda: t[0])           # le temps passe pour de vrai : les deux horloges
    return t


@pytest.fixture
def clocks(monkeypatch):
    """Horloge murale (réglable par l'utilisateur) et horloge monotone (du noyau), séparées."""
    wall, steady = [1_800_000_000.0], [1000.0]
    monkeypatch.setattr(verrou, "now", lambda: wall[0])
    monkeypatch.setattr(verrou, "mono", lambda: steady[0])
    return wall, steady


def locked_out(c):
    c.headers.pop("Authorization", None)
    return c


# --------------------------------------------------------------------------- choix du code
WEAK = ["123456", "654321", "890123", "246802", "000000", "111111", "121212", "123123", "112233", "123321",
        "147258", "159753", "150389", "031589", "890315", "198903", "031989", "12345", "12345a", "", "1234567"]


@pytest.mark.parametrize("pin", WEAK)
def test_weak_pins_are_refused(pin):
    assert verrou.pin_problem(pin)


@pytest.mark.parametrize("pin", [TEST_PIN, OTHER_PIN, WRONG_PIN, "739264", "907316"])
def test_ordinary_pins_are_accepted(pin):
    assert verrou.pin_problem(pin) is None


def test_first_launch_asks_for_a_pin(anon):
    st = anon.get("/api/verrou").json()
    assert st["configured"] is False and st["passkeys"] == 0
    assert anon.get("/api/overview").json()["locked"] is True              # rien n'est lisible avant le PIN
    r = anon.post("/api/verrou/creer", json={"pin": "123456", "confirmation": "123456"})
    assert r.status_code == 400 and "suite" in r.json()["detail"]
    r = anon.post("/api/verrou/creer", json={"pin": TEST_PIN, "confirmation": OTHER_PIN})
    assert r.status_code == 400 and "correspondent" in r.json()["detail"]
    created = unlock(anon)
    assert re.fullmatch(r"([A-HJKMNP-Z2-9]{4}-){3}[A-HJKMNP-Z2-9]{4}", created["recovery_code"])
    assert anon.get("/api/overview").status_code == 200
    # personne ne peut remplacer le PIN par la route de premier lancement
    assert anon.post("/api/verrou/creer", json={"pin": OTHER_PIN, "confirmation": OTHER_PIN}).status_code == 409


def test_pin_and_recovery_code_are_never_stored(anon):
    """Ni le PIN ni le code de secours : seulement la clé des données, enveloppée par une clé dérivée de chacun."""
    code = unlock(anon)["recovery_code"]
    row = db.connect_auth().execute("SELECT * FROM auth_lock").fetchone()
    assert row["pin_hash"] is None and row["recovery_hash"] is None
    for slot in (row["pin_slot"], row["recovery_slot"]):
        d = json.loads(slot)
        assert d["kdf"] == "argon2id" and len(base64.b64decode(d["salt"])) == 16
    assert json.loads(row["pin_slot"])["salt"] != json.loads(row["recovery_slot"])["salt"]
    dump = json.dumps(dict(row))
    assert TEST_PIN not in dump and verrou.normalize_recovery(code) not in dump and code not in dump
    from patrimoine import coffre
    assert base64.b64encode(coffre.key()).decode() not in dump
    # réglage de production (les tests en utilisent un allégé) : 128 Mio, 3 passes, 4 fils
    assert verrou.KDF_DEFAULT == {"t": 3, "m": 128 * 1024, "p": 4}
    real = verrou.make_hasher()                       # empreintes des versions précédentes (conversion)
    assert real.time_cost >= 3 and real.memory_cost >= 64 * 1024 and real.type.name == "ID"


# --------------------------------------------------------------------------- déverrouillage et blocages
def test_wrong_then_right_pin(anon):
    unlock(anon)
    locked_out(anon)
    r = anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})
    assert r.status_code == 401 and r.json()["tries_before_block"] == 1
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 200 and r.json()["status"]["pin"]["failures"] == 0      # compteur remis à zéro
    assert anon.get("/api/overview", headers={"Authorization": f"Bearer {r.json()['token']}"}).status_code == 200


def test_progressive_blocks_then_recovery_code_then_new_pin(anon, clock):
    recovery = unlock(anon)["recovery_code"]
    other_tab = {"Authorization": anon.headers["Authorization"]}                    # un onglet resté ouvert
    locked_out(anon)
    assert [anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}).status_code for _ in range(2)] == [401] * 2
    r = anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})                      # 3e échec : 30 s d'attente
    assert r.status_code == 429 and r.json()["wait"] == 30 and r.json()["tries_before_disable"] == 2
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 429  # même le bon code attend
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 3                   # sans compter d'essai de plus
    clock[0] += 31
    r = anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})                      # 4e échec : 2 min
    assert r.status_code == 429 and r.json()["wait"] == 120 and r.json()["tries_before_disable"] == 1
    assert anon.get("/api/overview", headers=other_tab).status_code == 200         # onglet encore ouvert
    clock[0] += 121
    r = anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})                      # 5e échec : PIN bloqué
    assert r.status_code == 423 and r.json()["disabled"] is True
    assert anon.get("/api/overview", headers=other_tab).status_code == 401         # tous les onglets refermés
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 423
    assert anon.get("/api/verrou").json()["pin"]["limit"] == 5
    # retour à l'identification complète : le code de secours
    assert anon.post("/api/verrou/secours", json={"code": "AAAA-BBBB-CCCC-DDDD"}).status_code == 401
    r = anon.post("/api/verrou/secours", json={"code": recovery.lower().replace("-", " ")})
    assert r.status_code == 200 and r.json()["must_change"] is True
    auth = {"Authorization": f"Bearer {r.json()['token']}"}
    assert anon.get("/api/overview", headers=auth).status_code == 403              # nouveau PIN d'abord
    assert anon.post("/api/verrou/biometrie/inscription/options", headers=auth).status_code == 403   # pas de détour
    bad = anon.post("/api/verrou/changer", json={"new": "111111", "confirmation": "111111"}, headers=auth)
    assert bad.status_code == 400
    ok = anon.post("/api/verrou/changer", json={"new": OTHER_PIN, "confirmation": OTHER_PIN}, headers=auth)
    assert ok.status_code == 200
    assert anon.get("/api/overview", headers=auth).status_code == 200
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 401  # l'ancien ne marche plus
    assert anon.post("/api/verrou/pin", json={"pin": OTHER_PIN}).status_code == 200


def test_recovery_code_guesses_are_slowed_down(anon, clock):
    unlock(anon)
    locked_out(anon)
    codes = [anon.post("/api/verrou/secours", json={"code": "AAAA-BBBB-CCCC-DDDD"}).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429]
    assert anon.post("/api/verrou/secours", json={"code": "AAAA-BBBB-CCCC-DDDD"}).json()["wait"] > 0


def test_failures_survive_a_restart(anon):
    unlock(anon)
    locked_out(anon)
    for _ in range(3):
        anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})
    verrou.close_all_sessions()                        # comme un redémarrage du serveur
    verrou.invalidate_policy()
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 3


def test_parallel_guesses_are_counted_one_by_one(home):
    con = db.connect_auth()
    verrou.setup(con, TEST_PIN, TEST_PIN)
    results = []

    def guess():
        c = db.connect_auth()
        try:
            verrou.unlock_pin(c, WRONG_PIN)
            results.append(200)
        except verrou.LockError as exc:
            results.append(exc.status)
        finally:
            c.close()

    threads = [threading.Thread(target=guess) for _ in range(25)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(401) == 2 and results.count(429) == 23          # 3 essais évalués, pas un de plus
    assert verrou.status(con)["pin"]["failures"] == 3


# --------------------------------------------------------------------------- sessions
def test_inactivity_expires_the_session_and_locking_revokes_it(anon, clock):
    unlock(anon)
    assert anon.get("/api/overview").status_code == 200
    clock[0] += 4 * 60
    assert anon.post("/api/verrou/actif").status_code == 200            # activité signalée par l'interface
    clock[0] += 5 * 60 + 30
    assert anon.get("/api/overview").status_code == 200                 # 5 min 30 depuis la dernière activité
    clock[0] += 6 * 60 + 1
    assert anon.get("/api/overview").status_code == 401                 # 5 min (+ 1 min de marge) sans rien
    token = anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()["token"]
    anon.headers["Authorization"] = f"Bearer {token}"
    assert anon.post("/api/verrou/verrouiller").json()["ok"]
    assert anon.get("/api/overview").status_code == 401                 # le jeton ne vaut plus rien


def test_sessions_end_after_12_hours_even_when_active(anon, clock):
    unlock(anon)
    anon.put("/api/verrou/reglages", json={"idle_minutes": 30})
    for _ in range(28):                                                # activité toutes les 25 min : 11 h 40
        clock[0] += 25 * 60
        assert anon.post("/api/verrou/actif").status_code == 200
    clock[0] += 25 * 60                                                # 12 h 05 : code redemandé
    assert anon.get("/api/overview").status_code == 401


def test_lock_settings(client):
    st = client.put("/api/verrou/reglages", json={"idle_minutes": 1, "background_seconds": 60}).json()
    assert st["idle_minutes"] == 1 and st["background_seconds"] == 60
    assert client.put("/api/verrou/reglages", json={"idle_minutes": 7}).status_code == 400
    assert client.put("/api/verrou/reglages", json={"preferred": "visage"}).status_code == 400
    st = client.put("/api/verrou/reglages", json={"preferred": "biometrie"}).json()
    assert st["preferred"] == "pin"                                     # pas de biométrie enregistrée


def test_change_pin_needs_the_current_one_and_closes_other_sessions(anon):
    unlock(anon)
    other = anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()["token"]
    body = {"current": WRONG_PIN, "new": OTHER_PIN, "confirmation": OTHER_PIN}
    assert anon.post("/api/verrou/changer", json=body).status_code == 401
    body = {"current": TEST_PIN, "new": OTHER_PIN, "confirmation": "385028"}
    assert anon.post("/api/verrou/changer", json=body).status_code == 400
    body = {"current": TEST_PIN, "new": TEST_PIN, "confirmation": TEST_PIN}
    assert "différent" in anon.post("/api/verrou/changer", json=body).json()["detail"]
    body = {"current": TEST_PIN, "new": OTHER_PIN, "confirmation": OTHER_PIN}
    assert anon.post("/api/verrou/changer", json=body).status_code == 200
    assert anon.get("/api/overview").status_code == 200                                     # cette session continue
    assert anon.get("/api/overview", headers={"Authorization": f"Bearer {other}"}).status_code == 401


def test_new_recovery_code_replaces_the_old_one(anon):
    old = unlock(anon)["recovery_code"]
    assert anon.post("/api/verrou/secours/nouveau", json={"pin": WRONG_PIN}).status_code == 401
    new = anon.post("/api/verrou/secours/nouveau", json={"pin": TEST_PIN}).json()["recovery_code"]
    assert new != old
    locked_out(anon)
    assert anon.post("/api/verrou/secours", json={"code": old}).status_code == 401
    assert anon.post("/api/verrou/secours", json={"code": new}).status_code == 200


def test_cli_reset_when_the_recovery_code_is_lost(client):
    from patrimoine.cli import main
    main(["verrou", "reinitialiser", "--oui"])
    verrou.invalidate_policy()
    assert client.get("/api/overview").status_code == 401             # sessions ouvertes invalidées
    assert client.get("/api/verrou").json()["configured"] is False
    unlock(client, OTHER_PIN)                                          # nouveau PIN au prochain affichage
    assert client.get("/api/overview").status_code == 200
    assert client.get("/api/meta").status_code == 200


# --------------------------------------------------------------------------- toutes les routes sont fermées
def test_every_api_route_is_locked(anon):
    from fastapi.routing import APIRoute
    from patrimoine.web.api import app
    from patrimoine.web.guard import PUBLIC
    checked = 0
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        for method in route.methods:
            if (method, route.path) in PUBLIC:
                continue
            r = anon.request(method, re.sub(r"\{[^}]+\}", "1", route.path), json={})
            assert r.status_code == 401, (method, route.path, r.status_code)
            checked += 1
    assert checked >= 40
    unlock(anon)
    locked_out(anon)
    assert anon.get("/api/export").status_code == 401
    assert anon.get("/api/meta", headers={"Authorization": "Bearer faux-jeton"}).status_code == 401


def test_public_lock_status_reveals_no_personal_data(client):
    client.put("/api/settings", json={"prenom": "Alex"})
    client.post("/api/demo", json={})
    text = locked_out(client).get("/api/verrou").text
    assert "Alex" not in text and "transactions" not in text


# --------------------------------------------------------------------------- biométrie (WebAuthn)
def enroll(client, key):
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    r = client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts), "attachment": "platform"})
    assert r.status_code == 200, r.text
    return opts


def test_passkey_registration_and_unlock(client):
    key = SoftKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    assert opts["rp"]["id"] == "localhost" and opts["authenticatorSelection"]["userVerification"] == "required"
    assert opts["attestation"] == "none"                    # aucune information sur l'appareil n'est demandée
    r = client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts), "attachment": "platform"})
    assert r.status_code == 200 and r.json()["name"].startswith("Cet appareil")
    again = client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts)})
    assert again.status_code == 400                         # défi déjà utilisé
    assert len(client.get("/api/verrou/biometrie").json()) == 1
    stored = db.connect().execute("SELECT * FROM auth_passkeys").fetchone()
    assert len(stored["public_key"]) < 200                  # une clé publique, rien de biométrique
    locked_out(client)
    assert client.get("/api/verrou").json()["passkeys"] == 1
    opts = client.post("/api/verrou/biometrie/options").json()
    assert opts["userVerification"] == "required" and len(opts["allowCredentials"]) == 1
    answer = key.sign_in(opts)
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": answer})
    assert r.status_code == 200
    assert client.get("/api/overview", headers={"Authorization": f"Bearer {r.json()['token']}"}).status_code == 200
    replay = client.post("/api/verrou/biometrie/verifier", json={"credential": answer})
    assert replay.status_code == 400                        # une réponse ne sert qu'une fois


@pytest.mark.parametrize("case", ["biometrie_refusee", "autre_origine", "autre_site", "cle_inconnue", "mauvaise_signature"])
def test_passkey_refusals(client, case):
    key = SoftKey()
    enroll(client, key)
    locked_out(client)
    opts = client.post("/api/verrou/biometrie/options").json()
    if case == "biometrie_refusee":            # l'appareil n'a pas vérifié l'empreinte ou le visage
        answer = key.sign_in(opts, uv=False)
    elif case == "autre_origine":              # page piégée sur un autre port de localhost
        answer = key.sign_in(opts, origin="http://localhost:9999")
    elif case == "autre_site":
        answer = key.sign_in(opts, rp_id="piege.example")
    elif case == "cle_inconnue":
        answer = SoftKey().sign_in(opts)
    else:                                      # même identifiant, autre clé privée
        forger = SoftKey()
        forger.cred_id = key.cred_id
        answer = forger.sign_in(opts)
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": answer})
    assert r.status_code == 401 and "token" not in r.json()


def test_passkey_registration_requires_verification_and_localhost(client):
    key = SoftKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    r = client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts, uv=False)})
    assert r.status_code == 400
    r = client.post("/api/verrou/biometrie/options", headers={"host": "127.0.0.1:8502"})
    assert r.status_code == 400 and "localhost" in r.json()["detail"]


def test_passkey_unlock_clears_a_blocked_pin_and_can_be_removed(clock, client):
    key = SoftKey()
    enroll(client, key)
    client.put("/api/verrou/reglages", json={"preferred": "biometrie"})
    locked_out(client)
    for _ in range(10):
        client.post("/api/verrou/pin", json={"pin": WRONG_PIN})
        clock[0] += 3601
    assert client.get("/api/verrou").json()["pin"]["disabled"] is True
    opts = client.post("/api/verrou/biometrie/options").json()
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": key.sign_in(opts)})
    assert r.status_code == 200 and r.json()["status"]["pin"]["disabled"] is False
    assert r.json()["status"]["preferred"] == "biometrie"
    client.headers["Authorization"] = f"Bearer {r.json()['token']}"
    passkey = client.get("/api/verrou/biometrie").json()[0]
    assert client.delete(f"/api/verrou/biometrie/{passkey['id']}").json()["status"]["preferred"] == "pin"
    assert locked_out(client).post("/api/verrou/biometrie/options").status_code == 404
