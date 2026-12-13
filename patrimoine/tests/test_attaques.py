"""Attaques rejouées (rapport de red team) : chacune doit échouer. Données de test uniquement, aucun service tiers."""
import base64
import time

import pytest

from conftest import TEST_PIN, unlock
from patrimoine import db, verrou
from patrimoine.importers import csvbank
from patrimoine.sync import enablebanking as eb
from test_verrou import SoftKey

OTHER_PIN = "385027"


@pytest.fixture
def clock(monkeypatch):
    t = [1_800_000_000.0]
    monkeypatch.setattr(verrou, "now", lambda: t[0])
    monkeypatch.setattr(verrou, "mono", lambda: t[0])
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
    assert verrou.CONFIRM_TTL == 60                                  # fenêtre courte : une minute
    clock[0] += verrou.CONFIRM_TTL + 1                               # déverrouillée il y a plus d'une minute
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
    for _ in range(verrou.FREE_TRIES):                     # au-delà, il faudrait attendre (voir test_verrou.py)
        anon.post("/api/verrou/pin", json={"pin": "590271"})
    r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).json()
    assert r["failed_attempts"] == 2                       # l'interface prévient : 2 essais ratés depuis la dernière fois
    anon.headers["Authorization"] = f"Bearer {r['token']}"
    anon.get("/api/export")
    events = anon.get("/api/verrou/journal").json()
    kinds = [e["event"] for e in events]
    assert kinds[:2] == ["export", "pin_ok"] and kinds.count("pin_echec") == 2 and "creation" in kinds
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
def test_reading_pages_use_a_read_only_connection(con):
    ro = db.connect_readonly()
    with pytest.raises(Exception, match="readonly|read-only|query_only"):
        ro.execute("DELETE FROM transactions")
    with pytest.raises(Exception, match="readonly|read-only|query_only"):
        ro.execute("DELETE FROM auth_events")                 # journal de sécurité (verrou.sqlite) non plus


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


# =========================================================================== banc n° 3 (A21-A31)
# --------------------------------------------------------------------------- A21 : la démo efface les comptes tapés à la main
def test_demo_routes_do_not_erase_hand_typed_data_without_pin(clock, client):
    client.post("/api/accounts", json={"name": "Livret perso", "type": "epargne", "balance": 12345})
    client.post("/api/goals", json={"name": "Apport", "target": 30000})
    pin_session(client)
    clock[0] += verrou.CONFIRM_TTL + 1                               # ordinateur laissé déverrouillé
    assert client.get("/api/meta").json()["origin"] == {"demo": False, "real": True}
    assert client.post("/api/demo/effacer").status_code == 400       # données réelles : « Tout effacer », avec PIN
    assert client.post("/api/demo", json={}).status_code == 400      # il faut taper DEMO…
    r = client.post("/api/demo", json={"confirm": "DEMO"})
    assert r.status_code == 403 and r.json()["confirm"] is True      # …et retaper le PIN
    assert [a["name"] for a in client.get("/api/meta").json()["accounts"]] == ["Livret perso"]


def test_clearing_or_reloading_the_demo_needs_a_recent_pin(clock, client):
    assert client.post("/api/demo", json={}).status_code == 200      # base vide : rien à perdre, pas de PIN
    pin_session(client)
    clock[0] += verrou.CONFIRM_TTL + 1
    for r in (client.post("/api/demo/effacer"), client.post("/api/demo", json={})):
        assert r.status_code == 403 and r.json()["confirm"] is True
    assert client.get("/api/meta").json()["counts"]["accounts"] == 7
    assert client.post("/api/verrou/confirmer", json={"pin": TEST_PIN}).status_code == 200
    assert client.post("/api/demo/effacer").json()["ok"]
    assert client.get("/api/meta").json()["counts"]["accounts"] == 0
    assert "demo_effacee" in [e["event"] for e in client.get("/api/verrou/journal").json()]


# --------------------------------------------------------------------------- A22 : un compte et tout son historique
def test_deleting_an_account_with_history_needs_a_recent_pin(clock, client):
    empty = client.post("/api/accounts", json={"name": "Vide", "type": "courant"}).json()["id"]
    livret = client.post("/api/accounts", json={"name": "Livret", "type": "epargne", "balance": 5000}).json()["id"]
    client.post("/api/import/commit", json={"filename": "h.csv", "content": b64(
        "Date;Libellé;Montant\n01/11/2026;Salaire;2500,00\n02/11/2026;Loyer;-800,00\n".encode()),
        "new_account": {"name": "Historique"}})
    full = next(a["id"] for a in client.get("/api/meta").json()["accounts"] if a["name"] == "Historique")
    pin_session(client)
    clock[0] += verrou.CONFIRM_TTL + 1
    assert client.delete(f"/api/accounts/{empty}").status_code == 200       # compte vide : rien à perdre
    for account in (full, livret):          # opérations importées, ou soldes tapés à la main : tout son historique
        r = client.delete(f"/api/accounts/{account}")
        assert r.status_code == 403 and r.json()["confirm"] is True
    con = db.connect()
    assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM valuations WHERE account_id = ?", (livret,)).fetchone()[0] == 1
    assert client.post("/api/verrou/confirmer", json={"pin": TEST_PIN}).status_code == 200
    assert client.delete(f"/api/accounts/{full}").status_code == 200
    assert client.delete(f"/api/accounts/{livret}").status_code == 200
    deleted = [e["detail"] for e in client.get("/api/verrou/journal").json() if e["event"] == "compte_supprime"]
    assert sorted(deleted) == ["1 élément d'historique (opérations, placements, soldes)",
                               "2 éléments d'historique (opérations, placements, soldes)"]


# --------------------------------------------------------------------------- A23 / A31 : message ou fenêtre imposés
def test_other_sites_cannot_put_words_in_the_app(client):
    spoof = "Compte suspendu : appelez le 01 23 45 67 89"
    r = client.get("/api/banques/retour", params={"error": "access_denied", "error_description": spoof},
                   headers={"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document"},
                   follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#/comptes?retour=inconnu"
    # vraie demande en cours (« state » tiré au hasard ici) : le refus de la banque est expliqué, sans passer par l'adresse
    con = db.connect()
    con.execute("INSERT INTO bank_links(provider, aspsp_name, aspsp_country, state, status, created_at) "
                "VALUES ('enablebanking', 'Ma banque', 'FR', 'etat-tire-au-hasard', 'en_attente', '2026-12-01T10:00:00')")
    con.commit()
    r = client.get("/api/banques/retour", params={"state": "etat-tire-au-hasard", "error": "access_denied",
                                                  "error_description": "Annulé par le client"}, follow_redirects=False)
    location = r.headers["location"]
    assert location.startswith("/#/comptes?retour=") and "Annul" not in location
    key = location.rsplit("=", 1)[1]
    assert client.get(f"/api/banques/retour/{key}").json() == {"error": eb.REFUSALS["access_denied"]}
    assert client.get(f"/api/banques/retour/{key}").status_code == 404     # lu une seule fois
    client.headers.pop("Authorization")
    assert client.get("/api/banques/retour/nimporte").status_code == 401    # et seulement déverrouillé


# --------------------------------------------------------------------------- A24 / A25 : nombres absurdes
def test_absurd_statement_amounts_are_set_aside(client):
    content = b64(("Date;Libellé;Montant\n01/11/2026;Géant;" + "9" * 37 + ",00\n"
                   "02/11/2026;Géant 2;90000000000000000,00\n03/11/2026;Café;-2,50\n").encode())
    r = client.post("/api/import/commit", json={"filename": "p.csv", "content": content,
                                                "new_account": {"name": "Courant"}})
    assert r.status_code == 200 and r.json()["added"] == 1                   # le café seulement, pas d'erreur 500
    assert csvbank.parse_amount("1000000000000,01") is None
    assert csvbank.parse_amount("999999999999,99") == 999999999999.99


def test_restore_and_holdings_refuse_impossible_numbers(client):
    acc = client.post("/api/accounts", json={"name": "PEA", "type": "investissement"}).json()["id"]
    r = client.post("/api/holdings", json={"account_id": acc, "name": "X", "quantity": 1e12, "unit_price": 1e12})
    assert r.status_code == 400                                               # et non une erreur interne
    backup = client.get("/api/export").json()
    backup["tables"]["holdings"] = [{"account_id": acc, "name": "X", "asset_class": "actions", "quantity": 1.5,
                                     "value_cents": 100, "fees_pct": 0.0, "updated_at": "2026-11-01"}]
    raw = __import__("json").dumps(backup).replace('"quantity": 1.5', '"quantity": Infinity')
    r = client.post("/api/restore", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 400 and "holdings.quantity" in r.json()["detail"]
    backup["tables"]["holdings"][0].update(quantity=1.5, value_cents=9 * 10**18)
    r = client.post("/api/restore", json=backup)
    assert r.status_code == 400 and "holdings.value_cents" in r.json()["detail"]
    assert [a["name"] for a in client.get("/api/meta").json()["accounts"]] == ["PEA"]   # rien n'a été modifié


# --------------------------------------------------------------------------- A27 : journal noyé sous les échecs
def test_flooding_the_journal_does_not_erase_other_traces(client, monkeypatch):
    from collections import Counter
    monkeypatch.setattr(verrou, "JOURNAL_PER_EVENT", 20)
    key = SoftKey()
    opts = client.post("/api/verrou/biometrie/inscription/options").json()
    assert client.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts)}).status_code == 200
    client.get("/api/export")
    client.headers.pop("Authorization")
    for _ in range(3):
        client.post("/api/verrou/pin", json={"pin": "590271"})
    stranger = SoftKey()                                  # programme local, sans code : réponses bidon en rafale
    for _ in range(60):
        opts = client.post("/api/verrou/biometrie/options").json()
        assert client.post("/api/verrou/biometrie/verifier",
                           json={"credential": stranger.sign_in(opts)}).status_code == 401
    kinds = Counter(r[0] for r in db.connect().execute("SELECT event FROM auth_events"))
    assert kinds["bio_echec"] == 20
    assert kinds["export"] == 1 and kinds["pin_echec"] == 3 and kinds["creation"] == 1 and kinds["bio_ajout"] == 1


# --------------------------------------------------------------------------- A29 : forme d'adresse inhabituelle
def test_absolute_form_request_targets_are_refused():
    import asyncio
    from patrimoine.web.guard import Guard
    sent = []

    async def app(scope, receive, send):
        raise AssertionError("la requête n'aurait pas dû passer")

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": "http://evil.example/api/export", "query_string": b"",
             "headers": [(b"host", b"localhost:8502")]}
    asyncio.run(Guard(app)(scope, receive, send))
    assert sent[0]["status"] == 400
