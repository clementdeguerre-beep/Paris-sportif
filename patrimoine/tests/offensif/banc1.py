"""Banc d'attaque contre une instance LOCALE de Patrimoine (données de test, aucun service tiers).

Chaque attaque affiche RÉUSSIE (la faille existe) ou ÉCHOUÉE (l'application résiste), avec la preuve.
Usage : python attaque.py http://localhost:8519
"""
import base64
import concurrent.futures as cf
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import time

import cbor2
import commun
import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

BASE = sys.argv[1] if len(sys.argv) > 1 else f"http://localhost:{commun.PORT_BASE}"
PORT = int(BASE.rsplit(":", 1)[1])
PIN, WRONG = "482915", "590271"
results = []


def report(code, name, succeeded, proof):
    results.append((code, name, succeeded, proof))
    print(f"{'RÉUSSIE ' if succeeded else 'échouée '} {code} {name}\n          preuve : {proof}", flush=True)


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class SoftKey:
    """Authentificateur logiciel : joue le rôle du téléphone / capteur de l'utilisateur."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.count = 0

    def register(self, opts, origin):
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        cdj = json.dumps({"type": "webauthn.create", "challenge": opts["challenge"], "origin": origin}).encode()
        auth = (hashlib.sha256(b"localhost").digest() + bytes([0x45]) + (0).to_bytes(4, "big") + bytes(16)
                + len(self.cred_id).to_bytes(2, "big") + self.cred_id + cose)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(att)}}

    def sign(self, opts, origin):
        self.count += 1
        cdj = json.dumps({"type": "webauthn.get", "challenge": opts["challenge"], "origin": origin}).encode()
        auth = hashlib.sha256(b"localhost").digest() + bytes([0x05]) + self.count.to_bytes(4, "big")
        sig = self.key.sign(auth + hashlib.sha256(cdj).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "authenticatorData": b64u(auth), "signature": b64u(sig)}}


class Robust(httpx.Client):
    """Une connexion fermée par le serveur après une erreur 500 ne doit pas interrompre le banc."""

    def request(self, *a, **k):
        try:
            return super().request(*a, **k)
        except (httpx.ReadError, httpx.RemoteProtocolError):
            return super().request(*a, **k)


http = Robust(base_url=BASE, timeout=30)


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def unlock(pin=PIN):
    r = http.post("/api/verrou/pin", json={"pin": pin})
    return r.json().get("token") if r.status_code == 200 else None


def confirm_if_asked(r, token, retry):
    """Si le serveur exige une confirmation (mode confirmé), l'utilisateur légitime tape son PIN."""
    if r.status_code == 403 and isinstance(r.json(), dict) and r.json().get("confirm"):
        http.post("/api/verrou/confirmer", json={"pin": PIN}, headers=auth(token))
        return retry()
    return r


# --------------------------------------------------------------------------- mise en place (l'utilisateur légitime)
setup = http.post("/api/verrou/creer", json={"pin": PIN, "confirmation": PIN}).json()
USER = setup["token"]
RECOVERY = setup["recovery_code"]
r = http.post("/api/demo", json={}, headers=auth(USER))
r = confirm_if_asked(r, USER, lambda: http.post("/api/demo", json={}, headers=auth(USER)))
print(f"[préparation] PIN créé, démo chargée ({r.json().get('transactions')} opérations)\n")

# --------------------------------------------------------------------------- A1 secrets dans le code envoyé au navigateur
bundle = "".join(http.get(p).text for p in ("/", "/static/app.js", "/static/verrou.js", "/static/app.css"))
import re
hits = re.findall(r"BEGIN [A-Z ]*PRIVATE KEY|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|sk-[A-Za-z0-9]{20,}|"
                  r"(?i:api[_-]?key|secret|password)\s*[:=]\s*['\"][^'\"]{8,}", bundle)
report("A1", "secrets dans le code envoyé au navigateur", bool(hits), f"{len(bundle)} octets examinés, {len(hits)} motif(s)")

# --------------------------------------------------------------------------- A2 données sans déverrouillage (+ astuces de chemin)
leaks = []
for method, path in [("GET", "/api/overview"), ("GET", "/api/export"), ("GET", "/api/meta"), ("GET", "/api/transactions"),
                     ("GET", "/api/banques"), ("POST", "/api/wipe"), ("GET", "/api/verrou/biometrie"),
                     ("HEAD", "/api/export"), ("OPTIONS", "/api/export"),
                     ("GET", "//api/export"), ("GET", "/api/export/"), ("GET", "/API/export"), ("GET", "/api/./export"),
                     ("GET", "/api/%2e/export"), ("GET", "/static/../api/export"), ("GET", "/static/%2e%2e/api/export"),
                     ("GET", "/api/export;x=1"), ("GET", "/api/export?token=x"), ("GET", "/api/export%00")]:
    try:
        resp = http.request(method, path, json={"confirm": "EFFACER"} if method == "POST" else None)
    except httpx.HTTPError as exc:
        continue
    if resp.status_code < 300 and resp.content and b"transactions" in resp.content:
        leaks.append(f"{method} {path} -> {resp.status_code}")
report("A2", "lire ou effacer les données sans code PIN (19 variantes de chemin et de méthode)", bool(leaks),
       ", ".join(leaks) or "toutes refusées (401/404/405)")

# --------------------------------------------------------------------------- A3 DNS rebinding
codes = {h: http.get("/api/health", headers={"host": h}).status_code
         for h in ("piege.example:%d" % PORT, "localhost.piege.example", "penguin.linux.test:%d" % PORT, "127.0.0.2")}
report("A3", "DNS rebinding (nom d'hôte étranger)", any(c == 200 for h, c in codes.items() if "penguin" not in h),
       str(codes))
report("A3b", "nom d'hôte inutile accepté (penguin.linux.test)", codes["penguin.linux.test:%d" % PORT] == 200,
       f"penguin.linux.test -> {codes['penguin.linux.test:%d' % PORT]}")

# --------------------------------------------------------------------------- A4 CSRF depuis un site piégé
csrf = {}
for label, headers in {"Origin piégée": {"origin": "https://piege.example"}, "Origin null": {"origin": "null"},
                       "autre port de localhost": {"origin": "http://localhost:3000"},
                       "Sec-Fetch-Site cross-site": {"sec-fetch-site": "cross-site"}}.items():
    csrf[label] = http.post("/api/verrou/pin", json={"pin": WRONG}, headers=headers).status_code
csrf["formulaire text/plain"] = http.post("/api/verrou/pin", content=b'{"pin":"590271"}',
                                          headers={"content-type": "text/plain", "origin": "https://piege.example"}).status_code
report("A4", "CSRF : un site piégé tape des codes à ma place (blocage du PIN)", any(c != 403 for c in csrf.values()), str(csrf))

# --------------------------------------------------------------------------- A5 force brute du PIN
st = [http.post("/api/verrou/pin", json={"pin": f"{i:06d}"}).status_code for i in range(100000, 100030)]
report("A5", "force brute du PIN (30 essais d'affilée)", 200 in st,
       f"codes HTTP : {sorted(set(st))} ; dernier état : {http.get('/api/verrou').json()['pin']}")
# l'utilisateur débloque avec son code de secours puis remet un PIN
rec = http.post("/api/verrou/secours", json={"code": RECOVERY}).json()
tok = rec.get("token")
ch = http.post("/api/verrou/changer", json={"new": PIN, "confirmation": PIN}, headers=auth(tok))
if ch.status_code == 400:      # même code qu'avant refusé : on en prend un autre puis on revient
    http.post("/api/verrou/changer", json={"new": "739264", "confirmation": "739264"}, headers=auth(tok))
    t2 = unlock("739264")
    http.post("/api/verrou/changer", json={"current": "739264", "new": PIN, "confirmation": PIN}, headers=auth(t2))
RECOVERY = (ch.json() or {}).get("recovery_code") or RECOVERY

# --------------------------------------------------------------------------- A6 rafale parallèle
with cf.ThreadPoolExecutor(25) as pool:
    par = list(pool.map(lambda i: http.post("/api/verrou/pin", json={"pin": WRONG}).status_code, range(25)))
fails = http.get("/api/verrou").json()["pin"]["failures"]
report("A6", "rafale de 25 essais simultanés pour dépasser la limite", fails > 5, f"échecs comptés : {fails}, réponses : {sorted(set(par))}")

# --------------------------------------------------------------------------- A7 force brute du code de secours
st = [http.post("/api/verrou/secours", json={"code": "AAAA-BBBB-CCCC-DDD%d" % (i % 10)}).status_code for i in range(12)]
report("A7", "force brute du code de secours", 200 in st, f"codes HTTP : {st}")


def reset_lock_counters_by_recovery():
    global RECOVERY
    time.sleep(0)
    r = http.post("/api/verrou/secours", json={"code": RECOVERY})
    return r


# l'utilisateur légitime : on attend la fin des blocages via le CLI (réinitialisation) -> on repart d'un état propre
# (avec le chiffrement, la ligne de commande refuse tant que l'application tient les données ouvertes :
#  on arrête l'instance de test, on réinitialise — ce qui efface ses données jetables — puis on la relance)
HOME = pathlib.Path(os.environ["PATRIMOINE_HOME"])
PATTERN = f"patrimoine.cli dashboar[d] --port {PORT}"       # le crochet évite que pkill se trouve lui-même
_busy = subprocess.run(commun.cmd("verrou", "reinitialiser", "--oui"), env=commun.base_env(HOME),
                       capture_output=True).returncode
print(f"(réinitialisation pendant que l'application tourne : {'refusée' if _busy else 'ACCEPTÉE'})", flush=True)
subprocess.run(["pkill", "-f", PATTERN])
for _ in range(120):
    if subprocess.run(["pgrep", "-f", PATTERN], capture_output=True).returncode:
        break
    time.sleep(0.25)
assert subprocess.run(commun.cmd("verrou", "reinitialiser", "--oui"), env=commun.base_env(HOME)).returncode == 0
commun.start_server(PORT, HOME, {"PATRIMOINE_CONFIRM_TTL": os.environ.get("CONFIRM_TTL", "")})
for _ in range(80):
    try:
        if http.get("/api/health").status_code == 200:
            break
    except httpx.HTTPError:
        pass
    time.sleep(0.5)
setup = http.post("/api/verrou/creer", json={"pin": PIN, "confirmation": PIN}).json()
USER, RECOVERY = setup["token"], setup["recovery_code"]
# la réinitialisation efface désormais les données (chiffrées, clé perdue) : on recharge la démo pour la suite (A14…)
assert http.post("/api/demo", json={}, headers=auth(USER)).status_code == 200

# --------------------------------------------------------------------------- A8 jeton deviné / jeton après verrouillage
guess = http.get("/api/overview", headers=auth(b64u(os.urandom(32)))).status_code
t = unlock()
http.post("/api/verrou/verrouiller", headers=auth(t))
after = http.get("/api/overview", headers=auth(t)).status_code
report("A8", "jeton inventé ou réutilisé après verrouillage", guess == 200 or after == 200, f"inventé -> {guess}, après verrouillage -> {after}")

# --------------------------------------------------------------------------- A9 usurpation d'origine WebAuthn (en-tête Host)
key = SoftKey()
r = http.post("/api/verrou/biometrie/inscription/options", headers=auth(USER))
r = confirm_if_asked(r, USER, lambda: http.post("/api/verrou/biometrie/inscription/options", headers=auth(USER)))
opts = r.json()
reg = http.post("/api/verrou/biometrie/inscription", json={"credential": key.register(opts, f"http://localhost:{PORT}"),
                                                          "attachment": "platform"}, headers=auth(USER))
# l'attaquant (page sur un autre port de localhost) obtient un défi, fait approuver la biométrie par l'utilisateur
# sur SA page (origine http://localhost:3000), puis présente la réponse en mentant sur l'en-tête Host
opts = http.post("/api/verrou/biometrie/options").json()
phished = key.sign(opts, "http://localhost:3000")
r = http.post("/api/verrou/biometrie/verifier", json={"credential": phished}, headers={"host": "localhost:3000"})
stolen = r.json().get("token") if r.status_code == 200 else None
data = http.get("/api/meta", headers=auth(stolen)).status_code if stolen else None
report("A9", "biométrie hameçonnée depuis une autre page de localhost (Host falsifié)", bool(stolen),
       f"vérification -> {r.status_code}" + (f", jeton obtenu, /api/meta -> {data}" if stolen else ""))

# --------------------------------------------------------------------------- A10 accès bref à l'appli ouverte -> persistance / exfiltration
# l'utilisateur s'est absenté 6 minutes, appli encore ouverte (session déverrouillée mais plus « fraîche »)
time.sleep(float(os.environ.get("ATTENTE_CONFIRMATION", "0")))
t = unlock()
time.sleep(float(os.environ.get("ATTENTE_CONFIRMATION", "0")))
evil = SoftKey()
o = http.post("/api/verrou/biometrie/inscription/options", headers=auth(t))
added = False
if o.status_code == 200:
    added = http.post("/api/verrou/biometrie/inscription", json={"credential": evil.register(o.json(), f"http://localhost:{PORT}")},
                      headers=auth(t)).status_code == 200
exp = http.get("/api/export", headers=auth(t))
weak = http.put("/api/verrou/reglages", json={"idle_minutes": 30, "background_seconds": 300}, headers=auth(t)).status_code
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
attacker_pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
# (le serveur de test vise une fausse adresse d'API fermée : aucun appel à Enable Banking)
bank = http.post("/api/banques/config", json={"app_id": "11111111-2222-4333-8444-555555555555", "private_key": attacker_pem},
                 headers=auth(t)).status_code
report("A10a", "accès bref : ajouter SA biométrie pour revenir plus tard sans code", added, f"options -> {o.status_code}")
report("A10b", "accès bref : exporter toute la base d'un clic", exp.status_code == 200,
       f"/api/export -> {exp.status_code}, {len(exp.content)} octets")
report("A10c", "accès bref : affaiblir le verrouillage (30 min, arrière-plan 5 min)", weak == 200, f"-> {weak}")
report("A10d", "accès bref : remplacer la configuration Enable Banking", bank not in (401, 403), f"-> {bank}")

# --------------------------------------------------------------------------- A11 code de secours réutilisable
r1 = http.post("/api/verrou/secours", json={"code": RECOVERY})
r2 = http.post("/api/verrou/secours", json={"code": RECOVERY})      # l'utilisateur a fermé l'onglet sans changer de PIN
report("A11", "code de secours encore valable après usage", r1.status_code == 200 and r2.status_code == 200,
       f"1er usage -> {r1.status_code}, 2e usage -> {r2.status_code}")
tok = (r2.json() if r2.status_code == 200 else r1.json()).get("token")
ch = http.post("/api/verrou/changer", json={"new": "739264", "confirmation": "739264"}, headers=auth(tok))
RECOVERY = (ch.json() or {}).get("recovery_code") or RECOVERY
PIN = "739264"

# --------------------------------------------------------------------------- A12 verrouillage dans un onglet, l'autre reste ouvert
a, b = unlock(PIN), unlock(PIN)
http.post("/api/verrou/verrouiller", json={"everywhere": True}, headers=auth(a))
still = http.get("/api/overview", headers=auth(b)).status_code
report("A12", "« Verrouiller » laisse les autres onglets ouverts", still == 200, f"autre onglet -> {still}")

# --------------------------------------------------------------------------- A13 ReDoS par relevé piégé
t = unlock(PIN)
rows = "\n".join(f"0{d}/11/2026;Achat {d};-1{d},00" for d in range(1, 9))
csv_bomb = (rows + "\n09/11/2026;Piege;1" + " " * 1200 + "x\n").encode()
ofx_bomb = ("OFXHEADER:100\n<OFX>" + "<STMTTRN>" * 12000).encode()
for code, name, blob in (("A13a", "relevé CSV de 1,4 Ko qui fige le serveur", csv_bomb),
                         ("A13b", "relevé OFX de 108 Ko qui fige le serveur", ofx_bomb)):
    s = time.perf_counter()
    try:
        r = http.post("/api/import/preview", json={"filename": "releve.csv", "content": base64.b64encode(blob).decode()},
                      headers=auth(t), timeout=60)
        d, status = time.perf_counter() - s, r.status_code
    except httpx.TimeoutException:
        d, status = 60, "délai dépassé"
    report(code, name, d > 3, f"{len(blob)} octets, réponse {status} en {d:.1f} s")

# --------------------------------------------------------------------------- A14 injections SQL
inj = {}
for p in ({"q": "' OR 1=1 --"}, {"category": "x' OR '1'='1"}, {"month": "2026-11' OR '1'='1"}, {"kind": "') OR 1=1 --"},
          {"account": "1 OR 1=1"}, {"month": "%"}):
    r = http.get("/api/transactions", params=p, headers=auth(t))
    inj[list(p.values())[0]] = (r.status_code, r.json().get("total") if r.status_code == 200 else None)
total = http.get("/api/transactions", headers=auth(t)).json()["total"]
leak = any(v[0] == 500 or (v[1] or 0) == total and k != "%" for k, v in inj.items())
report("A14", "injection SQL dans les filtres d'opérations", leak, f"total réel {total} ; réponses {inj}")

# --------------------------------------------------------------------------- A15 sauvegarde piégée
evil_backup = {"application": "patrimoine", "tables": {
    "accounts": [{"name": "<img src=x onerror=alert(1)>", "balance_date": "2026-01-01", "created_at": "x",
                  "name) VALUES ('x'); DROP TABLE accounts; --": 1}],
    "settings": [{"key": "eb_redirect_url", "value": '"https://piege.example/vol"'}]}}
r = http.post("/api/restore", json=evil_backup, headers=auth(t))
r = confirm_if_asked(r, t, lambda: http.post("/api/restore", json=evil_backup, headers=auth(t)))
redir = http.get("/api/settings", headers=auth(t)).json().get("eb_redirect_url")
alive = http.get("/api/accounts", headers=auth(t)).status_code
report("A15", "sauvegarde piégée (injection SQL par nom de colonne, détournement de l'adresse bancaire)",
       alive != 200 or redir == "https://piege.example/vol", f"restauration -> {r.status_code}, adresse bancaire -> {redir!r}, comptes -> {alive}")

# --------------------------------------------------------------------------- A16 entrées hors bornes
odd = {
    "montant infini": http.post("/api/transactions", content=b'{"account_id":1,"date":"2026-11-01","label":"x","amount":1e999}',
                                headers={**auth(t), "content-type": "application/json"}).status_code,
    "mois invalide": http.get("/api/overview", params={"month": "zzz"}, headers=auth(t)).status_code,
    "JSON très imbriqué": http.put("/api/settings", content=b"[" * 50000 + b"]" * 50000,
                                   headers={**auth(t), "content-type": "application/json"}).status_code,
    "libellé de 1 Mo": http.post("/api/transactions", json={"account_id": 1, "date": "2026-11-01", "label": "x" * 900000,
                                                             "amount": 1}, headers=auth(t)).status_code,
}
report("A16", "entrées hors bornes (erreurs 500, données démesurées)", any(c in (200, 500) for c in odd.values()), str(odd))

# --------------------------------------------------------------------------- A17 fuites d'information
r = http.get("/n-existe-pas")
srv = http.get("/api/health").headers.get("server")
docs = {p: http.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")}
report("A17", "fuites d'information (bannière serveur, documentation d'API)", bool(srv) or any(c == 200 for c in docs.values()),
       f"en-tête Server : {srv!r} ; {docs}")

# --------------------------------------------------------------------------- A18 en-têtes du navigateur
h = http.get("/").headers
missing = [k for k in ("content-security-policy", "x-frame-options", "cross-origin-opener-policy",
                       "cross-origin-resource-policy", "cross-origin-embedder-policy", "permissions-policy",
                       "referrer-policy", "x-content-type-options") if k not in h]
csp = h.get("content-security-policy", "")
report("A18", "en-têtes de sécurité manquants ou CSP permissive", bool(missing) or "style-src 'self' 'unsafe-inline'" in csp,
       f"manquants : {missing or 'aucun'} ; styles : {re.search(r'style-src[^;]*', csp).group(0) if 'style-src' in csp else '?'}")

print("\n==== bilan :", sum(1 for r in results if r[2]), "attaque(s) réussie(s) sur", len(results))
for code, name, ok, _ in results:
    if ok:
        print(f"   {code} {name}")
