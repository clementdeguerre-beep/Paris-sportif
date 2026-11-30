"""Attaques rejouées (rapport de red team) : chacune doit échouer. Données de test uniquement, aucun service tiers."""
import base64
import time

import pytest

from conftest import TEST_PIN, unlock
from patrimoine import db, verrou
from patrimoine.importers import csvbank
from test_verrou import SoftKey

OTHER_PIN = "385027"


@pytest.fixture
def clock(monkeypatch):
    t = [1_800_000_000.0]
    monkeypatch.setattr(verrou, "now", lambda: t[0])
    return t


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def pin_session(client):
    """Session ouverte par le PIN (la session du premier lancement a 10 min de confirmation pour la biométrie)."""
    client.headers["Authorization"] = "Bearer " + client.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()["token"]


# --------------------------------------------------------------------------- A13 : relevés piégés (ReDoS)
def test_crafted_statements_do_not_freeze_the_server():
    rows = "\n".join(f"0{d}/11/2026;Achat {d};-1{d},00" for d in range(1, 9))
    for payload in ((rows + "\n09/11/2026;Piege;1" + " " * 200_000 + "x\n").encode(),       # cellule « nombre » piégée
                    ("Date;Libellé;Montant\n" + rows + "\n09/11/2026;x;1" + " " * 200_000 + "x\n").encode(),
                    ("OFXHEADER:100\n<OFX>" + "<STMTTRN>" * 150_000).encode()):          # balises non fermées
        start = time.perf_counter()
        try:
            csvbank.parse(payload)
        except csvbank.ImportProblem:
            pass
        assert time.perf_counter() - start < 2


def test_numbers_are_still_recognised():
    for text, cents in (("1 234,56 €", 1234.56), ("-12,30", -12.3), ("12,30-", -12.3), ("+3 514,00", 3514.0)):
        assert csvbank.looks_number(text) and csvbank.parse_amount(text) == cents
    assert not csvbank.looks_number("1" + " " * 100 + "2")


# --------------------------------------------------------------------------- A9 : biométrie hameçonnée (Host falsifié)
def test_passkey_answer_from_another_localhost_page_is_refused(client):
    key = SoftKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    assert client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts)}).status_code == 200
    client.headers.pop("Authorization")
    opts = client.post("/api/verrou/biometrie/options").json()
    phished = key.sign_in(opts, origin="http://localhost:3000")      # approuvée sur la page piégée
    r = client.post("/api/verrou/biometrie/verifier", json={"credential": phished}, headers={"host": "localhost:3000"})
    assert r.status_code == 401 and "token" not in r.json()


# --------------------------------------------------------------------------- A10 : accès bref à l'appli ouverte
def test_sensitive_actions_need_a_recent_pin(clock, client):
    pin_session(client)
    clock[0] += verrou.CONFIRM_TTL + 1                               # déverrouillée il y a plus de 5 minutes
    key = SoftKey()
    attempts = {
        "export": lambda: client.get("/api/export"),
        "restauration": lambda: client.post("/api/restore", json={"application": "patrimoine", "tables": {}}),
        "effacement": lambda: client.post("/api/wipe", json={"confirm": "EFFACER"}),
        "biométrie": lambda: client.post("/api/verrou/biometrie/inscription/options"),
        "retrait biométrie": lambda: client.delete("/api/verrou/biometrie/1"),
        "banque": lambda: client.post("/api/banques/config", json={"app_id": "11111111-2222-4333-8444-555555555555"}),
        "oubli banque": lambda: client.delete("/api/banques/config"),
        "verrou affaibli": lambda: client.put("/api/verrou/reglages", json={"idle_minutes": 30}),
    }
    for name, call in attempts.items():
        r = call()
        assert r.status_code == 403 and r.json()["confirm"] is True, name
    assert client.put("/api/verrou/reglages", json={"idle_minutes": 1}).status_code == 200    # renforcer : libre
    assert client.post("/api/verrou/confirmer", json={"pin": "590271"}).status_code == 401
    assert client.post("/api/verrou/confirmer", json={"pin": TEST_PIN}).status_code == 200
    assert client.get("/api/export").status_code == 200
    assert client.post("/api/verrou/biometrie/inscription/options").status_code == 200
    assert client.put("/api/verrou/reglages", json={"idle_minutes": 5}).status_code == 200    # confirmé : permis
    clock[0] += verrou.CONFIRM_TTL + 1
    assert client.get("/api/export").status_code == 403                # la confirmation expire


def test_confirmation_by_passkey(clock, client):
    key = SoftKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts)})
    pin_session(client)
    clock[0] += verrou.CONFIRM_TTL + 1
    assert client.get("/api/export").status_code == 403
    opts = client.post("/api/verrou/biometrie/options").json()
    assert client.post("/api/verrou/confirmer", json={"credential": key.sign_in(opts, uv=False)}).status_code == 401
    opts = client.post("/api/verrou/biometrie/options").json()
    assert client.post("/api/verrou/confirmer", json={"credential": key.sign_in(opts)}).status_code == 200
    assert client.get("/api/export").status_code == 200


def test_demo_over_real_data_needs_confirmation(clock, client):
    client.post("/api/import/commit", json={"filename": "b.csv", "content": b64(
        "Date;Libellé;Montant\n01/11/2026;Café;-2,50\n".encode()), "new_account": {"name": "Courant"}})
    pin_session(client)
    clock[0] += verrou.CONFIRM_TTL + 1
    assert client.post("/api/demo", json={"confirm": "DEMO"}).status_code == 403


# --------------------------------------------------------------------------- A11 : code de secours réutilisable
def test_recovery_code_is_single_use(anon):
    recovery = unlock(anon)["recovery_code"]
    anon.headers.pop("Authorization")
    first = anon.post("/api/verrou/secours", json={"code": recovery})
    assert first.status_code == 200 and first.json()["status"]["has_recovery"] is False
    assert anon.post("/api/verrou/secours", json={"code": recovery}).status_code == 409   # déjà consommé
    auth = {"Authorization": f"Bearer {first.json()['token']}"}
    r = anon.post("/api/verrou/changer", json={"new": OTHER_PIN, "confirmation": OTHER_PIN}, headers=auth).json()
    fresh = r["recovery_code"]
    assert fresh != recovery and r["status"]["has_recovery"] is True
    assert anon.post("/api/verrou/secours", json={"code": fresh}).status_code == 200


# --------------------------------------------------------------------------- A12 : verrouillage de tous les onglets
def test_lock_everywhere_closes_every_tab(anon):
    unlock(anon)
    a = anon.headers.pop("Authorization")
    b = "Bearer " + anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()["token"]
    assert anon.post("/api/verrou/verrouiller", json={"everywhere": True}, headers={"Authorization": "Bearer faux"}).json()["ok"]
    assert anon.get("/api/overview", headers={"Authorization": b}).status_code == 200      # faux jeton : rien fermé
    anon.post("/api/verrou/verrouiller", json={"everywhere": True}, headers={"Authorization": a})
    assert anon.get("/api/overview", headers={"Authorization": a}).status_code == 401
    assert anon.get("/api/overview", headers={"Authorization": b}).status_code == 401


def test_periodic_session_check_does_not_extend_the_session(clock, client):
    for _ in range(7):                                    # 7 vérifications en 6 min 18, aucune activité réelle
        clock[0] += 54
        r = client.get("/api/verrou/session")
    assert r.status_code == 401                            # 5 min (+1) sans activité : session terminée


# --------------------------------------------------------------------------- journal de sécurité
def test_security_journal_and_intrusion_warning(anon):
    unlock(anon)
    anon.headers.pop("Authorization")
    for _ in range(3):
        anon.post("/api/verrou/pin", json={"pin": "590271"})
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()
    assert r["failed_attempts"] == 3                       # l'interface prévient : 3 essais ratés depuis la dernière fois
    anon.headers["Authorization"] = f"Bearer {r['token']}"
    anon.get("/api/export")
    events = anon.get("/api/verrou/journal").json()
    kinds = [e["event"] for e in events]
    assert kinds[:2] == ["export", "pin_ok"] and kinds.count("pin_echec") == 3 and "creation" in kinds
    dump = str(events)
    assert TEST_PIN not in dump and "Bearer" not in dump and r["token"] not in dump
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()["failed_attempts"] == 0


# --------------------------------------------------------------------------- A16 : entrées hors bornes
def test_out_of_bounds_inputs_are_refused(client):
    acc = client.post("/api/accounts", json={"name": "Courant", "type": "courant"}).json()["id"]
    raw = {"content-type": "application/json"}
    assert client.post("/api/transactions", content=f'{{"account_id":{acc},"date":"2026-11-01","label":"x","amount":1e999}}',
                       headers=raw).status_code == 422
    assert client.post("/api/transactions", json={"account_id": acc, "date": "2026-11-01", "label": "x" * 301,
                                                  "amount": 1}).status_code == 422
    assert client.get("/api/overview", params={"month": "zzz"}).status_code == 422
    assert client.get("/api/transactions", params={"month": "%"}).status_code == 422
    assert client.get("/api/transactions", params={"q": "x" * 201}).status_code == 422
    assert client.put("/api/settings", json={"objectif_epargne": "beaucoup"}).status_code == 400
    assert client.put("/api/settings", json={"prenom": "x" * 41}).status_code == 400
    assert client.put("/api/settings", json={"allocation_cible": {"inconnu": 50}}).status_code == 400
    assert client.put("/api/budgets", json={"courses": -5}).status_code == 422
    assert client.put("/api/settings", content=b"[" * 50000 + b"]" * 50000, headers=raw).status_code in (400, 422)
    assert client.put("/api/settings", json={"prenom": "Alex", "objectif_epargne": 25}).status_code == 200


def test_restored_settings_are_validated(client):
    backup = client.get("/api/export").json()
    backup["tables"]["settings"] = [{"key": "prenom", "value": '"' + "x" * 5000 + '"'},
                                    {"key": "objectif_epargne", "value": '"cent"'},
                                    {"key": "rendement_annuel", "value": "4.5"}]
    assert client.post("/api/restore", json=backup).status_code == 200
    s = client.get("/api/settings").json()
    assert s["prenom"] == "" and s["objectif_epargne"] == 20 and s["rendement_annuel"] == 4.5


# --------------------------------------------------------------------------- moindre privilège, en-têtes, hôtes
def test_reading_pages_use_a_read_only_connection(home):
    con = db.connect()
    con.close()
    ro = db.connect_readonly()
    with pytest.raises(Exception, match="readonly|read-only|query_only"):
        ro.execute("DELETE FROM transactions")


def test_hardened_headers_and_hosts(anon):
    r = anon.get("/")
    csp = r.headers["content-security-policy"]
    assert "style-src 'self';" in csp and "style-src-attr 'unsafe-inline'" in csp and "style-src-elem 'self'" in csp
    assert r.headers["cross-origin-embedder-policy"] == "require-corp"
    assert anon.get("/api/health", headers={"host": "penguin.linux.test:8502"}).status_code == 400
    same_site = anon.post("/api/verrou/pin", json={"pin": "590271"}, headers={"sec-fetch-site": "same-site"})
    assert same_site.status_code == 403


def test_registration_errors_do_not_leak_internals(client):
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    bad = SoftKey().register(opts, origin="http://localhost:9999")
    r = client.post("/api/verrou/biometrie/inscription", json={"credential": bad})
    assert r.status_code == 400 and "origin" not in r.json()["detail"].lower()
