"""Attaques ajoutées le 8 décembre 2026, contre le code ajouté depuis la red team. Instance locale de test uniquement."""
import base64
import sys
import time

import httpx

BASE = sys.argv[1]
PIN = "482915"
http = httpx.Client(base_url=BASE, timeout=900)
H = {"Authorization": f"Bearer {http.post('/api/verrou/creer', json={'pin': PIN, 'confirmation': PIN}).json()['token']}"}
found = []


def report(code, name, succeeded, proof):
    print(f"{'RÉUSSIE' if succeeded else 'échouée':8} {code} {name}\n          preuve : {proof}")
    found.append(succeeded)


# A19 : la page d'un autre site sonde l'application (balise image, fetch « no-cors »)
probe = {"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors", "sec-fetch-dest": "image"}
codes = {p: http.get(p, headers=probe).status_code for p in ("/api/health", "/api/verrou", "/static/logo-rond.png")}
report("A19", "sonde de l'application depuis un autre site", 200 in codes.values(), codes)

# A20 : deux relevés piégés de N virements identiques le même jour, importés sur deux comptes
N = 3000


def statement(sign):
    lines = "\n".join(f"02/11/2026;VIR SEPA {i};{sign}1,00" for i in range(N))
    return base64.b64encode(f"Date;Libellé;Montant\n{lines}\n".encode()).decode()


for name, sign in (("Compte A", "-"), ("Compte B", "")):
    body = {"filename": "releve.csv", "content": statement(sign),
            "new_account": {"name": name, "institution": f"Banque {name[-1]}", "type": "courant"}}
    start = time.perf_counter()
    try:
        r = http.post("/api/import/commit", json=body, headers=H)
        took, status = time.perf_counter() - start, r.status_code
    except httpx.TimeoutException:
        took, status = time.perf_counter() - start, "délai dépassé"
report("A20", f"relevés piégés ({N} + {N} lignes) qui figent l'import et chaque démarrage", took > 10,
       f"2e import -> {status} en {took:.1f} s")
print(f"\n==== bilan : {sum(found)} attaque(s) réussie(s) sur {len(found)}")
