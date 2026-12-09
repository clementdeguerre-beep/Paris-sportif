"""Connexion Enable Banking, contre une fausse API (aucun appel réseau)."""
import json
from datetime import date

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import TODAY, fixture_bytes, unlock
from patrimoine import store
from patrimoine.importers import csvbank
from patrimoine.sync import enablebanking as eb

IBAN = "FR7620041000011234567890123"
APP = "11111111-2222-4333-8444-555555555555"


@pytest.fixture(scope="module")
def keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return pem, public


class FakeBank:
    """Répond comme l'API Enable Banking et garde la trace des requêtes."""

    def __init__(self):
        self.requests = []
        self.pages = {
            None: {"transactions": [
                {"entry_reference": "R1", "status": "BOOK", "credit_debit_indicator": "DBIT",
                 "transaction_amount": {"amount": "23.45", "currency": "EUR"}, "booking_date": "2026-11-27",
                 "transaction_date": "2026-11-26", "remittance_information": ["CARTE X1234 26/11 MONOPRIX"]},
                {"entry_reference": "R2", "status": "PDNG", "credit_debit_indicator": "DBIT",
                 "transaction_amount": {"amount": "9.99", "currency": "EUR"}, "booking_date": "2026-11-28",
                 "remittance_information": ["CB NETFLIX.COM"]},
            ], "continuation_key": "page2"},
            "page2": {"transactions": [
                {"status": "BOOK", "credit_debit_indicator": "CRDT",
                 "transaction_amount": {"amount": "3514.00", "currency": "EUR"}, "booking_date": "2026-11-25",
                 "debtor": {"name": "ACME SAS"}, "remittance_information": ["VIR SEPA SALAIRE NOVEMBRE"]},
                {"entry_reference": "R4", "status": "BOOK", "credit_debit_indicator": "DBIT",
                 "transaction_amount": {"amount": "15.00", "currency": "USD"}, "booking_date": "2026-11-24",
                 "remittance_information": ["AMAZON US"]},
            ], "continuation_key": None},
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, dict(request.url.params), body,
                              request.headers.get("authorization")))
        path = request.url.path
        if path == "/application":
            return httpx.Response(200, json={"name": "Patrimoine perso", "environment": "PRODUCTION", "active": True})
        if path == "/aspsps":
            return httpx.Response(200, json={"aspsps": [
                {"name": "La Banque Postale", "country": "FR", "psu_types": ["personal", "business"],
                 "maximum_consent_validity": 15552000},
                {"name": "Revolut", "country": "FR", "psu_types": ["personal"]},
                {"name": "Banque Pro", "country": "FR", "psu_types": ["BUSINESS"]}]})
        if path == "/auth":
            return httpx.Response(200, json={"url": "https://banque.example/autoriser?id=42", "authorization_id": "a1"})
        if path == "/sessions" and request.method == "POST":
            if body["code"] == "mauvais":
                return httpx.Response(422, json={"message": "Code expiré"})
            return httpx.Response(200, json={
                "session_id": "s1", "access": {"valid_until": "2027-05-27T12:00:00+00:00"},
                "aspsp": {"name": "La Banque Postale", "country": "FR"},
                "accounts": [{"uid": "u1", "account_id": {"iban": IBAN}, "name": "CCP M. Dupont",
                              "currency": "EUR", "cash_account_type": "CACC"}]})
        if path.startswith("/sessions/") and request.method == "DELETE":
            return httpx.Response(200, json={})
        if path == "/accounts/u1/balances":
            return httpx.Response(200, json={"balances": [
                {"balance_amount": {"amount": "1200.00", "currency": "EUR"}, "balance_type": "CLBD",
                 "reference_date": "2026-11-27"},
                {"balance_amount": {"amount": "1234.56", "currency": "EUR"}, "balance_type": "ITBD"}]})
        if path == "/accounts/u1/transactions":
            return httpx.Response(200, json=self.pages[request.url.params.get("continuation_key")])
        return httpx.Response(404, json={"message": "inconnu"})


@pytest.fixture
def fake():
    return FakeBank()


@pytest.fixture
def client(keypair, fake):
    return eb.Client(APP, keypair[0], http=httpx.Client(transport=httpx.MockTransport(fake)))


def test_jwt_claims(client, keypair):
    token = client.token()
    assert jwt.get_unverified_header(token)["kid"] == APP
    claims = jwt.decode(token, keypair[1], algorithms=["RS256"], audience="api.enablebanking.com")
    assert claims["iss"] == "enablebanking.com" and claims["exp"] - claims["iat"] == 3600


def test_credentials_are_private(con, keypair):
    with pytest.raises(eb.BankError, match="clé privée"):
        eb.save_credentials(con, APP, "pas une clé", "")
    eb.save_credentials(con, APP, keypair[0], "")
    assert eb.configured(con)
    # la clé est dans le coffre (chiffrée sur le disque), jamais dans un fichier en clair ni dans une sauvegarde
    from patrimoine import coffre, store
    assert not eb.key_path().exists()
    coffre.persist()
    assert b"PRIVATE KEY" not in coffre.path().read_bytes()
    assert "PRIVATE KEY" not in json.dumps(store.export_all(con))
    assert eb.redirect_url(con).startswith("http://localhost:8502/")
    assert "PRIVATE KEY" not in json.dumps(eb.overview(con))
    eb.forget_credentials(con)
    assert not eb.configured(con) and not eb.key_path().exists()
    assert con.execute("SELECT COUNT(*) FROM bank_secret").fetchone()[0] == 0


def test_full_flow(con, client, fake):
    url = eb.start(con, client, "La Banque Postale", "FR", max_validity_s=15552000)
    assert url.startswith("https://banque.example/")
    auth = next(r for r in fake.requests if r[1] == "/auth")[3]
    assert auth["aspsp"] == {"name": "La Banque Postale", "country": "FR"} and auth["psu_type"] == "personal"
    assert auth["redirect_url"] == eb.default_redirect() and auth["access"]["valid_until"]
    state = con.execute("SELECT state FROM bank_links").fetchone()[0]

    with pytest.raises(eb.BankError, match="inconnue"):
        eb.complete(con, client, "code", "faux-etat")
    link_id = eb.complete(con, client, "code-ok", state)
    view = eb.overview(con)["links"][0]
    assert view["status"] == "actif" and view["accounts"][0]["iban_masked"] == "FR76 •••• 0123"

    eb.map_accounts(con, [{"uid": "u1", "account_id": "new", "name": "La Banque Postale"}])
    result = eb.sync(con, client, today=TODAY)
    assert result["errors"] == [] and result["added"] == 2          # en attente et dollars écartés
    rows = con.execute("SELECT date, amount_cents, category, label FROM transactions ORDER BY date").fetchall()
    assert [(r["date"], r["amount_cents"], r["category"]) for r in rows] == [
        ("2026-11-25", 351400, "salaire"), ("2026-11-26", -2345, "courses")]
    acc = store.list_accounts(con)[0]
    assert acc["name"] == "La Banque Postale" and acc["balance_cents"] == 123456   # solde ITBD préféré
    assert ("GET", "/accounts/u1/transactions", {"date_from": "2025-11-29", "continuation_key": "page2"}, None) in \
        [r[:4] for r in fake.requests]

    again = eb.sync(con, client, today=TODAY)                        # rien en double
    assert again["added"] == 0
    assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 2
    assert con.execute("SELECT last_sync FROM bank_links WHERE id = ?", (link_id,)).fetchone()[0]


def test_reconnect_keeps_account_mapping(con, client):
    eb.start(con, client, "La Banque Postale", "FR")
    state = con.execute("SELECT state FROM bank_links").fetchone()[0]
    link_id = eb.complete(con, client, "code-ok", state)
    eb.map_accounts(con, [{"uid": "u1", "account_id": "new"}])
    account_id = con.execute("SELECT account_id FROM bank_accounts").fetchone()[0]
    eb.start(con, client, "La Banque Postale", "FR", link_id=link_id)
    state = con.execute("SELECT state FROM bank_links WHERE id = ?", (link_id,)).fetchone()[0]
    eb.complete(con, client, "code-ok", state)
    assert con.execute("SELECT account_id FROM bank_accounts").fetchone()[0] == account_id


def test_csv_history_is_not_duplicated(con, client):
    acc = store.create_account(con, "CCP", "La Banque Postale", "courant", None, on=TODAY)
    rows = csvbank.parse(fixture_bytes("banque_postale.csv")).rows        # Monoprix 27/11, salaire 26/11…
    store.import_rows(con, acc, rows)
    eb.start(con, client, "La Banque Postale", "FR")
    state = con.execute("SELECT state FROM bank_links").fetchone()[0]
    eb.complete(con, client, "code-ok", state)
    eb.map_accounts(con, [{"uid": "u1", "account_id": acc}])
    result = eb.sync(con, client, today=TODAY)
    # les deux opérations de la banque existent déjà dans le relevé (mêmes montants, dates proches)
    assert result["added"] == 0
    assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 3


def test_errors_are_explained(con, client):
    eb.start(con, client, "La Banque Postale", "FR")
    state = con.execute("SELECT state FROM bank_links").fetchone()[0]
    with pytest.raises(eb.BankError, match="422.*Code expiré"):
        eb.complete(con, client, "mauvais", state)
    # adresse collée : le refus de la banque est expliqué pour une demande en cours, par un message fixe (le texte
    # libre de l'adresse n'est jamais repris : un tiers qui aurait vu l'adresse pourrait le choisir)
    with pytest.raises(eb.BankError) as refused:
        eb.finish_pasted(con, f"http://localhost:8502/api/banques/retour?error=access_denied&"
                              f"error_description=Annul%C3%A9+par+le+client&state={state}", client)
    assert str(refused.value) == eb.REFUSALS["access_denied"] and "Annulé" not in str(refused.value)
    with pytest.raises(eb.BankError) as refused:
        eb.finish(con, "", state, "invalid_scope", "Appelez le 01 23 45 67 89")
    assert "invalid_scope" in str(refused.value) and "Appelez" not in str(refused.value)
    with pytest.raises(eb.BankError) as refused:
        eb.finish(con, "", state, "Appelez le 01 23 45 67 89 <b>", "")
    assert "Appelez" not in str(refused.value) and "«" not in str(refused.value)
    # …mais un texte arrivé avec un « state » inconnu n'est jamais repris (n'importe qui fabrique ces adresses)
    with pytest.raises(eb.BankError) as refused:
        eb.finish_pasted(con, "http://localhost:8502/api/banques/retour?error=x&error_description=Appelez+le+01&state=x",
                         client)
    assert "Appelez" not in str(refused.value) and str(refused.value) == eb.UNKNOWN_RETURN
    with pytest.raises(eb.BankError, match="code d'autorisation"):
        eb.finish_pasted(con, "https://localhost:8502/une/autre/page", client)


def test_transaction_mapping():
    row = eb.to_row({"status": "BOOK", "credit_debit_indicator": "DBIT", "booking_date": "2026-11-02",
                     "transaction_amount": {"amount": "12.30", "currency": "EUR"}, "creditor": {"name": "SNCF"}})
    assert row.amount_cents == -1230 and row.label == "SNCF" and row.key == "eb:2026-11-02|-1230"
    assert eb.to_row({"status": "PDNG", "transaction_amount": {"amount": "1"}, "booking_date": "2026-11-02"}) is None
    assert eb.pick_balance([{"balance_type": "CLBD", "balance_amount": {"amount": "-5.5"},
                             "reference_date": "2026-11-27"}], date(2026, 11, 29)) == (-550, date(2026, 11, 27))


def test_api_endpoints(monkeypatch, keypair, fake, home):
    from fastapi.testclient import TestClient
    from patrimoine.web.api import app
    original = eb.client_for
    monkeypatch.setattr(eb, "client_for",
                        lambda con, http=None: original(con, http=httpx.Client(transport=httpx.MockTransport(fake))))
    with TestClient(app, base_url="http://localhost:8502") as c:
        unlock(c)
        assert c.get("/api/banques").json()["configured"] is False
        r = c.post("/api/banques/config", json={"app_id": APP, "private_key": keypair[0]}).json()
        assert r["ok"] and r["application"]["name"] == "Patrimoine perso"
        banks = c.get("/api/banques/aspsps", params={"country": "fr"}).json()
        assert [b["name"] for b in banks] == ["Banque Pro", "La Banque Postale", "Revolut"]
        assert [b["personal"] for b in banks] == [False, True, True]       # types en majuscules acceptés
        url = c.post("/api/banques/connexion", json={"name": "Revolut", "country": "FR"}).json()["url"]
        assert url.startswith("https://banque.example/")
        bad = c.get("/api/banques/retour", params={"code": "x", "state": "inconnu"}, follow_redirects=False)
        assert bad.status_code == 303 and bad.headers["location"] == "/#/comptes?retour=inconnu"
        from patrimoine import db
        state = db.connect().execute("SELECT state FROM bank_links").fetchone()[0]
        ok = c.get("/api/banques/retour", params={"code": "code-ok", "state": state}, follow_redirects=False)
        assert ok.status_code == 303 and ok.headers["location"].startswith("/#/comptes?retour=")
        key = ok.headers["location"].rsplit("=", 1)[1]
        link_id = c.get(f"/api/banques/retour/{key}").json()["link_id"]            # lu une seule fois
        assert c.get(f"/api/banques/retour/{key}").status_code == 404
        sync = c.post("/api/banques/comptes", json={"link_id": link_id,
                                                    "accounts": [{"uid": "u1", "account_id": "new"}]}).json()
        assert sync["added"] == 2
        assert c.post("/api/banques/synchroniser", json={}).json()["added"] == 0
        assert c.delete(f"/api/banques/liens/{link_id}").json()["ok"]
        assert c.get("/api/banques").json()["links"] == []


def test_application_checks():
    ok = {"name": "Patrimoine", "active": True, "redirect_urls": [eb.default_redirect()]}
    assert eb.check_application(ok, eb.default_redirect()) == []
    inactive = eb.check_application({"active": False}, eb.default_redirect())
    assert len(inactive) == 1 and "Activate by linking accounts" in inactive[0]
    other = eb.check_application({"active": True, "redirect_urls": ["https://localhost:8502/api/banques/retour"]},
                                 eb.default_redirect())
    assert len(other) == 1 and "https://localhost:8502" in other[0]


def test_wipe_and_demo_clear_keep_bank_config(monkeypatch, keypair, fake, home):
    from fastapi.testclient import TestClient
    from patrimoine.web.api import app
    original = eb.client_for
    monkeypatch.setattr(eb, "client_for",
                        lambda con, http=None: original(con, http=httpx.Client(transport=httpx.MockTransport(fake))))
    with TestClient(app, base_url="http://localhost:8502") as c:
        unlock(c)
        c.put("/api/settings", json={"prenom": "Alex"})
        assert c.post("/api/banques/config", json={"app_id": APP, "private_key": keypair[0]}).json()["ok"]
        c.post("/api/demo", json={})
        meta = c.get("/api/meta").json()
        assert meta["origin"] == {"demo": True, "real": False} and meta["bank"]["configured"] is True
        assert c.post("/api/demo/effacer").json()["ok"]
        meta = c.get("/api/meta").json()
        assert meta["counts"]["accounts"] == 0 and meta["settings"]["prenom"] == "Alex"
        assert meta["bank"]["configured"] is True                     # la connexion reste configurée
        c.post("/api/demo", json={})
        c.post("/api/accounts", json={"name": "Vrai compte", "type": "courant", "balance": 10})
        c.post("/api/import/commit", json={"filename": "b.csv", "content": __import__("base64").b64encode(
            fixture_bytes("boursorama.csv")).decode(), "new_account": {"name": "Bourso"}})
        assert c.post("/api/demo/effacer").status_code == 400         # des données réelles existent
        assert c.post("/api/wipe", json={"confirm": "EFFACER"}).json()["ok"]
        assert c.get("/api/meta").json()["bank"]["configured"] is True


def test_https_redirect_declared_is_adopted(con, keypair):
    eb.save_credentials(con, APP, keypair[0], "")
    assert eb.overview(con)["auto_return"] is True
    adopted = eb.adopt_redirect(con, {"redirect_urls": ["https://localhost:8502/api/banques/retour"]})
    assert adopted == "https://localhost:8502/api/banques/retour"
    assert eb.redirect_url(con) == adopted
    assert eb.overview(con)["auto_return"] is False                 # la banque ne peut pas revenir seule : on colle
    assert eb.check_application({"active": True, "redirect_urls": [adopted]}, eb.redirect_url(con)) == []
    assert eb.adopt_redirect(con, {"redirect_urls": ["https://exemple.fr/autre"]}) is None


def test_unknown_application_is_explained(keypair):
    def handler(request):
        return httpx.Response(403, json={"message": "Application does not exist"})
    c = eb.Client("mauvais-id", keypair[0], http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(eb.BankError, match="ne connaît pas l'application « mauvais-id »"):
        c.aspsps("FR")



def test_app_id_must_look_like_an_application(con, keypair):
    with pytest.raises(eb.BankError, match="clemenccy6.*n'est pas un identifiant"):
        eb.save_credentials(con, "clemenccy6", keypair[0], "")
    assert not eb.configured(con)


def test_bank_refusing_long_history_gets_shorter_period(con, keypair):
    """La Banque Postale : « Wrong transactions period requested » au-delà d'environ 90 jours."""
    calls = []

    def handler(request):
        p = request.url.path
        if p == "/accounts/lbp/balances":
            return httpx.Response(200, json={"balances": [{"balance_type": "CLBD", "balance_amount": {"amount": "845.10"}}]})
        if p == "/accounts/lbp/transactions":
            q = dict(request.url.params)
            calls.append(q)
            start = date.fromisoformat(q["date_from"])
            if (TODAY - start).days > 90 or "date_to" not in q:
                return httpx.Response(422, json={"message": "Wrong transactions period requested"})
            return httpx.Response(200, json={"transactions": [
                {"entry_reference": "L1", "status": "BOOK", "credit_debit_indicator": "DBIT", "booking_date": "2026-11-20",
                 "transaction_amount": {"amount": "41.00", "currency": "EUR"}, "remittance_information": ["CB LIDL"]}]})
        return httpx.Response(404, json={"message": "?"})

    c = eb.Client(APP, keypair[0], http=httpx.Client(transport=httpx.MockTransport(handler)))
    acc = store.create_account(con, "CCP", "La Banque Postale", "courant", None, on=TODAY)
    con.execute("INSERT INTO bank_links(id, aspsp_name, aspsp_country, session_id, status, created_at) "
                "VALUES (1, 'La Banque Postale', 'FR', 's', 'erreur', '2026-11-29')")
    con.execute("INSERT INTO bank_accounts(uid, link_id, account_id, name, created_at) VALUES ('lbp', 1, ?, 'CCP', '2026-11-29')",
                (acc,))
    con.commit()
    result = eb.sync(con, c, today=TODAY)
    assert result["errors"] == [] and result["added"] == 1
    assert [len(q) for q in calls] == [1, 2, 2, 2]            # sans fin, avec fin, 180 jours, 89 jours
    assert calls[-1]["date_from"] == "2026-09-01"
    assert store.get_account(con, acc)["balance_cents"] == 84510
    assert con.execute("SELECT status FROM bank_links").fetchone()[0] == "actif"


def test_balance_is_kept_when_history_fails(con, keypair):
    def handler(request):
        if request.url.path.endswith("/balances"):
            return httpx.Response(200, json={"balances": [{"balance_type": "ITBD", "balance_amount": {"amount": "12.00"}}]})
        return httpx.Response(422, json={"message": "Wrong transactions period requested"})
    c = eb.Client(APP, keypair[0], http=httpx.Client(transport=httpx.MockTransport(handler)))
    acc = store.create_account(con, "CCP", "", "courant", None, on=TODAY)
    con.execute("INSERT INTO bank_links(id, aspsp_name, aspsp_country, session_id, status, created_at) "
                "VALUES (1, 'Banque', 'FR', 's', 'actif', '2026-11-29')")
    con.execute("INSERT INTO bank_accounts(uid, link_id, account_id, name, created_at) VALUES ('x', 1, ?, 'CCP', '2026-11-29')",
                (acc,))
    con.commit()
    result = eb.sync(con, c, today=TODAY)
    assert result["errors"] and "toutes les périodes" in result["errors"][0]["error"]
    assert store.get_account(con, acc)["balance_cents"] == 1200 and store.get_account(con, acc)["balance_known"] == 1


def test_absurd_bank_amounts_are_set_aside():
    """Données d'un tiers : « 1e400 », « NaN », 17 chiffres… faisaient planter toute la synchronisation."""
    for amount in ("1e400", "NaN", "Infinity", "-Infinity", "99999999999999999", "1e15", "0x10", "1_000", "", None):
        t = {"status": "BOOK", "credit_debit_indicator": "DBIT", "booking_date": "2026-11-02",
             "transaction_amount": {"amount": amount, "currency": "EUR"}, "remittance_information": ["X"]}
        assert eb.to_row(t) is None, amount
        assert eb.pick_balance([{"balance_type": "ITBD", "balance_amount": {"amount": amount}}], TODAY) is None, amount
    ok = eb.to_row({"status": "BOOK", "credit_debit_indicator": "DBIT", "booking_date": "2026-11-02",
                    "transaction_amount": {"amount": "1234567.89", "currency": "EUR"}, "remittance_information": ["X"]})
    assert ok.amount_cents == -123456789
    assert eb.bank_amount("12,5") == 12.5 and eb.bank_amount("+3.10") == 3.1


def test_unexpected_bank_answer_does_not_break_the_sync(con, client, monkeypatch):
    eb.start(con, client, "La Banque Postale", "FR")
    state = con.execute("SELECT state FROM bank_links").fetchone()[0]
    eb.complete(con, client, "code-ok", state)
    eb.map_accounts(con, [{"uid": "u1", "account_id": "new"}])
    monkeypatch.setattr(eb, "sync_account", lambda *args: 1 / 0)
    result = eb.sync(con, client, today=TODAY)                     # pas d'exception : la banque passe en erreur
    assert result["added"] == 0 and "inattendue" in result["errors"][0]["error"]
    link = con.execute("SELECT status, last_error FROM bank_links").fetchone()
    assert link["status"] == "erreur" and "ZeroDivision" not in link["last_error"]
