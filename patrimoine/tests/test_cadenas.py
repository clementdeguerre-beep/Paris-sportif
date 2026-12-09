"""Cadenas (connexion https://localhost facultative) : certificat, routes, sonde, biométrie en https, et un vrai serveur
qui sert http et https sur le même port (web/aiguillage.py)."""
import datetime as dt
import http.client
import ipaddress
import json
import logging
import socket
import ssl
import stat
import threading
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from starlette.datastructures import Headers

from conftest import unlock
from patrimoine import cadenas
from test_verrou import SoftKey

PROBE_HEADERS = {"origin": "http://localhost:8502", "sec-fetch-site": "cross-site", "sec-fetch-mode": "cors",
                 "sec-fetch-dest": "empty"}


@pytest.fixture(autouse=True)
def fresh_context():
    cadenas._reset()
    yield
    cadenas._reset()


@pytest.fixture
def secure(home):
    """Client en https (schéma de la connexion simulé par le client de test), pas encore déverrouillé."""
    from fastapi.testclient import TestClient
    from patrimoine.web.api import app
    with TestClient(app, base_url="https://localhost:8502") as c:
        yield c


# --------------------------------------------------------------------------- le certificat
def test_certificate_profile(home):
    state = cadenas.create()
    assert state["active"] and not state["expired"] and state["name"].startswith("Patrimoine – localhost")
    assert len(state["fingerprint"].split(":")) == 32

    folder = cadenas.folder()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for f in folder.iterdir():
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, f
    assert sorted(f.name for f in folder.iterdir()) == ["autorite.crt", "serveur.crt", "serveur.key"]

    authority = x509.load_pem_x509_certificate(cadenas.authority_path().read_bytes())
    basic = authority.extensions.get_extension_for_class(x509.BasicConstraints)
    assert basic.critical and basic.value.ca and basic.value.path_length == 0
    usage = authority.extensions.get_extension_for_class(x509.KeyUsage)
    assert usage.critical and usage.value.key_cert_sign and not usage.value.digital_signature
    names = authority.extensions.get_extension_for_class(x509.NameConstraints)
    assert names.critical and names.value.excluded_subtrees is None
    assert set(names.value.permitted_subtrees) == {x509.DNSName("localhost"),
                                                   x509.IPAddress(ipaddress.ip_network("127.0.0.0/8")),
                                                   x509.IPAddress(ipaddress.ip_network("::1/128"))}

    server = x509.load_pem_x509_certificate(cadenas.cert_path().read_bytes())
    server.verify_directly_issued_by(authority)
    san = server.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["localhost"]
    assert set(map(str, san.get_values_for_type(x509.IPAddress))) == {"127.0.0.1", "::1"}
    assert server.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value == x509.ExtendedKeyUsage(
        [ExtendedKeyUsageOID.SERVER_AUTH])
    assert server.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    days = (server.not_valid_after_utc - server.not_valid_before_utc).days
    assert 3600 <= days <= 3700
    assert server.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "localhost"


def test_authority_key_is_never_written(home):
    """Une seule clé privée sur le disque : celle du serveur. Celle de l'autorité a disparu après la signature."""
    cadenas.create()
    keys = []
    for f in home.rglob("*"):
        if f.is_file() and b"PRIVATE KEY" in f.read_bytes():
            keys.append(serialization.load_pem_private_key(f.read_bytes(), None))
    assert len(keys) == 1
    server = x509.load_pem_x509_certificate(cadenas.cert_path().read_bytes())
    authority = x509.load_pem_x509_certificate(cadenas.authority_path().read_bytes())
    der = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    assert keys[0].public_key().public_bytes(*der) == server.public_key().public_bytes(*der)
    assert keys[0].public_key().public_bytes(*der) != authority.public_key().public_bytes(*der)


def test_context_follows_the_files(home, caplog):
    assert cadenas.context() is None and cadenas.state() == {"active": False}
    cadenas.create()
    assert isinstance(cadenas.context(), ssl.SSLContext)
    first = cadenas.state()["fingerprint"]
    cadenas.create()                                          # recréé : nouvelle autorité, à réimporter
    assert cadenas.state()["fingerprint"] != first
    cadenas.remove()
    assert cadenas.context() is None and not cadenas.folder().exists()
    cadenas.create()
    cadenas.key_path().write_bytes(b"abime")                  # fichier abîmé : le serveur reste en http
    cadenas._reset()
    with caplog.at_level(logging.ERROR, logger="patrimoine"):
        assert cadenas.context() is None
    assert "certificat illisible" in caplog.text


def _foreign_authority(constrained: bool) -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Patrimoine – localhost (piège)")])
    now = dt.datetime.now(dt.timezone.utc)
    builder = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
               .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + dt.timedelta(days=9))
               .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True))
    if constrained:
        builder = builder.add_extension(x509.NameConstraints(
            [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_network("127.0.0.0/8")),
             x509.IPAddress(ipaddress.ip_network("::1/128"))], None), critical=True)
    return builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


@pytest.mark.parametrize("constrained", [False, True], ids=["sans-contrainte", "autre-autorite"])
def test_a_replaced_authority_is_never_offered_for_import(client, constrained):
    """Un programme qui remplacerait autorite.crt (par une autorité qui pourrait signer n'importe quel site, ou qui
    n'a pas signé le certificat du serveur) ne la ferait pas importer par l'utilisateur : le téléchargement refuse."""
    client.post("/api/https")
    assert client.get("/api/https/certificat").status_code == 200
    cadenas.authority_path().write_bytes(_foreign_authority(constrained))
    r = client.get("/api/https/certificat")
    assert r.status_code == 409 and "pas celui que Patrimoine a créé" in r.json()["detail"]


# --------------------------------------------------------------------------- routes
def test_https_routes_need_an_unlocked_session(anon):
    for method, path in [("GET", "/api/https"), ("POST", "/api/https"), ("DELETE", "/api/https"),
                         ("GET", "/api/https/certificat")]:
        r = anon.request(method, path)
        assert r.status_code == 401 and r.json()["locked"], (method, path)
    assert not cadenas.folder().exists()


def test_activation_download_and_removal(client):
    assert client.get("/api/https").json() == {"active": False}
    assert client.get("/api/verrou").json()["https"] is False
    assert client.get("/api/https/certificat").status_code == 404

    state = client.post("/api/https").json()
    assert state["active"] and client.get("/api/https").json() == state
    assert client.get("/api/verrou").json()["https"] is True

    r = client.get("/api/https/certificat")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/x-x509-ca-cert"
    assert r.headers["content-disposition"] == 'attachment; filename="Patrimoine-certificat.crt"'
    assert r.headers["cache-control"] == "no-store"
    assert r.content == cadenas.authority_path().read_bytes() and b"PRIVATE" not in r.content

    assert client.delete("/api/https").json() == {"active": False}
    assert client.get("/api/verrou").json()["https"] is False


def test_probe_answers_only_over_https_and_only_to_the_http_twin(home, anon, secure):
    # en http : la sonde n'existe pas (pas de réponse qui ferait croire au certificat reconnu)
    assert anon.get("/api/https/sonde").status_code == 404
    # en https, depuis http://localhost:8502 (même adresse en http) : réponse vide, lisible par cette page seulement
    r = secure.get("/api/https/sonde", headers=PROBE_HEADERS)
    assert r.status_code == 204 and r.content == b""
    assert r.headers["access-control-allow-origin"] == "http://localhost:8502"
    assert "access-control-allow-credentials" not in r.headers
    # tout autre site, ou un autre port de localhost, reste refusé par la garde
    for origin in ("http://localhost:9999", "https://exemple.fr", "http://127.0.0.1:8502", "null"):
        r = secure.get("/api/https/sonde", headers={**PROBE_HEADERS, "origin": origin})
        assert r.status_code == 403, origin
    # la sonde n'ouvre rien d'autre : même en-têtes vers une autre route en https
    assert secure.get("/api/verrou", headers=PROBE_HEADERS).status_code == 403
    assert secure.post("/api/https/sonde", headers=PROBE_HEADERS).status_code in (403, 405)


def test_probe_rule_of_the_guard():
    from patrimoine.web.guard import https_probe
    scope = {"method": "GET", "path": "/api/https/sonde", "scheme": "https"}
    ok = Headers({"origin": "http://localhost:8502", "host": "localhost:8502"})
    assert https_probe(scope, ok)
    assert not https_probe({**scope, "scheme": "http"}, ok)
    assert not https_probe({**scope, "method": "POST"}, ok)
    assert not https_probe({**scope, "path": "/api/https"}, ok)
    assert not https_probe(scope, Headers({"origin": "https://localhost:8502", "host": "localhost:8502"}))
    assert not https_probe(scope, Headers({"origin": "http://localhost:8502", "host": "localhost:8503"}))
    assert not https_probe(scope, Headers({"host": "localhost:8502"}))


# --------------------------------------------------------------------------- biométrie en https
def test_passkeys_work_over_https_and_keep_working_after_the_switch(home, anon, secure):
    """Les clés d'accès sont liées à « localhost », pas au schéma : une clé inscrite en http sert en https et
    inversement. L'origine attendue suit la connexion : une réponse signée pour l'autre schéma est refusée."""
    unlock(anon)
    old = SoftKey(origin="http://localhost:8502")
    opts = anon.post("/api/verrou/biometrie/inscription/options").json()
    assert anon.post("/api/verrou/biometrie/inscription", json={"credential": old.register(opts)}).status_code == 200

    unlock(secure)
    new = SoftKey(origin="https://localhost:8502")
    opts = secure.post("/api/verrou/biometrie/inscription/options").json()
    r = secure.post("/api/verrou/biometrie/inscription", json={"credential": new.register(opts, origin="http://localhost:8502")})
    assert r.status_code == 400                                  # réponse faite pour http, envoyée en https
    opts = secure.post("/api/verrou/biometrie/inscription/options").json()
    assert secure.post("/api/verrou/biometrie/inscription", json={"credential": new.register(opts)}).status_code == 200

    for c, key, origin in [(secure, old, "https://localhost:8502"), (secure, new, "https://localhost:8502"),
                           (anon, new, "http://localhost:8502")]:
        opts = c.post("/api/verrou/biometrie/options").json()
        r = c.post("/api/verrou/biometrie/verifier", json={"credential": key.sign_in(opts, origin=origin)})
        assert r.status_code == 200 and r.json()["token"], (origin, r.text)
    opts = secure.post("/api/verrou/biometrie/options").json()
    r = secure.post("/api/verrou/biometrie/verifier", json={"credential": old.sign_in(opts, origin="http://localhost:8502")})
    assert r.status_code == 401                                  # origine http présentée sur la connexion https


# --------------------------------------------------------------------------- un vrai serveur, un seul port
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(home):
    """L'application derrière uvicorn, avec l'aiguillage, comme `patrimoine dashboard`."""
    import uvicorn
    from patrimoine.web.aiguillage import Aiguillage
    from patrimoine.web.api import app
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, http=Aiguillage, log_level="warning",
                                        access_log=False, proxy_headers=False))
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


def _get(port, path, *, tls=None, host="localhost", headers=None):
    conn = (http.client.HTTPSConnection(host, port, context=tls, timeout=5) if tls
            else http.client.HTTPConnection(host, port, timeout=5))
    conn.request("GET", path, headers={"Host": f"localhost:{port}", **(headers or {})})
    r = conn.getresponse()
    body = r.read()
    conn.close()
    return r.status, body


def test_without_certificate_only_http_answers(server):
    assert _get(server, "/api/health")[0] == 200
    with pytest.raises(ssl.SSLError):
        _get(server, "/api/health", tls=ssl.create_default_context())


def test_one_port_serves_http_and_https(server, caplog):
    cadenas.create()
    tls = ssl.create_default_context(cafile=str(cadenas.authority_path()))
    with caplog.at_level(logging.WARNING):
        status, body = _get(server, "/api/health")
        assert status == 200 and json.loads(body)["ok"]
        assert json.loads(_get(server, "/api/verrou")[1])["https"] is True
        for host in ("localhost", "127.0.0.1"):
            status, body = _get(server, "/api/health", tls=tls, host=host)
            assert status == 200 and json.loads(body)["ok"], host
        # le schéma vient de la connexion : la sonde n'existe qu'en https
        assert _get(server, "/api/https/sonde", headers={"Origin": f"http://localhost:{server}"})[0] == 404
        # … et un en-tête de mandataire ne la fait pas passer pour chiffrée
        assert _get(server, "/api/https/sonde", headers={"Origin": f"http://localhost:{server}", "X-Forwarded-Proto": "https",
                                                         "Forwarded": "proto=https"})[0] == 404
        status, _ = _get(server, "/api/https/sonde", tls=tls, headers={"Origin": f"http://localhost:{server}"})
        assert status == 204
        # plusieurs requêtes sur la même connexion chiffrée
        conn = http.client.HTTPSConnection("localhost", server, context=tls, timeout=5)
        for _ in range(3):
            conn.request("GET", "/api/health")
            assert conn.getresponse().read()
        conn.close()
        # un client qui ne connaît pas l'autorité est refusé (comme Chrome avant l'import)
        with pytest.raises(ssl.SSLCertVerificationError):
            _get(server, "/api/health", tls=ssl.create_default_context())
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], caplog.text


def test_odd_connections_do_not_disturb_the_server(server, monkeypatch, caplog):
    from patrimoine.web import aiguillage
    cadenas.create()
    tls = ssl.create_default_context(cafile=str(cadenas.authority_path()))
    monkeypatch.setattr(aiguillage, "FIRST_BYTE_TIMEOUT", 0.5)
    with caplog.at_level(logging.WARNING):
        idle = socket.create_connection(("127.0.0.1", server))            # ouverte d'avance, rien envoyé
        closed = socket.create_connection(("127.0.0.1", server))
        closed.close()                                                    # fermée aussitôt
        bogus = socket.create_connection(("127.0.0.1", server))
        bogus.sendall(b"\x16\x03\x01\x00\x05hello")                       # faux début de TLS
        half = socket.create_connection(("127.0.0.1", server))
        half.sendall(b"\x16")                                             # TLS commencé puis abandonné
        assert _get(server, "/api/health")[0] == 200                      # les autres passent pendant ce temps
        assert _get(server, "/api/health", tls=tls)[0] == 200
        slow = socket.create_connection(("127.0.0.1", server))            # requête http octet par octet
        for b in f"GET /api/health HTTP/1.1\r\nHost: localhost:{server}\r\nConnection: close\r\n\r\n".encode():
            slow.send(bytes([b]))
        slow.settimeout(5)
        answer = b""
        while chunk := slow.recv(4096):
            answer += chunk
        assert answer.startswith(b"HTTP/1.1 200")
        idle.settimeout(5)
        assert idle.recv(10) == b""                                       # muette : fermée après le délai
        bogus.settimeout(5)
        assert bogus.recv(10) == b""
        for s in (idle, bogus, half, slow):
            s.close()
        assert _get(server, "/api/health", tls=tls)[0] == 200
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], caplog.text
