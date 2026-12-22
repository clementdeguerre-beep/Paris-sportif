"""Banc d'attaque n° 4 : le chiffrement au repos (E1 à E12), contre une instance LOCALE uniquement.

Données jetables dans un dossier temporaire, fausse adresse bancaire injoignable (127.0.0.1:9) : aucun serveur en
ligne, aucune donnée réelle, aucun service tiers. L'attaquant a accès aux FICHIERS (vol de l'ordinateur, copie d'une
sauvegarde, programme local) ; chaque attaque affiche RÉUSSIE (la faille existe), LIMITE (réussie mais acceptée et
documentée) ou échouée (l'application résiste), avec la preuve.
"""
import base64
import concurrent.futures as cf
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
import zlib
from datetime import date

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

import commun

SP = str(commun.travail())
APP = str(commun.PATRIMOINE)
PORT, PORT2 = commun.PORT_BASE + 3, commun.PORT_BASE + 4
BASE = f"http://localhost:{PORT}"
DATA = os.path.join(SP, "banc4-data")
OTHER = os.path.join(SP, "banc4-autre")            # une autre installation, dont l'attaquant connaît le PIN
VAULT = os.path.join(DATA, "patrimoine.coffre")
AUTH = os.path.join(DATA, "verrou.sqlite")
LEGACY = os.path.join(DATA, "patrimoine.sqlite")
LOG = os.path.join(SP, "banc4-server.log")
PIN, WRONG, PIN_OTHER = "482915", "590271", "617283"
MARK = "MARQUEUR" + os.urandom(5).hex().upper()     # texte unique, cherché ensuite sur le disque
results = []
http = httpx.Client(base_url=BASE, timeout=180)


def report(code, name, verdict, proof):
    """verdict : True = RÉUSSIE (faille), "limite" = réussie mais acceptée, False = échouée (l'application résiste)."""
    tag = "RÉUSSIE " if verdict is True else "LIMITE  " if verdict == "limite" else "échouée "
    results.append((code, name, tag.strip(), proof))
    print(f"{tag} {code} {name}\n          preuve : {proof}", flush=True)


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


class SoftKey:
    """Authentificateur logiciel (inscription seulement) : une « biométrie » enregistrée pour les essais."""
    def __init__(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)

    def register(self, opts, origin):
        import cbor2
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        cdj = json.dumps({"type": "webauthn.create", "challenge": opts["challenge"], "origin": origin}).encode()
        auth_data = (hashlib.sha256(b"localhost").digest() + bytes([0x45]) + (0).to_bytes(4, "big") + bytes(16)
                     + len(self.cred_id).to_bytes(2, "big") + self.cred_id + cose)
        att = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(cdj), "attestationObject": b64u(att)}}


# --------------------------------------------------------------------------- instance de test
def start(data=DATA, port=PORT):
    env = commun.base_env(data)
    log = open(LOG, "a")
    p = subprocess.Popen(commun.cmd("dashboard", "--port", str(port), "--no-browser"), env=env, stdout=log, stderr=log,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(120):
        try:
            if httpx.get(f"http://localhost:{port}/api/health", timeout=2).status_code == 200:
                return p
        except httpx.HTTPError:
            pass
        if p.poll() is not None:
            break
        time.sleep(0.25)
    raise SystemExit(f"l'instance de test (port {port}) n'a pas démarré, voir {LOG}")


def stop(p):
    """Arrêt propre, comme Ctrl+C : l'application enregistre puis ferme les données."""
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=60)


def cli(*args, pin=None, data=DATA):
    """La ligne de commande de Patrimoine, PIN tapé sur l'entrée standard (pas de terminal)."""
    r = subprocess.run(commun.cmd(*args), env=commun.base_env(data), input=(pin + "\n") if pin else "",
                       capture_output=True, text=True, timeout=300, start_new_session=True)
    out = "\n".join(line for line in (r.stdout + r.stderr).splitlines() if "GetPassWarning" not in line
                    and "Warning: Password input may be echoed" not in line and "passwd = fallback" not in line)
    return r.returncode, out.strip()


def unlock(pin=None, client=None):
    return (client or http).post("/api/verrou/pin", json={"pin": pin or PIN})   # PIN actuel (il change en E7b)


def call(method, path, token, client=None, **kw):
    """Requête de l'utilisateur légitime : s'il faut confirmer, il retape son PIN puis recommence."""
    c = client or http
    r = c.request(method, path, headers=auth(token), **kw)
    if r.status_code == 403 and isinstance(r.json(), dict) and r.json().get("confirm"):
        c.post("/api/verrou/confirmer", json={"pin": PIN}, headers=auth(token))
        r = c.request(method, path, headers=auth(token), **kw)
    return r


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()[:16] if os.path.exists(path) else None


def auth_files(data=DATA):
    return [os.path.join(data, f) for f in ("verrou.sqlite", "verrou.sqlite-wal", "verrou.sqlite-shm")]


def save_auth(tag):
    keep = os.path.join(SP, f"attack4-{tag}")
    shutil.rmtree(keep, ignore_errors=True)
    os.makedirs(keep)
    for f in auth_files():
        if os.path.exists(f):
            shutil.copy2(f, keep)
    return keep


def restore_auth(keep):
    for f in auth_files():
        if os.path.exists(f):
            os.remove(f)
    for f in os.listdir(keep):
        shutil.copy2(os.path.join(keep, f), DATA)


def edit_auth(sql, params=()):
    con = sqlite3.connect(AUTH)
    con.execute(sql, params)
    con.commit()
    con.close()


def account_names(token):
    return [a["name"] for a in http.get("/api/meta", headers=auth(token)).json()["accounts"]]


def scan(needles, data=DATA):
    """Cherche chaque texte (UTF-8 et UTF-16) dans tous les fichiers du dossier de données (-wal, -shm, .tmp compris)."""
    hits, files = [], []
    for root, _, names in os.walk(data):
        for f in names:
            path = os.path.join(root, f)
            blob = open(path, "rb").read()
            files.append(f"{f} ({len(blob)} o, {oct(os.stat(path).st_mode & 0o777)})")
            for n in needles:
                for enc in ("utf-8", "utf-16-le", "utf-16-be"):
                    if n.encode(enc) in blob:
                        hits.append(f"{f} contient « {n[:24]} » ({enc})")
            if blob.startswith(b"SQLite format 3") and not f.startswith("verrou.sqlite"):
                hits.append(f"{f} : base SQLite en clair")
    return hits, files


# =========================================================================== préparation
for d in (DATA, OTHER):
    shutil.rmtree(d, ignore_errors=True)
open(LOG, "w").close()
srv = start()
setup = http.post("/api/verrou/creer", json={"pin": PIN, "confirmation": PIN}).json()
OWNER, RECOVERY = setup["token"], setup["recovery_code"]
call("POST", "/api/demo", OWNER, json={})          # des données réalistes (comptes, opérations de démonstration)
acc = call("POST", "/api/accounts", OWNER, json={"name": f"{MARK}-COMPTE", "type": "courant", "balance": 4321.5}).json()["id"]
tx = call("POST", "/api/transactions", OWNER, json={"account_id": acc, "date": date.today().isoformat(),
                                                    "label": f"{MARK}-OPERATION", "amount": -12.34}).json()
txid = tx.get("id") or http.get("/api/transactions", params={"q": MARK}, headers=auth(OWNER)).json()["items"][0]["id"]
call("PATCH", f"/api/transactions/{txid}", OWNER, json={"note": f"{MARK}-NOTE"})
call("POST", "/api/goals", OWNER, json={"name": f"{MARK}-OBJECTIF", "target": 1000})
call("PUT", "/api/settings", OWNER, json={"prenom": f"{MARK}-PRENOM"})
pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
bank = call("POST", "/api/banques/config", OWNER, json={"app_id": str(uuid.uuid4()), "private_key": pem})
pem_line = pem.splitlines()[5]                     # une ligne du milieu de la clé privée
bank_state = http.get("/api/banques", headers=auth(OWNER)).json()
print(f"(préparation : marqueur {MARK}, clé bancaire -> HTTP {bank.status_code}, banque configurée "
      f"{bank_state.get('configured')}, comptes {len(account_names(OWNER))})", flush=True)
NEEDLES = [f"{MARK}-COMPTE", f"{MARK}-OPERATION", f"{MARK}-NOTE", f"{MARK}-OBJECTIF", f"{MARK}-PRENOM", MARK,
           "PRIVATE KEY", pem_line, "Livret A", "SALAIRE"]

# =========================================================================== E1 rien de lisible sur le disque
time.sleep(2.5)
hits_running, files_running = scan(NEEDLES)
stop(srv)
hits_stopped, files_stopped = scan(NEEDLES)
blob = open(VAULT, "rb").read()
ratio = len(zlib.compress(blob, 9)) / len(blob)
try:
    sqlite3.connect(f"file:{VAULT}?mode=ro", uri=True).execute("SELECT * FROM sqlite_master").fetchall()
    as_db = "lisible comme base SQLite"
except sqlite3.DatabaseError as exc:
    as_db = f"sqlite3 : {exc}"
dir_mode = oct(os.stat(DATA).st_mode & 0o777)
report("E1", "lire les données sur le disque (application ouverte puis fermée), clé bancaire comprise",
       bool(hits_running or hits_stopped),
       f"traces trouvées : {hits_running + hits_stopped or 'aucune'} ; fichiers : {', '.join(files_stopped)} ; "
       f"dossier {dir_mode} ; coffre compressible à {ratio:.0%} (aléatoire ≈ 100 %) ; {as_db}")

# =========================================================================== E2 fichier chiffré modifié, tronqué, échangé
good = open(VAULT, "rb").read()
outcomes = {}
for label, forged in (("1 octet inversé", good[:len(good) // 2] + bytes([good[len(good) // 2] ^ 1]) + good[len(good) // 2 + 1:]),
                      ("tronqué", good[:100]),
                      ("en-tête seul", good[:20])):
    open(VAULT, "wb").write(forged)
    before = sha(VAULT)
    srv = start()
    r = unlock()
    fails = http.get("/api/verrou").json()["pin"]["failures"]
    alive = http.get("/api/health").status_code
    outcomes[label] = (r.status_code, "illisible" in r.text, before == sha(VAULT), fails, alive)
    stop(srv)
open(VAULT, "wb").write(good)
bad = {k: v for k, v in outcomes.items() if v[0] != 409 or not v[1] or not v[2] or v[4] != 200}
report("E2", "fichier chiffré modifié, tronqué ou réduit à l'en-tête : accepté, plantage ou écrasé",
       bool(bad), "; ".join(f"{k} -> HTTP {v[0]}, message « illisible » {v[1]}, fichier intact {v[2]}, "
                            f"essais ratés comptés {v[3]}, serveur vivant {v[4]}" for k, v in outcomes.items()))

# une autre installation (l'attaquant y connaît le PIN) : on échange ses fichiers avec ceux de la victime
os.makedirs(OTHER)
srv2 = start(OTHER, PORT2)
c2 = httpx.Client(base_url=f"http://localhost:{PORT2}", timeout=180)
t2 = c2.post("/api/verrou/creer", json={"pin": PIN_OTHER, "confirmation": PIN_OTHER}).json()["token"]
c2.post("/api/demo", json={}, headers=auth(t2))
stop(srv2)
keep = save_auth("verrou-victime")
swap = {}
# a) le coffre de l'attaquant chez la victime, avec le PIN de la victime
shutil.copy2(os.path.join(OTHER, "patrimoine.coffre"), VAULT)
srv = start()
r = unlock(PIN)
swap["coffre étranger + PIN de la victime"] = (r.status_code, "illisible" in r.text)
stop(srv)
open(VAULT, "wb").write(good)
# b) le verrou de l'attaquant (son PIN, ses emplacements de clé) devant le coffre de la victime
for f in auth_files():
    if os.path.exists(f):
        os.remove(f)
for f in auth_files(OTHER):
    if os.path.exists(f):
        shutil.copy2(f, DATA)
srv = start()
r = unlock(PIN_OTHER)
leak = None
if r.status_code == 200:
    leak = account_names(r.json()["token"])
swap["verrou étranger + PIN de l'attaquant"] = (r.status_code, "illisible" in r.text, leak)
stop(srv)
restore_auth(keep)
report("E2b", "échanger le coffre ou le fichier du verrou avec ceux d'une autre installation (PIN connu)",
       any(v[0] == 200 for v in swap.values()),
       "; ".join(f"{k} -> HTTP {v[0]}, « illisible » {v[1]}" + (f", comptes vus {v[2]}" if len(v) > 2 and v[2] else "")
                 for k, v in swap.items()) + f" ; coffre de la victime intact {sha(VAULT) == hashlib.sha256(good).hexdigest()[:16]}")

# =========================================================================== E3 emplacement de clé piégé (mémoire démesurée)
keep = save_auth("verrou-avant-e3")
con = sqlite3.connect(AUTH)
slot = json.loads(con.execute("SELECT pin_slot FROM auth_lock").fetchone()[0])
con.close()
dos = {}
for label, change in (("m = 64 Gio", {"m": 64 * 1024 * 1024}), ("t = 10⁹ passes", {"t": 10 ** 9}),
                      ("p = 10 000 fils", {"p": 10000}), ("version inconnue", {"v": 99})):
    edit_auth("UPDATE auth_lock SET pin_slot = ?", (json.dumps(slot | change),))
    srv = start()
    t0 = time.time()
    try:
        r = unlock()
        dos[label] = (r.status_code, round(time.time() - t0, 2), http.get("/api/health").status_code)
    except httpx.HTTPError as exc:
        dos[label] = (type(exc).__name__, round(time.time() - t0, 2), None)
    stop(srv)
    restore_auth(keep)
report("E3", "emplacement de clé piégé pour épuiser la mémoire ou le processeur à chaque essai de PIN",
       any(not isinstance(v[0], int) or v[1] > 5 or v[2] != 200 for v in dos.values()),
       "; ".join(f"{k} -> HTTP {v[0]} en {v[1]} s, serveur {v[2]}" for k, v in dos.items()))

# =========================================================================== E4 effacer les emplacements de clé ou tout le verrou
keep = save_auth("verrou-avant-e4")
e4 = {}
edit_auth("UPDATE auth_lock SET pin_slot = NULL, recovery_slot = NULL, pin_hash = NULL")
srv = start()
st = http.get("/api/verrou").json()
r = http.post("/api/verrou/creer", json={"pin": WRONG, "confirmation": WRONG})
e4["emplacements effacés"] = (st.get("configured"), r.status_code, r.json().get("detail", "")[:60], sha(VAULT) == hashlib.sha256(good).hexdigest()[:16])
stop(srv)
for f in auth_files():
    if os.path.exists(f):
        os.remove(f)
srv = start()
r = http.post("/api/verrou/creer", json={"pin": WRONG, "confirmation": WRONG})
e4["verrou.sqlite supprimé"] = (None, r.status_code, r.json().get("detail", "")[:60], sha(VAULT) == hashlib.sha256(good).hexdigest()[:16])
stop(srv)
restore_auth(keep)
report("E4", "effacer les emplacements de clé (ou tout verrou.sqlite) puis créer SON PIN pour prendre les données",
       any(v[1] == 200 for v in e4.values()),
       "; ".join(f"{k} -> configuré {v[0]}, création d'un PIN HTTP {v[1]} « {v[2]}… », coffre intact {v[3]}"
                 for k, v in e4.items()))

# =========================================================================== E5 après un redémarrage : le PIN d'abord
srv = start()
owner = unlock().json()["token"]
key = SoftKey()
opts = call("POST", "/api/verrou/biometrie/inscription/options", owner).json()
enrolled = call("POST", "/api/verrou/biometrie/inscription", owner,
                json={"credential": key.register(opts, BASE), "attachment": "platform"}).status_code
old_token = owner
stop(srv)
srv = start()
old = http.get("/api/overview", headers=auth(old_token)).status_code
opt = http.post("/api/verrou/biometrie/options", headers={"Origin": BASE})
fake = b64u(os.urandom(32))
ver = http.post("/api/verrou/biometrie/verifier", headers={"Origin": BASE}, json={"credential": {
    "id": fake, "rawId": fake, "type": "public-key", "response": {
        "clientDataJSON": b64u(json.dumps({"type": "webauthn.get", "challenge": b64u(os.urandom(32)), "origin": BASE}).encode()),
        "authenticatorData": b64u(b"x" * 37), "signature": b64u(b"x")}}})
data_before = http.get("/api/meta").status_code
owner = unlock().json()["token"]
after = http.post("/api/verrou/biometrie/options", headers={"Origin": BASE}).status_code
report("E5", "après un redémarrage, ouvrir les données sans le PIN (ancien jeton, biométrie, accès direct)",
       old == 200 or opt.status_code == 200 or ver.status_code == 200 or data_before == 200,
       f"ancien jeton -> {old} ; options biométriques -> {opt.status_code} « {opt.json().get('detail', '')[:50]}… » ; "
       f"assertion forgée -> {ver.status_code} ; /api/meta sans jeton -> {data_before} ; après le PIN, options -> {after} "
       f"(biométrie logicielle enregistrée avant le redémarrage -> HTTP {enrolled})")

# =========================================================================== E6 ligne de commande pendant que l'application tient les données
h0 = sha(VAULT)
out_file = os.path.join(SP, "attack4-export.json")
if os.path.exists(out_file):
    os.remove(out_file)
cmds = {"info": cli("info", pin=PIN), "export": cli("export", out_file, pin=PIN),
        "demo": cli("demo", pin=PIN), "verrou reinitialiser": cli("verrou", "reinitialiser", "--oui")}
time.sleep(2.5)
alive = http.get("/api/meta", headers=auth(owner)).status_code
report("E6", "ligne de commande pendant que l'application a ouvert les données (lecture, export, démo, réinitialisation)",
       any(code == 0 for code, _ in cmds.values()) or os.path.exists(out_file) or alive != 200,
       "; ".join(f"{k} -> code {v[0]} « {v[1][:48]}… »" for k, v in cmds.items())
       + f" ; export écrit {os.path.exists(out_file)} ; application toujours ouverte -> {alive} ; coffre "
       + ("réécrit par l'application" if sha(VAULT) != h0 else "inchangé"))

# deux instances de l'application sur le même dossier
srv2 = start(DATA, PORT2)
c2 = httpx.Client(base_url=f"http://localhost:{PORT2}", timeout=180)
r2 = c2.post("/api/verrou/pin", json={"pin": PIN})
first_ok = http.get("/api/meta", headers=auth(owner)).status_code
stop(srv2)
report("E6b", "deuxième instance de l'application sur les mêmes données (écritures concurrentes)",
       r2.status_code == 200, f"2e instance, PIN -> HTTP {r2.status_code} « {r2.json().get('detail', '')[:60]}… » ; "
                              f"1re instance -> {first_ok}")

# =========================================================================== E7 retour en arrière (copie ancienne du coffre)
time.sleep(2.5)
snapshot = open(VAULT, "rb").read()
call("POST", "/api/accounts", owner, json={"name": f"{MARK}-APRES", "type": "epargne", "balance": 1})
time.sleep(2.5)
stop(srv)
open(VAULT, "wb").write(snapshot)
srv = start()
owner = unlock().json()["token"]
rolled = f"{MARK}-APRES" not in account_names(owner)
report("E7", "remettre une ancienne copie du coffre (retour en arrière silencieux)", "limite" if rolled else False,
       f"compte créé après la copie : {'disparu, retour en arrière accepté sans alerte' if rolled else 'toujours là'}"
       " (il faut pouvoir écrire dans le dossier de données : la même personne peut aussi tout effacer)")

# l'ancien fichier du verrou garde-t-il un ancien code valable après un changement de PIN ?
time.sleep(2.5)
old_auth = save_auth("verrou-ancien-pin")
NEW = "736194"
chg = call("POST", "/api/verrou/changer", owner, json={"current": PIN, "new": NEW, "confirmation": NEW})
call("POST", "/api/accounts", owner, json={"name": f"{MARK}-APRES-CHANGEMENT", "type": "epargne", "balance": 1})
time.sleep(2.5)
stop(srv)
new_auth = save_auth("verrou-nouveau-pin")
restore_auth(old_auth)
srv = start()
r = unlock(PIN)
seen = account_names(r.json()["token"]) if r.status_code == 200 else []
stop(srv)
restore_auth(new_auth)
report("E7b", "copie ANCIENNE de verrou.sqlite + ANCIEN PIN : ouvre le coffre écrit APRÈS le changement de PIN",
       "limite" if f"{MARK}-APRES-CHANGEMENT" in seen else False,
       f"changement de PIN -> HTTP {chg.status_code} ; ancien PIN sur l'ancien verrou -> HTTP {r.status_code}, "
       f"données récentes visibles {f'{MARK}-APRES-CHANGEMENT' in seen} (la clé des données ne change pas avec le PIN)")
PIN = NEW

# =========================================================================== E8 force brute hors ligne (fichiers volés)
sys.path.insert(0, os.path.join(APP, "src"))
import multiprocessing  # noqa: E402

from patrimoine import coffre as C  # noqa: E402
from patrimoine import verrou as V  # noqa: E402

con = sqlite3.connect(AUTH)
stolen = con.execute("SELECT pin_slot FROM auth_lock").fetchone()[0]
con.close()
params = json.loads(stolen)
candidates = [f"{i:06d}" for i in range(100000, 100000 + 11)] + [PIN]
t0 = time.time()
found = None
for c in candidates:
    if V.open_slot(stolen, c) is not None:
        found = c
        break
seq = (time.time() - t0) / len(candidates)


def try_many(n):
    for i in range(n):
        V.open_slot(stolen, f"{200000 + i:06d}")
    return n


workers = os.cpu_count() or 1
t0 = time.time()
with cf.ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("fork")) as ex:
    done = sum(ex.map(try_many, [3] * workers))
rate = done / (time.time() - t0)
space = 10 ** 6
report("E8", "force brute hors ligne du PIN sur une copie volée de verrou.sqlite (aucun compteur d'essais)",
       "limite" if found == PIN else False,
       f"PIN retrouvé {found == PIN} en {len(candidates)} essais ; argon2id t={params['t']} m={params['m'] // 1024} Mio "
       f"p={params['p']} : {seq:.2f} s par essai sur 1 processus, {rate:.1f} essais/s sur {workers} cœurs ici -> "
       f"tous les PIN à 6 chiffres en ≈ {space / rate / 3600:.0f} h sur cette machine (pire cas), "
       f"≈ {space / (rate * 16) / 3600:.1f} h sur 64 cœurs ; code de secours (≈ 80 bits) : hors de portée")

# =========================================================================== E9 essais de PIN en parallèle par la ligne de commande
with cf.ThreadPoolExecutor(12) as ex:
    outs = list(ex.map(lambda _: cli("info", pin=WRONG), range(12)))
evaluated = sum("Code incorrect" in o for _, o in outs)
blocked = sum("Trop d'essais" in o for _, o in outs)
other = [o[:60] for _, o in outs if "Code incorrect" not in o and "Trop d'essais" not in o]
report("E9", "12 lignes de commande lancées en même temps avec un faux PIN pour dépasser la limite de 5 essais",
       evaluated > 5, f"essais réellement évalués {evaluated}, refusés « trop d'essais » {blocked}, autres {other or 'aucun'}")

# =========================================================================== E10 fichier en clair déposé à côté du coffre
def plant(path, name):
    from patrimoine import db as D
    from patrimoine import store as S
    for f in (path, path + "-wal", path + "-shm"):
        if os.path.exists(f):
            os.remove(f)
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.executescript(D.SCHEMA_DATA)
    S.create_account(c, name, "Banque piégée", "courant", 99999900)
    c.commit()
    c.close()


wait = 0
while True:     # fin du blocage temporaire laissé par E9 : le PIN redevient utilisable
    srv = start()
    st = http.get("/api/verrou").json()["pin"]
    stop(srv)
    if not st.get("wait"):
        break
    wait += st["wait"]
    time.sleep(st["wait"] + 1)
plant(LEGACY, f"{MARK}-PIEGE")
srv = start()
r = unlock()
owner = r.json()["token"]
planted_seen = f"{MARK}-PIEGE" in account_names(owner)
legacy_left = os.path.exists(LEGACY)
report("E10", "base en clair déposée à côté du coffre : adoptée au prochain déverrouillage",
       planted_seen, f"PIN -> HTTP {r.status_code} ; compte déposé visible {planted_seen} ; fichier déposé encore là "
                     f"{legacy_left} (attente du blocage d'E9 : {wait} s)")
stop(srv)
saved_vault = open(VAULT, "rb").read()
os.remove(VAULT)
plant(LEGACY, f"{MARK}-PIEGE2")
srv = start()
owner = unlock().json()["token"]
names = account_names(owner)
journal = [e["event"] for e in http.get("/api/verrou/journal", headers=auth(owner)).json()][:6]
report("E10b", "coffre supprimé + base en clair déposée : l'application l'adopte avec le PIN de la victime",
       "limite" if f"{MARK}-PIEGE2" in names else False,
       f"comptes vus {names} ; journal récent {journal} (il faut pouvoir écrire dans le dossier : la même personne "
       "peut aussi tout effacer)")
stop(srv)
open(VAULT, "wb").write(saved_vault)
for f in (LEGACY, LEGACY + "-wal", LEGACY + "-shm"):
    if os.path.exists(f):
        os.remove(f)

# =========================================================================== E11 nonces : jamais deux fois le même
srv = start()
owner = unlock().json()["token"]
nonces = set()
for i in range(5):
    call("POST", "/api/goals", owner, json={"name": f"objectif {i}", "target": 10 + i})
    time.sleep(2.3)
    head = open(VAULT, "rb").read()
    nonces.add(head[len(C.MAGIC):len(C.MAGIC) + C.NONCE_LEN])
report("E11", "même nonce réutilisé entre deux enregistrements du coffre (AES-GCM cassé)", len(nonces) < 5,
       f"{len(nonces)} en-têtes distincts sur 5 enregistrements")
stop(srv)

# =========================================================================== bilan
bad = [r for r in results if r[2] == "RÉUSSIE"]
lim = [r for r in results if r[2] == "LIMITE"]
print(f"\n==== bilan : {len(bad)} attaque(s) réussie(s), {len(lim)} limite(s) acceptée(s), sur {len(results)}")
for r in bad + lim:
    print(f"   {r[2]:8} {r[0]} {r[1]}")
