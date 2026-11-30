import base64

from conftest import fixture_bytes


def b64(name):
    return base64.b64encode(fixture_bytes(name)).decode()


def test_index_and_health(client):
    r = client.get("/")
    assert r.status_code == 200 and "Patrimoine" in r.text and "__VERSION__" not in r.text
    assert "/static/icone.svg?v=" in r.text                 # icône d'onglet versionnée (pas d'ancienne icône en cache)
    assert client.get("/static/icone.svg").headers["content-type"].startswith("image/svg")
    assert client.get("/static/logo-cairn.png").headers["content-type"] == "image/png"
    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/fonts/inter.woff2").status_code == 200


def test_empty_state(client):
    ov = client.get("/api/overview").json()
    assert ov["empty"] is True
    assert client.get("/api/meta").json()["counts"]["transactions"] == 0


def test_import_flow(client):
    prev = client.post("/api/import/preview", json={"filename": "releve.csv", "content": b64("credit_agricole.csv")}).json()
    assert prev["institution"] == "Crédit Agricole" and prev["count"] == 3
    assert prev["balance"] == 1234.56 and prev["new"] is None
    assert {s["category"] for s in prev["sample"]} >= {"courses", "salaire", "factures"}
    done = client.post("/api/import/commit", json={
        "filename": "releve.csv", "content": b64("credit_agricole.csv"),
        "new_account": {"name": "Compte CA", "institution": "Crédit Agricole", "type": "courant"}}).json()
    assert done["added"] == 3
    # même fichier sur le même compte : tout est déjà présent
    prev2 = client.post("/api/import/preview", json={"filename": "releve.csv", "content": b64("credit_agricole.csv"),
                                                      "account_id": done["account_id"]}).json()
    assert prev2["new"] == 0 and prev2["duplicates"] == 3
    accounts = client.get("/api/accounts").json()["accounts"]
    assert accounts[0]["name"] == "Compte CA" and accounts[0]["value"] == 1234.56


def test_bad_upload_is_explained(client):
    r = client.post("/api/import/preview", json={"filename": "x.xlsx", "content": base64.b64encode(b"PK\x03\x04abc").decode()})
    assert r.status_code == 400 and "Excel" in r.json()["detail"]


def test_edit_transaction_and_rule(client):
    client.post("/api/import/commit", json={"filename": "b.csv", "content": b64("boursorama.csv"),
                                            "new_account": {"name": "Bourso", "type": "courant"}})
    txs = client.get("/api/transactions", params={"q": "comptoir"}).json()
    assert txs["total"] == 2
    tx = txs["items"][0]
    r = client.patch(f"/api/transactions/{tx['id']}", json={"category": "loisirs", "note": "Anniversaire"}).json()
    assert r["category"] == "loisirs" and r["category_source"] == "manuel" and r["note"] == "Anniversaire"
    rule = client.post("/api/rules", json={"pattern": "LE COMPTOIR", "category": "restaurants"}).json()
    assert rule["updated"] in (0, 1)
    assert client.get("/api/rules").json()[0]["pattern"] == "LE COMPTOIR"
    assert client.post("/api/rules", json={"pattern": "x", "category": "inconnue"}).status_code == 400


def test_demo_pages_and_backup_roundtrip(client):
    assert client.post("/api/demo", json={}).json()["transactions"] > 500
    for page in ("overview", "spending", "investments", "goals", "accounts", "settings", "rules"):
        assert client.get(f"/api/{page}").status_code == 200, page
    backup = client.get("/api/export")
    assert backup.status_code == 200 and "attachment" in backup.headers["content-disposition"]
    data = backup.json()
    assert client.post("/api/wipe", json={"confirm": "non"}).status_code == 400
    assert client.post("/api/wipe", json={"confirm": "EFFACER"}).json()["ok"]
    assert client.get("/api/overview").json()["empty"] is True
    restored = client.post("/api/restore", json=data).json()["restored"]
    assert restored["transactions"] > 500
    assert client.get("/api/overview").json()["empty"] is False


def test_settings_budgets_holdings_goals(client):
    s = client.put("/api/settings", json={"prenom": "Alex", "objectif_epargne": 30}).json()
    assert s["prenom"] == "Alex" and s["objectif_epargne"] == 30
    assert client.put("/api/settings", json={"inconnu": 1}).status_code == 400
    b = client.put("/api/budgets", json={"courses": 400, "restaurants": None}).json()
    assert b == {"courses": 400.0}
    pea = client.post("/api/accounts", json={"name": "PEA", "type": "investissement"}).json()["id"]
    h = client.post("/api/holdings", json={"account_id": pea, "name": "ETF World", "quantity": 10, "unit_price": 100,
                                           "pru": 80, "fees_pct": 0.2}).json()["id"]
    inv = client.get("/api/investments").json()
    line = inv["holdings"][0]
    assert line["id"] == h and line["value"] == 1000 and line["gain"] == 200
    courant = client.post("/api/accounts", json={"name": "Courant", "type": "courant", "balance": 500}).json()["id"]
    assert client.post("/api/holdings", json={"account_id": courant, "name": "x", "value": 1}).status_code == 400
    g = client.post("/api/goals", json={"name": "Vacances", "target": 2000, "saved": 500, "monthly": 250,
                                        "deadline": "2030-06"}).json()["id"]
    goal = client.get("/api/goals").json()["goals"][0]
    assert goal["id"] == g and goal["months_needed"] == 6
    assert client.post("/api/goals", json={"name": "", "target": 10}).status_code == 400
