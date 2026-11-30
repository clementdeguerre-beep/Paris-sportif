"""Données de démonstration : un an de vie financière fictive, datée par rapport à aujourd'hui.

Sert à découvrir l'application avant d'importer ses propres relevés ; « Tout effacer »
(Réglages) ou un premier import les remplacent.
"""
from __future__ import annotations

import calendar
import random
import sqlite3
from datetime import date, timedelta

from patrimoine import store
from patrimoine.analytics import add_months, month_end, month_range, ym
from patrimoine.importers.csvbank import Row

_ABBR = ["JANV", "FEVR", "MARS", "AVRIL", "MAI", "JUIN", "JUIL", "AOUT", "SEPT", "OCT", "NOV", "DEC"]


def _path(rnd: random.Random, start: float, end: float, n: int, wobble: float) -> list[float]:
    """n valeurs de start à end, avec des hauts et des bas ; la dernière vaut exactement end."""
    out = []
    for i in range(n):
        t = i / max(n - 1, 1)
        base = start + (end - start) * t
        noise = 0 if i in (0, n - 1) else rnd.uniform(-wobble, wobble) * base
        out.append(round(base + noise, 2))
    return out


def load_demo(con: sqlite3.Connection, today: date | None = None) -> dict:
    today = today or date.today()
    rnd = random.Random(2026)
    store.wipe(con, keep_settings=True)   # garde le prénom et la connexion bancaire configurée
    cur = ym(today)
    start = add_months(cur, -12)
    months = month_range(start, cur)

    courant = store.create_account(con, "Compte courant", "BoursoBank", "courant", None, on=today)
    livret_a = store.create_account(con, "Livret A", "BoursoBank", "epargne", None, on=today)
    ldds = store.create_account(con, "LDDS", "BoursoBank", "epargne", None, on=today)
    pea = store.create_account(con, "PEA", "Bourse Direct", "investissement", None, on=today)
    cto = store.create_account(con, "Compte-titres", "Trading 212", "investissement", None, on=today)
    av = store.create_account(con, "Assurance-vie", "Ma banque", "assurance-vie", None, on=today)
    crypto = store.create_account(con, "Crypto", "Kraken", "crypto", None, on=today)

    rows: list[Row] = []

    def add(day: date, label: str, euros: float) -> None:
        if day <= today:
            rows.append(Row(day.isoformat(), label, "", int(round(euros * 100)), None, ""))

    for i, m in enumerate(months):
        y, mo = int(m[:4]), int(m[5:7])
        last = calendar.monthrange(y, mo)[1]

        def d(day: int) -> date:
            return date(y, mo, min(max(day, 1), last))

        def any_day() -> date:
            return d(rnd.randint(1, last))
        recent = i >= len(months) - 4
        # revenus
        payday = d(28)
        while payday.weekday() >= 5:
            payday -= timedelta(days=1)
        add(payday, f"VIR SEPA RECU /DE ACME SAS /MOTIF SALAIRE {_ABBR[mo - 1]}", 3514 + (i % 3 - 1) * 45)
        if mo == 12:
            add(d(20), "VIR SEPA RECU /DE ACME SAS /MOTIF PRIME ANNUELLE", 1750)
        if rnd.random() < 0.35:
            add(any_day(), "VIR SEPA RECU /DE LYDIA M DUPONT", rnd.choice([18, 25, 32.5]))
        # charges fixes et abonnements
        add(d(1), "VIR SEPA EMIS VERS SCI LES LILAS LOYER", -950)
        add(d(2), "PRLV SEPA NAVIGO ANNUEL", -86.40)
        add(d(3), "PRLV SEPA FREE MOBILE", -19.99)
        add(d(3), "PRLV SEPA FREE TELECOM", -29.99)
        add(d(4), "PRLV SEPA EDF CLIENTS PARTICULIERS", -68 if i < 4 else -74)
        add(d(5), "PRLV SEPA MAIF", -14.20)
        add(d(5), "PRLV SEPA ALAN SA", -45)
        add(d(6), "CB NETFLIX.COM", -13.49)
        add(d(9), "PRLV SEPA SPOTIFY", -11.12)
        add(d(12), "PRLV SEPA CANAL+", -27.99 if i >= len(months) - 4 else -25.99)
        add(d(15), "PRLV SEPA BASIC FIT", -29.99)
        add(d(18), "CB APPLE.COM/BILL", -2.99)
        add(d(20), "CB AMAZON PRIME FR", -6.99)
        # épargne
        add(d(8), "VIR SEPA EMIS VERS BOURSE DIRECT PEA", -500)
        add(d(10), "VIR SEPA EMIS VERS LIVRET A", -200)
        # courses
        target = rnd.uniform(380, 445)
        shops = ["CB MONOPRIX PARIS 15", "CB CARREFOUR CITY", "CB LIDL", "CB PICARD", "CB FRANPRIX", "CB BIOCOOP"]
        raw = [rnd.uniform(0.4, 1.6) for _ in range(rnd.randint(9, 12))]
        for r in raw:
            add(any_day(), rnd.choice(shops), -round(target * r / sum(raw), 2))
        # restaurants et livraisons (en hausse ce mois-ci)
        target = rnd.uniform(225, 255) * (1.2 if m == cur else 1)
        places = ["CB UBER EATS", "CB DELIVEROO", "CB LE PETIT BISTROT", "CB STARBUCKS", "CB BIG MAMMA",
                  "CB BRASSERIE LIPP"]
        raw = [rnd.uniform(0.5, 1.5) for _ in range(rnd.randint(7, 9) + (2 if m == cur else 0))]
        for r in raw:
            add(any_day(), rnd.choice(places), -round(target * r / sum(raw), 2))
        # transport
        for _ in range(rnd.randint(1, 2)):
            add(any_day(), "CB UBER TRIP", -round(rnd.uniform(11, 27), 2))
        for _ in range(rnd.randint(2, 5)):
            add(any_day(), "CB LIME", -round(rnd.uniform(2.5, 5.5), 2))
        if i % 3 == 1:
            add(any_day(), "CB SNCF CONNECT", -round(rnd.uniform(39, 98), 2))
        # shopping et loisirs
        target = rnd.uniform(170, 330) * (1.9 if mo == 12 else 1)
        stores = ["CB AMAZON MKTP FR", "CB FNAC", "CB ZARA", "CB DECATHLON", "CB UNIQLO", "CB IKEA"]
        raw = [rnd.uniform(0.4, 1.6) for _ in range(rnd.randint(2, 4) + (3 if mo == 12 else 0))]
        for r in raw:
            add(any_day(), rnd.choice(stores), -round(target * r / sum(raw), 2))
        add(any_day(), "CB UGC CINE CITE", -11.90)
        if i % 3 == 0:
            add(any_day(), "CB FNAC SPECTACLES", -round(rnd.uniform(42, 68), 2))
        if rnd.random() < 0.4:
            add(any_day(), "STEAMGAMES.COM", -19.99)
        # santé
        if rnd.random() < 0.6:
            add(any_day(), "CB PHARMACIE DU CENTRE", -round(rnd.uniform(7, 26), 2))
        if i % 2 == 0:
            visit = d(rnd.randint(1, 20))
            add(visit, "CB DR MARTIN MEDECIN", -30)
            add(visit + timedelta(days=6), "VIR CPAM REMBOURSEMENT SOINS", 21)
        # voyages
        if mo == 7:
            add(d(3), "CB AIRBNB", -684)
            add(d(14), "CB SNCF CONNECT", -142.60)
        if mo == 4:
            add(d(11), "CB EASYJET", -138)
        if mo == 12:
            add(d(5), "CB BOOKING.COM", -214)
        # paris sportifs
        for _ in range(rnd.randint(3, 5)):
            add(any_day(), rnd.choice(["CB WINAMAX", "CB WINAMAX", "CB BETCLIC"]), -rnd.choice([10, 20, 20, 25, 30]))
        if rnd.random() < 0.55:
            add(any_day(), "VIR SEPA RECU /DE WINAMAX SAS", round(rnd.uniform(40, 150), 2))
        # espèces, impôts
        add(any_day(), "RETRAIT DAB BNP PARIS", -rnd.choice([40, 50, 60]))
        if mo == 9:
            add(d(15), "PRLV SEPA DGFIP IMPOT REVENUS", -186)
        if recent and rnd.random() < 0.5:
            add(any_day(), "VIR SEPA RECU /DE VINTED", round(rnd.uniform(12, 45), 2))

    rows.sort(key=lambda r: r.date)
    stats = store.import_rows(con, courant, rows, filename="démonstration", fmt="Données de démonstration",
                              balance_cents=922240, balance_on=today)

    # livrets : relevés de fin de mois, intérêts en janvier
    month_ends = [month_end(m) for m in months[:-1]] + [today]
    for acc, start_v, step in ((livret_a, 12900, 200), (ldds, 8480, 0)):
        v = start_v
        for d_ in month_ends:
            if d_.month == 1:
                v *= 1.024
            store.upsert_valuation(con, acc, d_, int(round(v * 100)))
            v += step
        store.set_balance(con, acc, int(round((v - step) * 100)), today)

    # placements : lignes actuelles, puis historique de fin de mois
    holdings = [
        (pea, "Amundi MSCI World", "CW8", "actions", 96, 548.20, 412.30, 0.38),
        (pea, "iShares MSCI World Swap PEA", "WPEA", "actions", 3520, 5.35, 4.62, 0.25),
        (cto, "Vanguard S&P 500", "VUSA", "actions", 228, 107.72, 86.10, 0.07),
        (crypto, "Bitcoin", "BTC", "crypto", 0.142, 86410, 61200, 0.26),
        (crypto, "Ethereum", "ETH", "crypto", 1.364, 3182, 3950, 0.26),
    ]
    for acc, name, code, cls, qty, price, pru, fees in holdings:
        store.save_holding(con, {"account_id": acc, "name": name, "code": code, "asset_class": cls, "quantity": qty,
                                 "unit_price": price, "pru": pru, "fees_pct": fees}, on=today)
    store.save_holding(con, {"account_id": av, "name": "Fonds en euros", "asset_class": "obligations",
                             "value": 27125, "invested": 26040, "fees_pct": 0.75}, on=today)
    store.save_holding(con, {"account_id": av, "name": "UC Actions monde", "asset_class": "actions",
                             "value": 11625, "invested": 11223, "fees_pct": 1.0}, on=today)
    starts = {pea: (55200, 0.025), cto: (19400, 0.03), av: (37150, 0.006), crypto: (11800, 0.09)}
    for acc, (start_v, wobble) in starts.items():
        end_v = con.execute("SELECT balance_cents FROM accounts WHERE id = ?", (acc,)).fetchone()[0] / 100
        for d_, v in zip(month_ends[:-1], _path(rnd, start_v, end_v, len(month_ends), wobble)):
            store.upsert_valuation(con, acc, d_, int(round(v * 100)))

    store.set_budgets(con, {"logement": 950, "courses": 450, "restaurants": 220, "transport": 200, "shopping": 300,
                            "abonnements": 120, "factures": 130, "loisirs": 120, "sante": 60, "paris": 80})
    store.save_goal(con, {"name": "Apport immobilier", "target": 50000, "saved": 29000, "monthly": 700,
                          "deadline": add_months(cur, 22)})
    store.save_goal(con, {"name": "Voyage au Japon", "target": 4000, "saved": 3280, "monthly": 150,
                          "deadline": add_months(cur, 5)})
    store.save_goal(con, {"name": "Fonds d'urgence", "target": 15000, "account_id": ldds, "monthly": 200})
    store.set_settings(con, {"objectif_epargne": 25, "fonds_urgence_mois": 6,
                             "allocation_cible": {"actions": 55, "obligations": 20, "epargne": 15, "crypto": 5,
                                                  "immobilier": 0, "liquidites": 5, "autres": 0}})
    con.commit()
    return {"transactions": stats["added"], "accounts": 7}
