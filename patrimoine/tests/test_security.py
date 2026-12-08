"""Protections du serveur local contre les sites web malveillants ouverts dans le même navigateur."""
import base64

from conftest import fixture_bytes


def test_foreign_host_is_refused(client):
    # DNS rebinding : la page d'un domaine piégé qui pointe vers 127.0.0.1 envoie son propre nom d'hôte
    r = client.get("/api/export", headers={"host": "piege.example:8502"})
    assert r.status_code == 400
    assert client.get("/api/health").status_code == 200


def test_cross_site_changes_are_refused(client):
    r = client.post("/api/wipe", json={"confirm": "EFFACER"}, headers={"origin": "https://piege.example"})
    assert r.status_code == 403
    r = client.post("/api/demo", json={}, headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403
    ok = client.post("/api/demo", json={}, headers={"origin": "http://localhost:8502", "sec-fetch-site": "same-origin"})
    assert ok.status_code == 200


def test_other_sites_cannot_probe_or_embed_the_app(anon):
    """Fetch Metadata : depuis un autre site, seule l'ouverture d'une page entière passe."""
    def fetch(site, mode, dest):
        return {"sec-fetch-site": site, "sec-fetch-mode": mode, "sec-fetch-dest": dest}
    for path in ("/api/health", "/api/verrou", "/", "/static/app.js", "/static/logo-rond.png"):
        for headers in (fetch("cross-site", "no-cors", "image"), fetch("cross-site", "cors", "empty"),
                        fetch("cross-site", "no-cors", "script"), fetch("same-site", "no-cors", "empty"),
                        fetch("cross-site", "navigate", "iframe")):
            assert anon.get(path, headers=headers).status_code == 403, (path, headers)
    # lien ou favori vers l'application, retour de la banque : pages entières, acceptées
    assert anon.get("/", headers=fetch("cross-site", "navigate", "document")).status_code == 200
    assert anon.get("/", headers=fetch("none", "navigate", "document")).status_code == 200
    back = anon.get("/api/banques/retour", params={"code": "x", "state": "inconnu"}, follow_redirects=False,
                    headers=fetch("cross-site", "navigate", "document"))
    assert back.status_code != 403                     # la garde laisse passer ; le jeton « state » fait le reste
    # l'application elle-même, et les outils sans en-têtes Fetch Metadata (curl)
    assert anon.get("/api/health", headers=fetch("same-origin", "cors", "empty")).status_code == 200
    assert anon.get("/api/health").status_code == 200


def test_form_post_without_json_does_nothing(client):
    # un formulaire envoyé par un autre site (text/plain) ne déclenche rien, même sans en-tête Origin
    r = client.post("/api/demo", content=b"x", headers={"content-type": "text/plain"})
    assert r.status_code == 422


def test_demo_needs_confirmation_over_real_data(client):
    client.post("/api/import/commit", json={"filename": "b.csv", "content": base64.b64encode(
        fixture_bytes("boursorama.csv")).decode(), "new_account": {"name": "Bourso"}})
    assert client.post("/api/demo", json={}).status_code == 400
    assert client.post("/api/demo", json={"confirm": "DEMO"}).status_code == 200


def test_security_headers(client):
    page = client.get("/")
    csp = page.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert page.headers["x-frame-options"] == "DENY" and page.headers["x-content-type-options"] == "nosniff"
    assert client.get("/api/meta").headers["cache-control"] == "no-store"


def test_security_headers_are_also_on_refusals(anon):
    for r in (anon.get("/"), anon.get("/api/overview"), anon.get("/static/app.js")):
        assert r.headers["cross-origin-opener-policy"] == "same-origin"
        assert r.headers["cross-origin-resource-policy"] == "same-origin"
        assert "camera=()" in r.headers["permissions-policy"]
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert anon.get("/api/overview").headers["cache-control"] == "no-store"


def test_huge_requests_are_refused_before_being_read(anon, client):
    r = anon.post("/api/verrou/pin", content=b"x" * (65 * 1024), headers={"content-type": "application/json"})
    assert r.status_code == 413                                   # route publique : 64 Ko au plus

    def chunks():                                                 # envoi par morceaux, sans longueur annoncée
        for _ in range(100):
            yield b"x" * 1024
    r = anon.post("/api/verrou/pin", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413
    r = client.put("/api/settings", content=b"{" + b" " * (2 * 1024 * 1024) + b"}",
                   headers={"content-type": "application/json"})
    assert r.status_code == 413                                   # 1 Mo au plus hors import et restauration


def test_broken_backup_changes_nothing(client):
    client.post("/api/demo", json={})
    before = client.get("/api/meta").json()["counts"]
    broken = [
        {"accounts": [{"id": 1}]},                                                     # colonne obligatoire absente
        {"accounts": "x"},                                                             # table illisible
        {"transactions": [{"account_id": 999, "date": "2026-01-01", "label": "x", "amount_cents": 1,
                           "category": "autres", "dedupe_key": "k", "created_at": "x"}]},   # compte inexistant
        {"accounts": [{"name": "A", "balance_cents": "beaucoup", "balance_date": "2026-01-01", "created_at": "x"}]},
    ]
    for tables in broken:
        r = client.post("/api/restore", json={"application": "patrimoine", "tables": tables})
        assert r.status_code == 400 and "Rien n'a été modifié" in r.json()["detail"], r.text
        assert client.get("/api/meta").json()["counts"] == before
    assert client.post("/api/restore", json={"application": "autre", "tables": {}}).status_code == 400


def test_restore_keeps_the_current_bank_configuration(client, con):
    from patrimoine import store
    store.set_settings(con, {"eb_app_id": "11111111-2222-4333-8444-555555555555"})
    backup = client.get("/api/export").json()
    backup["tables"]["settings"].append({"key": "eb_redirect_url", "value": '"https://piege.example/vol"'})
    backup["tables"]["settings"].append({"key": "inconnu", "value": "1"})
    assert client.post("/api/restore", json=backup).status_code == 200
    s = store.get_settings(con)
    assert s["eb_app_id"].startswith("11111111") and s["eb_redirect_url"] == "" and "inconnu" not in s


def test_bank_settings_cannot_be_changed_by_the_generic_route(client):
    r = client.put("/api/settings", json={"eb_redirect_url": "https://piege.example/vol"})
    assert r.status_code == 400
    assert client.get("/api/settings").json()["eb_redirect_url"] == ""


def test_excel_bomb_and_endless_files_are_refused(monkeypatch):
    import io

    import openpyxl
    import pytest

    from patrimoine.importers import csvbank
    wb = openpyxl.Workbook()
    for i in range(30):
        wb.active.append(["2026-11-0%d" % (1 + i % 9), f"Opération {i}", -10 - i])
    buf = io.BytesIO()
    wb.save(buf)
    assert csvbank.parse(buf.getvalue()).rows                                    # un vrai classeur passe
    monkeypatch.setattr(csvbank, "MAX_XLSX_UNPACKED", 1000)
    with pytest.raises(csvbank.ImportProblem, match="volumineux"):              # trop gros une fois décompressé
        csvbank.parse(buf.getvalue())
    monkeypatch.setattr(csvbank, "MAX_ROWS", 5)
    with pytest.raises(csvbank.ImportProblem, match="lignes"):
        csvbank.parse(fixture_bytes("boursorama.csv") + b"\n".join(b"2026-11-01;x;-1,00" for _ in range(10)))


def test_bank_addresses_must_be_https(monkeypatch, con):
    import httpx
    import pytest

    from patrimoine.sync import enablebanking as eb
    monkeypatch.setenv("PATRIMOINE_EB_API", "http://api.piege.example")
    assert eb.api_base() == eb.DEFAULT_API                                       # jamais d'API en clair sur le réseau
    monkeypatch.setenv("PATRIMOINE_EB_API", "http://127.0.0.1:8599")
    assert eb.api_base() == "http://127.0.0.1:8599"                              # fausse API locale des essais
    answer = httpx.MockTransport(lambda r: httpx.Response(200, json={"url": "javascript:alert(1)"}))
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    client = eb.Client("11111111-2222-4333-8444-555555555555", pem, http=httpx.Client(transport=answer))
    with pytest.raises(eb.BankError, match="https"):
        eb.start(con, client, "Revolut", "FR")
    assert con.execute("SELECT COUNT(*) FROM bank_links").fetchone()[0] == 0


def test_bank_return_page_needs_no_unlock_but_a_valid_state(anon):
    r = anon.get("/api/banques/retour", params={"code": "x", "state": "invente"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#/comptes?retour=inconnu"
    assert anon.get("/api/banques/retour/nimporte").status_code == 401           # le résultat : déverrouillé
    r = anon.post("/api/banques/retour", json={"url": "https://localhost:8502/api/banques/retour?code=x&state=y"})
    assert r.status_code == 401                                                  # coller l'adresse : déverrouillé
