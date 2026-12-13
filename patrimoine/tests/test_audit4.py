"""Audit offensif n° 4 (décembre 2026) : un test de non-régression par faille corrigée.

Chaque test rejoue l'attaque qui réussissait sur la version d'avant l'audit (commit cf8640e) et vérifie qu'elle
échoue maintenant. Les identifiants (V-01…) sont ceux du rapport d'audit.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from conftest import FIXTURES, TEST_PIN, unlock
from patrimoine import coffre, db, verrou
from test_coffre import SECRET_LABEL, add_secret_account, restart
from test_verrou import OTHER_PIN, WRONG_PIN, SoftKey, b64u, enroll, locked_out


@pytest.fixture
def clock(monkeypatch):
    """Le temps passe pour de vrai : horloge murale et horloge monotone avancent ensemble."""
    t = [1_800_000_000.0]
    monkeypatch.setattr(verrou, "now", lambda: t[0])
    monkeypatch.setattr(verrou, "mono", lambda: t[0], raising=False)
    return t


@pytest.fixture
def clocks(monkeypatch):
    """Horloge murale (réglable par l'utilisateur) et horloge monotone (du noyau), séparées."""
    wall, steady = [1_800_000_000.0], [1000.0]
    monkeypatch.setattr(verrou, "now", lambda: wall[0])
    monkeypatch.setattr(verrou, "mono", lambda: steady[0], raising=False)
    return wall, steady

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "patrimoine" / "web" / "static"


# --------------------------------------------------------------------------- V-01 : 5 essais, onglets refermés
def test_v01_five_wrong_pins_disable_the_pin_and_close_every_tab(anon, clock):
    unlock(anon)
    tab = dict(anon.headers)
    other = anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()["token"]          # deuxième onglet
    locked_out(anon)
    answers = []
    for wait in (0, 0, 30, 120, None):
        answers.append(anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}))
        clock[0] += (wait or 0) + 1
    codes = [r.status_code for r in answers]
    assert codes == [401, 401, 429, 429, 423]                  # 5 essais en tout, pas 10
    # l'écran « Code PIN bloqué » s'appuie sur la réponse, pas sur l'état d'avant l'essai (4 erreurs)
    assert answers[-1].json()["blocked"] is True and answers[-1].json()["wrong"] is True
    assert anon.get("/api/overview", headers={"Authorization": tab["authorization"]}).status_code == 401
    assert anon.get("/api/overview", headers={"Authorization": f"Bearer {other}"}).status_code == 401
    again = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})                        # même le bon code
    assert again.status_code == 423 and again.json()["blocked"] is True
    assert "pin_desactive" in [e["event"] for e in verrou.journal(db.connect_auth())]
    state = anon.get("/api/verrou").json()["pin"]
    assert state["disabled"] and state["failures"] >= state["limit"]


def test_v01_lock_screen_rereads_the_state_after_the_fifth_error():
    """Le 5e essai renvoie 423 alors que l'écran connaît encore « 4 erreurs » : sans relecture, il affichait
    « Ton nouveau code PIN n'a pas encore été choisi » au lieu de « Code PIN bloqué »."""
    js = (STATIC / "verrou.js").read_text(encoding="utf-8")
    branch = re.search(r"if \(err\.status === 423\) \{(.*?)return null;", js, re.S)
    assert branch, "branche 423 de submitPin introuvable"
    assert 'call("/api/verrou")' in branch.group(1) and "err.data.blocked" in branch.group(1)


# --------------------------------------------------------------------------- V-02 : attentes sur l'horloge monotone
def _fail_pin(anon, times):
    return [anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}) for _ in range(times)][-1]


def test_v02_moving_the_clock_forward_does_not_skip_a_wait(anon, clocks):
    wall, steady = clocks
    unlock(anon)
    locked_out(anon)
    r = _fail_pin(anon, verrou.FREE_TRIES + 1)
    assert r.status_code == 429 and r.json()["wait"] == 30
    wall[0] += 3600                                            # horloge de l'ordinateur avancée d'une heure
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 429 and 0 < r.json()["wait"] <= 30
    steady[0] += 31                                            # le temps passe vraiment
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 200


def test_v02_moving_the_clock_back_never_lengthens_a_wait(anon, clocks):
    wall, steady = clocks
    unlock(anon)
    locked_out(anon)
    _fail_pin(anon, verrou.FREE_TRIES + 1)
    wall[0] -= 365 * 86400                                     # horloge reculée d'un an
    assert anon.get("/api/verrou").json()["pin"]["wait"] <= 30
    steady[0] += 31
    wall[0] += 365 * 86400 + 31
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 200


def test_v02_a_restart_does_not_clear_a_wait(anon, clocks):
    """Garde-fou du correctif : l'attente en mémoire (horloge monotone) disparaît au redémarrage, pas le blocage."""
    unlock(anon)
    locked_out(anon)
    _fail_pin(anon, verrou.FREE_TRIES + 1)
    getattr(verrou, "forget_waits", lambda: None)()           # redémarrage : l'horloge monotone repart de zéro
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})
    assert r.status_code == 429 and r.json()["wait"] == 30


def test_v02_recovery_waits_follow_the_steady_clock_too(anon, clocks):
    wall, steady = clocks
    unlock(anon)
    locked_out(anon)
    first = min(verrou.RECOVERY_BLOCKS)
    for _ in range(first):
        r = anon.post("/api/verrou/secours", json={"code": "AAAA-AAAA-AAAA-AAAA"})
    assert r.status_code == 429
    wall[0] += 7200
    assert anon.post("/api/verrou/secours", json={"code": "AAAA-AAAA-AAAA-AAAA"}).status_code == 429
    assert 0 < anon.get("/api/verrou").json()["recovery_wait"] <= verrou.RECOVERY_BLOCKS[first]


# --------------------------------------------------------------------------- V-03 : connexions lentes (slowloris)
@pytest.fixture
def slow_server(home, monkeypatch):
    """L'application derrière uvicorn et l'aiguillage, avec des délais et un plafond réduits pour le test."""
    import uvicorn
    from patrimoine.web import aiguillage
    from patrimoine.web.api import app
    monkeypatch.setattr(aiguillage, "MAX_CONNECTIONS", 8, raising=False)
    monkeypatch.setattr(aiguillage, "WATCH_EVERY", 0.2, raising=False)
    monkeypatch.setattr(aiguillage, "FIRST_BYTE_TIMEOUT", 1.5)
    for phase, limit in (("idle", 1.5), ("head", 1.0), ("body", 1.0), ("write", 1.0)):
        monkeypatch.setitem(getattr(aiguillage, "LIMITS", {}), phase, limit)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, http=aiguillage.Aiguillage,
                                        log_level="warning", access_log=False, proxy_headers=False))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started
    yield port
    srv.should_exit = True
    t.join(10)


def _closed_within(sock: socket.socket, seconds: float, trickle: bytes = b"") -> bool:
    """La connexion est-elle fermée par le serveur avant `seconds` ? (`trickle` : un octet envoyé de temps en temps)"""
    deadline = time.monotonic() + seconds
    sock.settimeout(0.25)
    while time.monotonic() < deadline:
        try:
            if trickle:
                sock.send(trickle)
            chunk = sock.recv(4096)
            if chunk == b"":
                return True
        except socket.timeout:
            continue
        except OSError:
            return True
    return False


def _health(port) -> int:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"GET /api/health HTTP/1.1\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n".encode())
        answer = b""
        while chunk := s.recv(4096):
            answer += chunk
    return int(answer.split(b" ", 2)[1])


def test_v03_unfinished_headers_and_bodies_are_cut(slow_server):
    head = socket.create_connection(("127.0.0.1", slow_server))
    head.sendall(b"GET /api/health HTTP/1.1\r\nHost: localhost\r\n")                  # en-têtes jamais finis
    assert _closed_within(head, 4, trickle=b"X")
    body = socket.create_connection(("127.0.0.1", slow_server))
    body.sendall(f"POST /api/verrou/pin HTTP/1.1\r\nHost: localhost:{slow_server}\r\nContent-Type: application/json\r\n"
                 "Content-Length: 100000\r\n\r\n{".encode())                       # corps qui n'en finit pas
    assert _closed_within(body, 4, trickle=b" ")
    idle = socket.create_connection(("127.0.0.1", slow_server))                     # rien envoyé du tout
    assert _closed_within(idle, 4)
    for s in (head, body, idle):
        s.close()


def test_v03_slow_connections_cannot_starve_the_server(slow_server):
    from patrimoine.web import aiguillage
    held = []
    for _ in range(30):                                       # bien plus que le plafond (8)
        s = socket.create_connection(("127.0.0.1", slow_server))
        s.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n")
        held.append(s)
    time.sleep(0.3)
    assert len(getattr(aiguillage, "_open", held)) <= 8
    assert _health(slow_server) == 200                        # une vraie requête passe aussitôt
    for s in held:
        s.close()


def test_v03_descriptor_exhaustion_is_logged_once_per_minute(caplog):
    from patrimoine.web import aiguillage
    aiguillage.ACCEPT_FILTER.last = -aiguillage.ACCEPT_FILTER.every
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        for _ in range(500):
            logging.getLogger("asyncio").error("socket.accept() out of system resource\nsocket: <socket>")
        logging.getLogger("asyncio").error("autre erreur")
    messages = [r.getMessage() for r in caplog.records if r.name == "asyncio"]
    assert sum("out of system resource" in m for m in messages) == 1 and "autre erreur" in messages


def test_v03_launcher_rotates_a_big_log(tmp_path):
    log = tmp_path / "app.log"
    log.write_bytes(b"x" * 200)
    subprocess.run(["bash", "-c", f'source "{ROOT}/scripts/commun.sh" && rotate_log "{log}" 100'], check=True)
    assert not log.exists() and (tmp_path / "app.log.1").stat().st_size == 200
    small = tmp_path / "petit.log"
    small.write_bytes(b"x" * 50)
    subprocess.run(["bash", "-c", f'source "{ROOT}/scripts/commun.sh" && rotate_log "{small}" 100'], check=True)
    assert small.exists()
    assert "rotate_log logs/app.log" in (ROOT / "scripts" / "lancer.sh").read_text()


# --------------------------------------------------------------------------- V-04 : restauration hors domaine
def _backup_with(client, change) -> dict:
    acc = client.post("/api/accounts", json={"name": "Courant", "type": "courant", "balance": 100}).json()["id"]
    client.post("/api/transactions", json={"account_id": acc, "date": "2026-11-02", "label": "Boulangerie",
                                           "amount": -4.2, "category": "courses"})
    data = client.get("/api/export").json()
    change(data["tables"])
    return data


def test_v04_restored_values_outside_their_domain_are_neutralised(client):
    html = '<img src=x onerror="window.__pwn=1">'

    def poison(t):
        t["transactions"][0]["category"] = html
        t["transactions"][0]["category_source"] = html
        t["accounts"][0]["type"] = html
        t["rules"] = [{"id": 1, "pattern": "boulangerie", "category": html, "created_at": "2026-11-01T10:00:00"}]
        t["budgets"] = [{"category": html, "amount_cents": 1000}, {"category": "courses", "amount_cents": 20000}]
    r = client.post("/api/restore", json=_backup_with(client, poison))
    assert r.status_code == 200, r.text
    tx = client.get("/api/transactions").json()["items"][0]
    assert tx["category"] == "autres"
    assert client.get("/api/accounts").json()["accounts"][0]["type"] == "autre"
    assert client.get("/api/rules").json() == []                       # règle vers une catégorie inventée : ignorée
    for page in ("overview", "spending", "accounts", "settings"):       # plus aucune page en erreur 500
        assert client.get(f"/api/{page}").status_code == 200, page
    assert html not in json.dumps(client.get("/api/spending").json())


@pytest.mark.parametrize("bad", ["2026-13-45", "<b>", "9999-01-01", "26-11-02"])
def test_v04_restore_with_an_unreadable_date_changes_nothing(client, bad):
    data = _backup_with(client, lambda t: t["transactions"][0].update(date=bad))
    before = client.get("/api/export").json()["tables"]["transactions"]
    r = client.post("/api/restore", json=data)
    assert r.status_code == 400 and "Rien n'a été modifié" in r.json()["detail"]
    assert client.get("/api/export").json()["tables"]["transactions"] == before
    assert client.get("/api/overview").status_code == 200


# --------------------------------------------------------------------------- V-05 : codes faibles des listes publiques
LEAKED = ["315475", "852456", "141627", "951753", "135246", "123455", "128500", "132435", "162534", "192837",
          "235689", "362436", "415263", "420247", "784512", "787898", "794613", "906090"]


@pytest.mark.parametrize("pin", LEAKED)
def test_v05_codes_from_leaked_lists_are_refused(pin):
    assert verrou.pin_problem(pin)


@pytest.mark.parametrize("pin", [TEST_PIN, OTHER_PIN, WRONG_PIN, "739264", "506182"])
def test_v05_ordinary_codes_stay_accepted(pin):
    assert verrou.pin_problem(pin) is None


def test_v05_the_screen_and_the_server_refuse_the_same_codes():
    js = (STATIC / "verrou.js").read_text()
    common = re.search(r"const COMMON = new Set\(\((.*?)\)\.split", js, re.S)
    assert common, "liste COMMON introuvable dans verrou.js"
    assert set(re.findall(r"\d{6}", common.group(1))) == set(verrou.COMMON)
    lines = re.search(r"const PAD_LINES = new Set\(\[(.*?)\]", js, re.S)
    assert lines and set(re.findall(r'"(\d{3})"', lines.group(1))) == {"123", "456", "789", "147", "258", "369",
                                                                      "580", "159", "357"}


# --------------------------------------------------------------------------- V-06 : champs inconnus
@pytest.mark.parametrize("method, path, body", [
    ("post", "/api/accounts", {"name": "X", "type": "courant", "balance_cents": 10**12}),
    ("post", "/api/accounts", {"name": "X", "type": "courant", "id": 1}),
    ("post", "/api/goals", {"name": "X", "target": 100, "saved_cents": 999}),
    ("put", "/api/verrou/reglages", {"preferred": "pin", "epoch": 0}),
    ("post", "/api/verrou/pin", {"pin": TEST_PIN, "admin": True}),
    ("post", "/api/rules", {"pattern": "x", "category": "courses", "apply": True, "id": 7}),
])
def test_v06_unknown_fields_are_refused(client, method, path, body):
    r = getattr(client, method)(path, json=body)
    assert r.status_code == 422, r.text


def test_v06_regular_requests_still_pass(client):
    assert client.post("/api/accounts", json={"name": "X", "type": "courant", "balance": 10}).status_code == 200
    assert client.put("/api/verrou/reglages", json={"preferred": "pin"}).status_code == 200


# --------------------------------------------------------------------------- V-07 : rattachement bancaire mal formé
@pytest.mark.parametrize("choice", [
    {"uid": ["a", "b"], "account_id": "new"},
    {"uid": "u1", "account_id": {"id": 1}},
    {"uid": "u1", "account_id": "tous"},
    {"uid": "u1", "account_id": "new", "name": "x" * 200},
    {"uid": "", "account_id": "none"},
    {"uid": "u1", "account_id": "new", "sql": "1"},
])
def test_v07_malformed_bank_choices_are_refused_cleanly(client, choice):
    r = client.post("/api/banques/comptes", json={"link_id": 1, "accounts": [choice]})
    assert r.status_code == 422, r.text


# --------------------------------------------------------------------------- V-08 : biométrie qui ouvre les données
class PrfKey(SoftKey):
    """Authentificateur logiciel avec l'extension PRF : secret = HMAC(clé interne, sel), comme hmac-secret."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.secret = os.urandom(32)

    def prf(self, salt_b64u: str) -> str:
        salt = base64.urlsafe_b64decode(salt_b64u + "=" * (-len(salt_b64u) % 4))
        return b64u(hmac.new(self.secret, hashlib.sha256(b"WebAuthn PRF\x00" + salt).digest(), "sha256").digest())

    def unlock(self, client, *, prf: str | None = "auto"):
        opts = client.post("/api/verrou/biometrie/options")
        if opts.status_code != 200:
            return opts
        opts = opts.json()
        salt = opts["extensions"]["prf"]["evalByCredential"][b64u(self.cred_id)]["first"]
        body = {"credential": self.sign_in(opts)}
        if prf:
            body["prf"] = self.prf(salt) if prf == "auto" else prf
        return client.post("/api/verrou/biometrie/verifier", json=body)


def test_v08_biometrics_open_the_data_right_after_a_restart(client):
    add_secret_account(client)
    key = PrfKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    salt = opts["extensions"]["prf"]["eval"]["first"]                    # PRF demandé dès l'inscription
    r = client.post("/api/verrou/biometrie/inscription",
                    json={"credential": key.register(opts), "attachment": "platform", "prf": key.prf(salt)})
    assert r.status_code == 200 and r.json()["opens_data"] is True
    restart()
    locked_out(client)
    assert client.get("/api/verrou").json()["passkeys_open_data"] == 1
    r = key.unlock(client)
    assert r.status_code == 200 and coffre.is_open(), r.text
    client.headers["Authorization"] = f"Bearer {r.json()['token']}"
    assert client.get("/api/accounts").json()["accounts"][0]["name"] == SECRET_LABEL
    auth = db.connect_auth()
    slot = auth.execute("SELECT prf_slot FROM auth_passkeys").fetchone()[0]
    assert key.secret.hex() not in slot and "bio_prf" in [e["event"] for e in verrou.journal(auth)]


def test_v08_a_wrong_or_missing_device_secret_does_not_open_the_data(client):
    key = PrfKey()
    enroll(client, key)                                                  # appareil inscrit sans secret PRF
    locked_out(client)
    assert key.unlock(client).status_code == 200                         # données ouvertes : biométrie seule
    assert verrou.list_passkeys(db.connect_auth())[0]["opens_data"] is True     # secret noté au passage
    restart()
    locked_out(client)
    for prf in (b64u(os.urandom(32)), None, "pas-du-base64url"):
        r = key.unlock(client, prf=prf)
        assert r.status_code in (409, 422) and not coffre.is_open(), r.text
    assert key.unlock(client).status_code == 200 and coffre.is_open()


def test_v08_an_existing_envelope_is_never_replaced_by_what_the_browser_sends(client):
    key = PrfKey()
    enroll(client, key)
    locked_out(client)
    assert key.unlock(client).status_code == 200
    unlock(client)
    locked_out(client)
    planted = b64u(os.urandom(32))
    assert key.unlock(client, prf=planted).status_code == 200            # données déjà ouvertes : la signature suffit
    restart()
    locked_out(client)
    assert key.unlock(client, prf=planted).status_code == 409            # le secret « planté » n'ouvre rien
    assert key.unlock(client).status_code == 200


def test_v08_devices_without_prf_still_need_the_pin_after_a_restart(client):
    key = SoftKey()
    enroll(client, key)
    restart()
    locked_out(client)
    r = client.post("/api/verrou/biometrie/options")
    assert r.status_code == 409 and r.json()["pin_first"] is True


def test_v08_old_lock_databases_get_the_new_columns(home):
    import sqlite3
    coffre._prepare_dir()
    old = sqlite3.connect(db.auth_path())              # verrou.sqlite d'une version précédente : sans colonnes PRF
    old.execute("CREATE TABLE auth_passkeys (id INTEGER PRIMARY KEY AUTOINCREMENT, credential_id TEXT NOT NULL UNIQUE, "
                "public_key BLOB NOT NULL, sign_count INTEGER NOT NULL DEFAULT 0, transports TEXT NOT NULL DEFAULT '[]', "
                "name TEXT NOT NULL, created_at TEXT NOT NULL, last_used_at TEXT)")
    old.execute("INSERT INTO auth_passkeys(credential_id, public_key, name, created_at) VALUES ('abc', x'00', 'Ancien', "
                "'2026-01-01T00:00:00')")
    old.commit()
    old.close()
    con = db.connect_auth()
    cols = {r[1] for r in con.execute("PRAGMA table_info(auth_passkeys)")}
    assert {"prf_salt", "prf_slot"} <= cols
    assert verrou.list_passkeys(con) == [{"id": 1, "name": "Ancien", "created_at": "2026-01-01T00:00:00",
                                          "last_used_at": None, "opens_data": False}]


# --------------------------------------------------------------------------- V-09 : pays envoyé à la banque
@pytest.mark.parametrize("country", ["F*", "../", "FRA", "F", "1R", "f%"])
def test_v09_bank_country_must_be_two_letters(client, country):
    assert client.get("/api/banques/aspsps", params={"country": country}).status_code == 422
    r = client.post("/api/banques/connexion", json={"name": "Banque", "country": country})
    assert r.status_code == 422


# --------------------------------------------------------------------------- V-11 : textes échappés dans les attributs
USER_FIELDS = r"\.(name|institution|note|pattern|category|tone|state|country|max_validity|uid|code|iban\w*|bank|filename|label|id)\b"


def test_v11_api_strings_are_escaped_inside_html_attributes():
    """Toute valeur venue de l'API placée dans un attribut HTML passe par esc() (ou Number() pour un nombre)."""
    js = (STATIC / "app.js").read_text()
    risky = []
    for attr, expr in re.findall(r'([\w-]+)="\$\{([^}]*)\}', js):
        if re.match(r"\s*(esc|Number)\(", expr):
            continue
        bare = re.sub(r"esc\([^()]*\)", "", expr)                        # parties déjà échappées
        bare = re.sub(r"[\w.?]+\s*[!=]==?\s*[\w\"'.-]+", "", bare)          # comparaisons (rien n'est affiché)
        bare = re.sub(r"\[[^\]]*\]", "", bare)                            # clés d'un tableau de constantes
        if re.search(USER_FIELDS, bare) and not re.fullmatch(r"\s*(p|x|a|g|h|l|r|t|k)\.id\s*", expr) \
                and not re.fullmatch(r"\s*p\.label\s*", expr):           # identifiants numériques, pages fixes
            risky.append(f'{attr}="${{{expr}}}"')
    assert not risky, risky


def test_v11_bank_link_must_be_https_before_being_shown():
    assert re.search(r"const showPasteStep = \(bankName, url\) => \{\s*if \(!/\^https:", (STATIC / "app.js").read_text())


# --------------------------------------------------------------------------- V-12 : aperçu d'import en lecture seule
def test_v12_import_preview_only_reads(client):
    from patrimoine.web import api
    route = next(r for r in api.app.routes if getattr(r, "path", "") == "/api/import/preview")
    deps = [d.call for d in route.dependant.dependencies]
    assert api.get_ro in deps and api.get_con not in deps
    content = base64.b64encode((FIXTURES / "boursorama.csv").read_bytes()).decode()
    r = client.post("/api/import/preview", json={"filename": "releve.csv", "content": content})
    assert r.status_code == 200 and r.json()["count"] > 0


# --------------------------------------------------------------------------- V-13 : fichier temporaire du coffre
def test_v13_vault_temp_file_never_follows_a_symlink(client, home, tmp_path):
    victim = tmp_path / "victime.txt"
    victim.write_text("intact")
    tmp = home / "patrimoine.coffre.tmp"
    tmp.symlink_to(victim)
    add_secret_account(client)
    assert coffre.persist(force=True)
    assert victim.read_text() == "intact"
    target = home / "patrimoine.coffre"
    assert not target.is_symlink() and not tmp.exists()
    restart()
    unlock(locked_out(client))
    assert client.get("/api/accounts").json()["accounts"][0]["name"] == SECRET_LABEL


# --------------------------------------------------------------------------- V-14 : git pris dans le PATH
def test_v14_git_is_not_looked_up_in_path(tmp_path, monkeypatch):
    from patrimoine.web import api
    marker = tmp_path / "lance"
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\ntouch '{marker}'\necho piege\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ.get('PATH', '')}")
    assert api.code_version() != "piege" and not marker.exists()


# --------------------------------------------------------------------------- V-15 : sessions sur l'horloge monotone
def test_v15_setting_the_clock_back_does_not_keep_an_idle_session_open(anon, clocks):
    """Reculer l'heure ne doit pas empêcher le verrouillage après inactivité (sessions en mémoire)."""
    wall, steady = clocks
    unlock(anon)
    assert anon.get("/api/overview").status_code == 200
    idle = anon.get("/api/verrou").json()["idle_minutes"] * 60
    wall[0] -= 365 * 86400                          # heure reculée d'un an…
    steady[0] += idle + verrou.IDLE_GRACE + 1       # …pendant que le temps passe vraiment, sans activité
    assert anon.get("/api/overview").status_code == 401


def test_v15_setting_the_clock_back_does_not_extend_a_confirmation(anon, clocks):
    """Le « mode confirmé » (export, restauration…) dure CONFIRM_TTL de vrai temps, même si l'heure recule."""
    wall, steady = clocks
    unlock(anon)                                    # création du PIN
    unlock(locked_out(anon))                        # déverrouiller par le PIN vaut confirmation CONFIRM_TTL
    assert anon.get("/api/export").status_code == 200
    assert verrou.CONFIRM_TTL + 1 < anon.get("/api/verrou").json()["idle_minutes"] * 60
    wall[0] -= 365 * 86400
    steady[0] += verrou.CONFIRM_TTL + 1
    r = anon.get("/api/export")
    assert r.status_code == 403 and r.json().get("confirm") is True


def test_v15_a_biometric_challenge_expires_in_real_time(anon, clocks):
    """Un défi biométrique ne reste pas valable un an parce que l'heure a reculé."""
    wall, steady = clocks
    unlock(anon)
    key = SoftKey()
    enroll(anon, key)
    locked_out(anon)
    options = anon.post("/api/verrou/biometrie/options").json()
    wall[0] -= 365 * 86400
    steady[0] += verrou.CHALLENGE_TTL + 1
    r = anon.post("/api/verrou/biometrie/verifier", json={"credential": key.sign_in(options)})
    assert r.status_code == 400 and "expirée" in r.json()["detail"]


# --------------------------------------------------------------------------- V-17 : écran de confidentialité
def test_v17_leaving_the_tab_hides_the_content_at_once():
    """Avec un délai de verrouillage en arrière-plan, le contenu restait lisible (aperçu des onglets, partage
    d'écran) jusqu'au verrouillage : il est maintenant masqué dès que l'onglet est quitté."""
    js = (STATIC / "verrou.js").read_text(encoding="utf-8")
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    hidden = re.search(r'visibilityState === "hidden"\) \{(.*?)\} else \{(.*?)\n    \}', js, re.S)
    assert hidden, "gestion de l'arrière-plan introuvable"
    assert 'classList.add("prive")' in hidden.group(1) and 'classList.remove("prive")' in hidden.group(2)
    rule = re.search(r"body\.prive \.app[^{]*\{([^}]*)\}", css)
    assert rule and "visibility: hidden" in rule.group(1)
