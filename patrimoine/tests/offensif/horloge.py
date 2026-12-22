"""Banc n° 5 bis, verrou et horloge (boîte blanche, dossier de données jetable). Deux horloges simulées :
l'heure murale, que l'attaquant (compte local) peut régler à sa guise, et le temps réellement écoulé (horloge
monotone du noyau), qu'il ne peut que laisser passer en attendant.
H1 l'attente imposée après des erreurs de PIN se saute-t-elle en avançant l'heure ?
H2 combien d'essais de PIN au total avant le blocage définitif, même en attendant chaque fois (politique : 5) ?
H3 un onglet ouvert avant l'attaque reste-t-il ouvert après le blocage définitif (politique : tous fermés) ?
H4 l'attente du code de secours se saute-t-elle en avançant l'heure ?
H5 reculer l'heure d'un an impose-t-il une attente démesurée à l'utilisateur légitime ?
Usage : PATRIMOINE_HOME=<dossier vide> PYTHONPATH=<src> python horloge5b.py
"""
import os
import tempfile
import time

import commun  # noqa: F401  (rend le paquet patrimoine importable depuis src/)

os.environ.setdefault("PATRIMOINE_HOME", tempfile.mkdtemp(prefix="patrimoine-horloge-"))
from patrimoine import db, verrou  # noqa: E402

verrou.KDF.update({"t": 1, "m": 8, "p": 1})                # dérivation allégée : même logique, essais rapides
wall, steady = [0.0], [0.0]
real_time, real_mono = time.time, time.monotonic
time.time = lambda: real_time() + wall[0]
verrou.mono = lambda: real_mono() + steady[0]              # sans effet sur une version qui ne l'utilise pas
PIN, WRONG, FAKE_RECOVERY = "482915", "590271", "AAAA-BBBB-CCCC-DDDD"
results = []


def report(code, name, succeeded, proof):
    results.append((code, name, succeeded, proof))
    print(f"{'RÉUSSIE ' if succeeded else 'échouée '} {code} {name}\n          preuve : {proof}", flush=True)


def wrong_pin(c, statuses):
    try:
        verrou.unlock_pin(c, WRONG)
    except verrou.LockError as exc:
        statuses.append(exc.status)
        return exc.status in (401, 423) or (exc.status == 429 and "incorrect" in str(exc))
    return False


c = db.connect_auth()
setup = verrou.setup(c, PIN, PIN)
recovery = setup["recovery_code"]

# H1 : l'attaquant ne peut pas attendre ; dès qu'une attente tombe, il avance l'heure
attempts, jumps, statuses = 0, 0, []
for _ in range(40):
    st = verrou.status(c)["pin"]
    if st["disabled"]:
        break
    if st["wait"]:
        if jumps >= 20:
            break
        wall[0] += st["wait"] + 1
        jumps += 1
        continue
    attempts += wrong_pin(c, statuses)
report("H1", "attente après erreurs de PIN sautée en avançant l'heure", attempts > verrou.FREE_TRIES + 1,
       f"{jumps} saut(s) d'heure ; {attempts} essais enchaînés sans attendre (réponses {statuses})")

# H2 + H3 : un onglet légitime est ouvert ; l'attaquant attend honnêtement chaque blocage
wall[0] = steady[0] = 0.0
verrou._update(c, pin_failures=0, pin_blocked_until=0)
if hasattr(verrou, "forget_waits"):
    verrou.forget_waits()
victim = verrou.open_session(c, "pin")
attempts, statuses, waited = 0, [], 0
for _ in range(40):
    st = verrou.status(c)["pin"]
    if st["disabled"]:
        break
    if st["wait"]:
        wall[0] += st["wait"] + 1                          # le temps passe vraiment
        steady[0] += st["wait"] + 1
        waited += st["wait"] + 1
        continue
    attempts += wrong_pin(c, statuses)
report("H2", "plus de 5 essais de PIN possibles avant le blocage définitif", attempts > 5,
       f"{attempts} essais avant le blocage définitif, après {waited} s d'attente (réponses {statuses})")
alive = verrou.session_for(victim, touch=False) is not None
report("H3", "onglet ouvert gardé après le blocage définitif du PIN", alive,
       f"session ouverte avant l'attaque encore valide après le blocage : {alive}")

# H4 : code de secours, l'attaquant avance l'heure au lieu d'attendre
wall[0] = steady[0] = 0.0
rec_attempts, rec_jumps, rec_statuses = 0, 0, []
for _ in range(30):
    wait = verrou.status(c)["recovery_wait"]
    if wait:
        if rec_jumps >= 10:
            break
        wall[0] += wait + 1
        rec_jumps += 1
        continue
    try:
        verrou.unlock_recovery(c, FAKE_RECOVERY)
    except verrou.LockError as exc:
        rec_statuses.append(exc.status)
        rec_attempts += exc.status != 429 or "incorrect" in str(exc).lower()
report("H4", "attente du code de secours sautée en avançant l'heure", rec_attempts > 5,
       f"{rec_jumps} saut(s) d'heure ; {rec_attempts} essais du code de secours (réponses {rec_statuses})")

# H5 : l'utilisateur légitime reprend la main, puis l'heure recule d'un an pendant une attente
wait = verrou.status(c)["recovery_wait"]
wall[0] += wait + 1
steady[0] += wait + 1
r = verrou.unlock_recovery(c, recovery)
sess = verrou.session_for(r["token"], touch=False)
verrou.change_pin(c, sess, r["token"], None, "739264", "739264")
for _ in range(verrou.FREE_TRIES + 1):
    wrong_pin(c, [])
before = verrou.status(c)["pin"]["wait"]
wall[0] -= 365 * 86400
after = verrou.status(c)["pin"]["wait"]
report("H5", "heure reculée : attente démesurée imposée à l'utilisateur légitime", after > 3600,
       f"attente avant recul : {before} s ; après recul d'un an : {after} s")
print("\n== bilan :", sum(1 for r in results if r[2]), "attaque(s) réussie(s) sur", len(results))
