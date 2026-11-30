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
