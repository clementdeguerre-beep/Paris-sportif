"""Calculs du tableau de bord : patrimoine dans le temps, répartition, flux du mois,
budgets, abonnements, paris sportifs, placements, objectifs et analyse du mois.

Conventions :
- montants en centimes ; un mois s'écrit « AAAA-MM » ;
- valeur d'un compte à une date :
  * compte avec opérations : solde connu (ancre) corrigé des opérations entre l'ancre et la date ;
  * compte sans opérations (livret saisi à la main, PEA décrit ligne par ligne…) : dernière valeur
    relevée à cette date ; avant la première valeur connue, on garde la première (pas de saut fictif).
"""
from __future__ import annotations

import bisect
import calendar
import math
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean, median

from patrimoine import categories as cats
from patrimoine import store
from patrimoine.textutil import merchant_key, pretty_label

MONTHS_FR = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
             "novembre", "décembre"]
MONTHS_SHORT = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
LIQUID_TYPES = ("courant", "epargne")
# Mois qu'une page peut demander : AAAA-MM en chiffres ASCII, de 1900 à 2200 comme les dates enregistrées (A6-05).
MONTH_PATTERN = r"^(19[0-9]{2}|2[01][0-9]{2}|2200)-(0[1-9]|1[0-2])$"
MAX_MONTHS = 1200          # cent ans : bien au-delà de toute page (dix ans d'historique au plus)
INVEST_TYPES = ("investissement", "assurance-vie", "crypto")


# --------------------------------------------------------------------------- mois
def ym(d: date | str) -> str:
    return (d if isinstance(d, str) else d.isoformat())[:7]


def month_end(m: str) -> date:
    y, mo = int(m[:4]), int(m[5:7])
    return date(y, mo, calendar.monthrange(y, mo)[1])


def add_months(m: str, k: int) -> str:
    idx = int(m[:4]) * 12 + int(m[5:7]) - 1 + k
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def is_month(m) -> bool:
    return isinstance(m, str) and re.fullmatch(MONTH_PATTERN, m) is not None


def _month_index(m: str) -> int:
    if not (isinstance(m, str) and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", m)):
        raise ValueError("mois illisible")
    return int(m[:4]) * 12 + int(m[5:7]) - 1


def month_range(a: str, b: str) -> list[str]:
    """Mois de a à b inclus. Compte sur des numéros de mois, jamais en comparant les textes : « 10000-01 » vient avant
    « 9999-12 » dans l'ordre alphabétique et les chiffres ASCII avant tous les autres, d'où une boucle sans fin qui
    épuisait la mémoire (A6-05). Plus de cent ans d'un coup : erreur de programme, pas une page à calculer."""
    start, end = _month_index(a), _month_index(b)
    if end - start >= MAX_MONTHS:
        raise ValueError("intervalle de mois trop long")
    return [f"{i // 12:04d}-{i % 12 + 1:02d}" for i in range(start, end + 1)]


def months_between(a: str, b: str) -> int:
    return (int(b[:4]) * 12 + int(b[5:7])) - (int(a[:4]) * 12 + int(a[5:7]))


def month_label(m: str) -> str:
    return f"{MONTHS_FR[int(m[5:7]) - 1]} {m[:4]}"


def month_short(m: str) -> str:
    return MONTHS_SHORT[int(m[5:7]) - 1]


def fmt_eur(c: float, decimals: bool | None = None) -> str:
    """Montant en euros à la française : « 1 234 € », « 28,40 € »."""
    v = c / 100
    if decimals is None:
        decimals = abs(v) < 100 and round(v) != v
    s = f"{abs(v):,.{2 if decimals else 0}f}".replace(",", "\u202f").replace(".", ",")
    return ("\u2212" if v < 0 and s.strip("0,\u202f") else "") + s + "\u00a0€"


def fmt_pct(x: float) -> str:
    return f"{x * 100:.0f}\u00a0%"


# --------------------------------------------------------------------------- données chargées une fois
@dataclass
class Data:
    today: date
    accounts: list[dict]
    tx: list[dict]
    valuations: dict[int, list[tuple[str, int]]]
    holdings: list[dict]
    budgets: dict[str, int]
    settings: dict
    goals: list[dict]

    def __post_init__(self):
        self._tx_by_account: dict[int, tuple[list[str], list[int]]] = {}
        grouped: dict[int, list[dict]] = defaultdict(list)
        for t in self.tx:
            grouped[t["account_id"]].append(t)
        for acc_id, items in grouped.items():
            items.sort(key=lambda t: t["date"])
            dates = [t["date"] for t in items]
            prefix, s = [], 0
            for t in items:
                s += t["amount_cents"]
                prefix.append(s)
            self._tx_by_account[acc_id] = (dates, prefix)
        self._holding_accounts = {h["account_id"] for h in self.holdings}

    def uses_transactions(self, acc: dict) -> bool:
        return acc["id"] in self._tx_by_account and acc["id"] not in self._holding_accounts

    def account_value(self, acc: dict, d: date) -> int:
        if self.uses_transactions(acc):
            dates, prefix = self._tx_by_account[acc["id"]]

            def cum(day: str) -> int:   # somme des opérations jusqu'à ce jour inclus
                i = bisect.bisect_right(dates, day)
                return prefix[i - 1] if i else 0
            return acc["balance_cents"] + cum(d.isoformat()) - cum(acc["balance_date"])
        vals = self.valuations.get(acc["id"])
        if not vals:
            return acc["balance_cents"] if acc["balance_known"] else 0
        i = bisect.bisect_right([v[0] for v in vals], d.isoformat())
        return vals[i - 1][1] if i else vals[0][1]

    def net_worth(self, d: date) -> int:
        return sum(self.account_value(a, d) for a in self.accounts)

    def first_month(self) -> str:
        candidates = [min(t["date"] for t in self.tx)[:7]] if self.tx else []
        for vals in self.valuations.values():
            if vals:
                candidates.append(vals[0][0][:7])
        cur = ym(self.today)
        first = min(candidates) if candidates else cur
        return max(min(first, add_months(cur, -1)), add_months(cur, -120))


def load(con: sqlite3.Connection, today: date | None = None) -> Data:
    vals: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for r in con.execute("SELECT account_id, date, value_cents FROM valuations ORDER BY account_id, date"):
        vals[r["account_id"]].append((r["date"], r["value_cents"]))
    return Data(
        today=today or date.today(),
        accounts=[dict(r) for r in con.execute("SELECT * FROM accounts ORDER BY id")],
        tx=[dict(r) for r in con.execute(
            "SELECT id, account_id, date, label, extra, amount_cents, category FROM transactions ORDER BY date, id")],
        valuations=dict(vals),
        holdings=[dict(r) for r in con.execute("SELECT * FROM holdings")],
        budgets=store.get_budgets(con),
        settings=store.get_settings(con),
        goals=store.list_goals(con),
    )


# --------------------------------------------------------------------------- flux mensuels
def _empty_flow() -> dict:
    return {"income": 0, "expenses": 0, "savings": 0, "count": 0, "by_cat": defaultdict(int)}


def monthly_flows(data: Data) -> dict[str, dict]:
    """Par mois : revenus, dépenses (nettes des remboursements), épargne versée depuis les comptes
    courants, et montant par catégorie (dépenses en positif, revenus en positif)."""
    flows: dict[str, dict] = defaultdict(_empty_flow)
    courant = {a["id"] for a in data.accounts if a["type"] == "courant"}
    for t in data.tx:
        f = flows[t["date"][:7]]
        f["count"] += 1
        k = cats.kind(t["category"])
        a = t["amount_cents"]
        if k == "revenu":
            f["income"] += a
            f["by_cat"][t["category"]] += a
        elif k == "depense":
            f["expenses"] -= a
            f["by_cat"][t["category"]] -= a
        elif k == "epargne" and t["account_id"] in courant:
            f["savings"] -= a
    return flows


def pick_month(data: Data, requested: str | None = None) -> str:
    if is_month(requested):
        return requested
    with_data = {t["date"][:7] for t in data.tx}
    cur = ym(data.today)
    prev = add_months(cur, -1)
    if cur in with_data and data.today.day > 7:
        return cur
    if prev in with_data:
        return prev          # début de mois : le mois dernier, complet, est plus parlant
    if cur in with_data:
        return cur
    return max(with_data) if with_data else cur


def _prev_months_with_data(flows: dict, m: str, n: int = 3) -> list[str]:
    return [p for p in (add_months(m, -i) for i in range(1, n + 1)) if flows.get(p) and flows[p]["count"]]


def month_info(data: Data, m: str) -> dict:
    cur = ym(data.today)
    months = sorted({t["date"][:7] for t in data.tx} | {cur})
    return {"id": m, "label": month_label(m), "in_progress": m == cur, "current": cur,
            "prev": add_months(m, -1) if months and add_months(m, -1) >= months[0] else None,
            "next": add_months(m, 1) if add_months(m, 1) <= cur else None,
            "available": list(reversed(months))}


# --------------------------------------------------------------------------- patrimoine
def history(data: Data) -> list[dict]:
    cur = ym(data.today)
    out = []
    for m in month_range(data.first_month(), cur):
        d = data.today if m == cur else month_end(m)
        out.append({"month": m, "label": month_short(m) + " " + m[2:4], "value": store.euros(data.net_worth(d))})
    return out


def allocation(data: Data) -> list[dict]:
    buckets: dict[str, int] = defaultdict(int)
    by_account: dict[int, list[dict]] = defaultdict(list)
    for h in data.holdings:
        by_account[h["account_id"]].append(h)
    for acc in data.accounts:
        if acc["type"] == "credit":
            continue
        if by_account.get(acc["id"]):
            for h in by_account[acc["id"]]:
                buckets[h["asset_class"]] += max(h["value_cents"], 0)
        else:
            v = data.account_value(acc, data.today)
            if v > 0:
                buckets[store.ACCOUNT_DEFAULT_CLASS.get(acc["type"]) or "autres"] += v
    total = sum(buckets.values())
    return [{"id": k, "label": lbl, "value": store.euros(buckets.get(k, 0)),
             "share": (buckets.get(k, 0) / total) if total else 0}
            for k, lbl in store.ASSET_CLASSES.items() if buckets.get(k, 0) > 0]


def hero(data: Data) -> dict:
    now = data.net_worth(data.today)
    cur = ym(data.today)
    prev_end = data.net_worth(month_end(add_months(cur, -1)))
    year_ago = data.net_worth(month_end(add_months(cur, -12)))
    assets = sum(max(data.account_value(a, data.today), 0) for a in data.accounts)
    debts = sum(min(data.account_value(a, data.today), 0) for a in data.accounts)
    has_year = data.first_month() <= add_months(cur, -12)
    return {
        "value": store.euros(now), "assets": store.euros(assets), "debts": store.euros(debts),
        "delta_month": store.euros(now - prev_end),
        "delta_year": store.euros(now - year_ago) if has_year else None,
        "delta_year_pct": ((now / year_ago - 1) if has_year and year_ago > 0 else None),
    }


# --------------------------------------------------------------------------- indicateurs du mois
def kpis(data: Data, flows: dict, m: str) -> dict:
    f = flows.get(m) or _empty_flow()
    income, expenses = f["income"], f["expenses"]
    rate = (income - expenses) / income if income > 0 else None
    prev = _prev_months_with_data(flows, m)
    in_progress = m == ym(data.today)
    if prev:
        avg_exp = mean(flows[p]["expenses"] for p in prev)
    else:
        avg_exp = expenses if not in_progress else 0
    liquid = sum(max(data.account_value(a, data.today), 0) for a in data.accounts if a["type"] in LIQUID_TYPES)
    budget_total = sum(data.budgets.values())
    series = []
    for p in month_range(add_months(m, -5), m):
        fp = flows.get(p)
        series.append({"month": p, "label": month_short(p), "value": store.euros(fp["income"] - fp["expenses"]) if fp else 0})
    target = float(data.settings.get("objectif_epargne") or 0) / 100
    emergency_target = float(data.settings.get("fonds_urgence_mois") or 6)
    return {
        "income": store.euros(income), "expenses": store.euros(expenses), "savings": store.euros(f["savings"]),
        "cashflow": store.euros(income - expenses), "savings_rate": rate, "savings_target": target,
        "budget_total": store.euros(budget_total), "budget_left": store.euros(budget_total - expenses) if budget_total else None,
        "liquid": store.euros(liquid), "avg_expenses": store.euros(int(avg_exp)) if avg_exp else None,
        "emergency_months": (liquid / avg_exp) if avg_exp > 0 else None, "emergency_target": emergency_target,
        "cashflow_series": series, "count": f["count"], "in_progress": in_progress,
    }


def budgets(data: Data, flows: dict, m: str) -> list[dict]:
    """Budgets du mois ; « warning » seulement pendant le mois, quand il reste moins de 10 %."""
    by_cat = (flows.get(m) or _empty_flow())["by_cat"]
    in_progress = m == ym(data.today)
    rows = []
    for cat_id, b in data.budgets.items():
        if b <= 0:
            continue
        spent = max(by_cat.get(cat_id, 0), 0)
        pct = spent / b
        state = "over" if spent > b else "warning" if in_progress and 0.9 <= pct < 1 else "ok"
        rows.append({"category": cat_id, "label": cats.label(cat_id), "icon": cats.BY_ID[cat_id].icon,
                     "spent": store.euros(spent), "budget": store.euros(b), "remaining": store.euros(b - spent),
                     "pct": pct, "state": state})
    order = {"over": 0, "warning": 1, "ok": 2}
    rows.sort(key=lambda r: (order[r["state"]], -r["pct"]))
    return rows


def category_breakdown(data: Data, flows: dict, m: str) -> list[dict]:
    f = flows.get(m) or _empty_flow()
    prev = _prev_months_with_data(flows, m)
    total = max(f["expenses"], 0)
    rows = []
    for c in cats.CATEGORIES:
        if c.kind != "depense":
            continue
        cur = f["by_cat"].get(c.id, 0)
        avg = mean(flows[p]["by_cat"].get(c.id, 0) for p in prev) if prev else None
        budget = data.budgets.get(c.id)
        if not cur and not avg and not budget:
            continue
        rows.append({
            "category": c.id, "label": c.label, "icon": c.icon, "value": store.euros(cur),
            "share": (cur / total) if total > 0 and cur > 0 else 0,
            "avg": store.euros(int(avg)) if avg is not None else None,
            "delta": store.euros(int(cur - avg)) if avg is not None else None,
            "delta_pct": ((cur / avg - 1) if avg and avg > 0 else None),
            "budget": store.euros(budget) if budget else None,
        })
    rows.sort(key=lambda r: -(r["value"] or 0))
    return rows


def monthly_series(flows: dict, m: str, n: int = 12) -> list[dict]:
    out = []
    for p in month_range(add_months(m, -(n - 1)), m):
        f = flows.get(p) or _empty_flow()
        out.append({"month": p, "label": month_short(p), "year": p[:4], "income": store.euros(f["income"]),
                    "expenses": store.euros(f["expenses"]), "savings": store.euros(f["savings"]),
                    "net": store.euros(f["income"] - f["expenses"]), "count": f["count"]})
    return out


# --------------------------------------------------------------------------- abonnements
def subscriptions(data: Data) -> list[dict]:
    """Prélèvements réguliers : au moins 3 mois différents, environ tous les mois, montant stable,
    vu dans les 45 derniers jours. Le loyer et les retraits d'espèces n'en font pas partie."""
    since = (data.today - timedelta(days=400)).isoformat()
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in data.tx:
        if (t["date"] < since or t["amount_cents"] >= 0 or cats.kind(t["category"]) != "depense"
                or t["category"] in ("logement", "especes")):
            continue
        key = merchant_key(t["label"])
        if key:
            groups[key].append(t)
    out = []
    for key, items in groups.items():
        items.sort(key=lambda t: t["date"])
        months = {t["date"][:7] for t in items}
        if len(months) < 3 or len(items) > len(months) * 1.5:
            continue
        days = [date.fromisoformat(t["date"]) for t in items]
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        period = median(gaps)
        if not 25 <= period <= 35:
            continue
        amounts = [-t["amount_cents"] for t in items]
        mid = median(amounts)
        stable = sum(1 for a in amounts if abs(a - mid) <= max(0.15 * mid, 100)) / len(amounts)
        if stable < 0.7:
            continue
        last = items[-1]
        if (data.today - days[-1]).days > 45:
            continue
        amount = -last["amount_cents"]
        first_amount = amounts[0]
        change = amount - first_amount
        since_month = None
        if change and abs(change) >= 50 and abs(change) / max(first_amount, 1) >= 0.02:
            for t, a in zip(items, amounts):
                if a == amount:
                    since_month = t["date"][:7]
                    break
        else:
            change = 0
        out.append({
            "name": pretty_label(last["label"], 3), "key": key, "amount": store.euros(amount),
            "category": last["category"], "category_label": cats.label(last["category"]),
            "last_date": last["date"], "next_date": (days[-1] + timedelta(days=round(period))).isoformat(),
            "count": len(items), "change": store.euros(change),
            "since": month_label(since_month) if since_month else None,
        })
    out.sort(key=lambda s: -s["amount"])
    return out


# --------------------------------------------------------------------------- paris sportifs
def betting(data: Data) -> dict:
    since = (data.today - timedelta(days=365)).isoformat()
    rows = [t for t in data.tx if t["category"] == "paris" and t["date"] >= since]
    stakes = -sum(t["amount_cents"] for t in rows if t["amount_cents"] < 0)
    wins = sum(t["amount_cents"] for t in rows if t["amount_cents"] > 0)
    return {"stakes": store.euros(stakes), "wins": store.euros(wins), "net": store.euros(wins - stakes),
            "count": len(rows)}


# --------------------------------------------------------------------------- objectifs
def goals(data: Data) -> list[dict]:
    cur = ym(data.today)
    by_id = {a["id"]: a for a in data.accounts}
    out = []
    for g in data.goals:
        acc = by_id.get(g["account_id"]) if g["account_id"] else None
        saved = data.account_value(acc, data.today) if acc else g["saved_cents"]
        target = g["target_cents"]
        remaining = max(target - saved, 0)
        monthly = g["monthly_cents"]
        months_needed = math.ceil(remaining / monthly) if monthly > 0 and remaining > 0 else (0 if not remaining else None)
        eta = add_months(cur, months_needed) if months_needed is not None else None
        months_left = months_between(cur, g["deadline"]) if g["deadline"] else None
        needed_monthly = (remaining / months_left) if months_left and months_left > 0 else None
        if not remaining:
            status = "atteint"
        elif g["deadline"] and eta:
            status = "en avance" if eta < g["deadline"] else "dans les temps" if eta == g["deadline"] else "en retard"
        elif g["deadline"] and not monthly:
            status = "en retard" if months_left is not None and months_left <= 0 else "sans versement"
        else:
            status = "en cours"
        out.append({
            "id": g["id"], "name": g["name"], "target": store.euros(target), "saved": store.euros(saved),
            "remaining": store.euros(remaining), "pct": min(saved / target, 1) if target else 0,
            "monthly": store.euros(monthly), "deadline": g["deadline"],
            "deadline_label": month_label(g["deadline"]) if g["deadline"] else None,
            "eta": eta, "eta_label": month_label(eta) if eta else None, "months_needed": months_needed,
            "needed_monthly": store.euros(int(needed_monthly)) if needed_monthly else None, "status": status,
            "account_id": g["account_id"], "account_name": acc["name"] if acc else None,
            "saved_manual": store.euros(g["saved_cents"]),
        })
    return out


def independence(data: Data, flows: dict) -> dict:
    """Valeurs de départ du simulateur d'indépendance financière (modifiables dans l'interface)."""
    cur = ym(data.today)
    complete = [p for p in month_range(add_months(cur, -12), add_months(cur, -1)) if flows.get(p, {}).get("count")]
    recent = complete[-6:]
    expenses = mean(flows[p]["expenses"] for p in complete) if complete else 0
    saving = mean(flows[p]["income"] - flows[p]["expenses"] for p in recent) if recent else 0
    capital = sum(max(data.account_value(a, data.today), 0) for a in data.accounts if a["type"] != "immobilier")
    return {"annual_expenses": store.euros(int(expenses * 12)), "monthly_saving": store.euros(int(max(saving, 0))),
            "capital": store.euros(capital), "return_pct": float(data.settings.get("rendement_annuel") or 5),
            "withdrawal_pct": float(data.settings.get("taux_retrait") or 4), "months_used": len(complete)}


# --------------------------------------------------------------------------- analyse du mois
def insights(data: Data, flows: dict, m: str, budget_rows: list[dict], subs: list[dict], bet: dict) -> list[dict]:
    items: list[dict] = []
    f = flows.get(m)
    prev = _prev_months_with_data(flows, m)
    in_progress = m == ym(data.today)
    spikes, drops = [], []
    if f and prev:
        for cat_id in cats.EXPENSE_IDS:
            c = f["by_cat"].get(cat_id, 0)
            avg = mean(flows[p]["by_cat"].get(cat_id, 0) for p in prev)
            diff = c - avg
            if avg > 0 and diff >= 3000 and diff / avg >= 0.15:
                spikes.append((diff, cat_id, c, avg))
            if not in_progress and avg >= 5000 and -diff >= 3000 and -diff / avg >= 0.15:
                drops.append((-diff, cat_id, c, avg))
    span = f"{len(prev)} derniers mois" if len(prev) > 1 else "mois dernier"
    if spikes:
        diff, cat_id, c, avg = max(spikes)
        lbl = cats.label(cat_id)
        text = (f"{lbl} : {'déjà ' if in_progress else ''}+{(c / avg - 1) * 100:.0f} % par rapport à "
                f"{'ta moyenne des ' + span if len(prev) > 1 else 'le ' + span} ({fmt_eur(c)} contre {fmt_eur(avg)}).")
        goal = next((g for g in goals(data) if g["monthly"] and g["remaining"]), None)
        if goal:
            remaining, monthly = goal["remaining"] * 100, goal["monthly"] * 100
            faster = math.ceil(remaining / monthly) - math.ceil(remaining / (monthly + diff / 2))
            if faster >= 1:
                text += (f" En réduisant cet écart de moitié, ton objectif « {goal['name']} » serait atteint "
                         f"{faster} mois plus tôt.")
        items.append({"tone": "alerte", "title": f"{lbl} en hausse", "text": text, "category": cat_id})
    over = [b for b in budget_rows if b["state"] == "over"]
    if over:
        parts = ", ".join(f"{b['label']} (+{fmt_eur(-b['remaining'] * 100)})" for b in over[:4])
        items.append({"tone": "alerte", "title": "Budget dépassé" if len(over) == 1 else f"{len(over)} budgets dépassés",
                      "text": f"{parts}."})
    if f and f["income"] > 0 and not in_progress:
        rate = (f["income"] - f["expenses"]) / f["income"]
        target = float(data.settings.get("objectif_epargne") or 0) / 100
        if target and rate >= target:
            items.append({"tone": "bonne", "title": "Objectif d'épargne atteint",
                          "text": f"Taux d'épargne de {fmt_pct(rate)} en {month_label(m)}, au-dessus de ton objectif de "
                                  f"{fmt_pct(target)}."})
        elif target:
            missing = int(target * f["income"] - (f["income"] - f["expenses"]))
            items.append({"tone": "info", "title": "Épargne sous l'objectif",
                          "text": f"Taux d'épargne de {fmt_pct(rate)} en {month_label(m)} : il manquait "
                                  f"{fmt_eur(missing)} pour atteindre ton objectif de {fmt_pct(target)}."})
    if drops:
        diff, cat_id, c, avg = max(drops)
        items.append({"tone": "bonne", "title": f"{cats.label(cat_id)} en baisse",
                      "text": f"{cats.label(cat_id)} : \u2212{(1 - c / avg) * 100:.0f} % par rapport à "
                              f"{'ta moyenne des ' + span if len(prev) > 1 else 'le ' + span} ({fmt_eur(c)} contre "
                              f"{fmt_eur(avg)}).", "category": cat_id})
    for s in subs:
        if s["change"] and s["change"] > 0:
            items.append({"tone": "info", "title": f"{s['name']} a augmenté",
                          "text": f"{s['name']} : +{fmt_eur(s['change'] * 100, True)} par mois"
                                  f"{' depuis ' + s['since'] if s['since'] else ''} "
                                  f"(désormais {fmt_eur(s['amount'] * 100, True)})."})
            break
    if bet["count"] and bet["net"] < 0:
        items.append({"tone": "info", "title": "Paris sportifs",
                      "text": f"Bilan de {fmt_eur(bet['net'] * 100)} sur 12 mois ({fmt_eur(bet['stakes'] * 100)} misés, "
                              f"{fmt_eur(bet['wins'] * 100)} récupérés)."})
    if not items and f:
        items.append({"tone": "bonne", "title": "Mois maîtrisé",
                      "text": "Aucune catégorie ne s'écarte de tes habitudes, et aucun budget n'est dépassé."})
    return items


# --------------------------------------------------------------------------- pages
def overview(con: sqlite3.Connection, month: str | None = None, today: date | None = None) -> dict:
    data = load(con, today)
    flows = monthly_flows(data)
    m = pick_month(data, month)
    budget_rows = budgets(data, flows, m)
    subs = subscriptions(data)
    bet = betting(data)
    recent = store.list_transactions(con, limit=7)["items"]
    return {
        "month": month_info(data, m),
        "hero": hero(data),
        "history": history(data),
        "allocation": allocation(data),
        "kpis": kpis(data, flows, m),
        "budgets": budget_rows,
        "recent": recent,
        "insights": insights(data, flows, m, budget_rows, subs, bet),
        "betting": bet,
        "subscriptions": {"count": len(subs), "monthly": round(sum(s["amount"] for s in subs), 2),
                          "items": subs[:4], "increases": sum(1 for s in subs if s["change"] and s["change"] > 0)},
        "accounts": {"count": len(data.accounts),
                     "last_import": con.execute("SELECT MAX(created_at) FROM imports").fetchone()[0],
                     "unknown_balance": [a["name"] for a in data.accounts if not a["balance_known"]],
                     "top": sorted(({"name": a["name"], "institution": a["institution"],
                                     "type_label": store.ACCOUNT_TYPES.get(a["type"], a["type"]),
                                     "value": store.euros(data.account_value(a, data.today))} for a in data.accounts),
                                   key=lambda a: -abs(a["value"]))[:3]},
        "empty": not data.accounts,
    }


def spending(con: sqlite3.Connection, month: str | None = None, today: date | None = None) -> dict:
    data = load(con, today)
    flows = monthly_flows(data)
    m = pick_month(data, month)
    f = flows.get(m) or _empty_flow()
    return {
        "month": month_info(data, m),
        "summary": {"income": store.euros(f["income"]), "expenses": store.euros(f["expenses"]),
                    "savings": store.euros(f["savings"]), "net": store.euros(f["income"] - f["expenses"]),
                    "rate": ((f["income"] - f["expenses"]) / f["income"]) if f["income"] > 0 else None,
                    "count": f["count"]},
        "series": monthly_series(flows, m),
        "categories": category_breakdown(data, flows, m),
        "budgets": budgets(data, flows, m),
        "subscriptions": subscriptions(data),
    }


def investments(con: sqlite3.Connection, today: date | None = None) -> dict:
    data = load(con, today)
    cur = ym(data.today)
    rate = float(data.settings.get("rendement_annuel") or 5) / 100
    holdings = []
    total_holdings = sum(max(h["value_cents"], 0) for h in data.holdings) or 0
    for h in store.list_holdings(con):
        value = h["value_cents"]
        invested = h["invested_cents"]
        gain = value - invested if invested is not None else None
        fees_year = value * (h["fees_pct"] or 0) / 100
        cost20 = value * ((1 + rate) ** 20 - (1 + rate - (h["fees_pct"] or 0) / 100) ** 20)
        holdings.append({
            "id": h["id"], "account_id": h["account_id"], "account_name": h["account_name"], "name": h["name"],
            "code": h["code"], "asset_class": h["asset_class"], "class_label": store.ASSET_CLASSES[h["asset_class"]],
            "quantity": h["quantity"], "unit_price": h["unit_price"], "pru": h["pru"], "value": store.euros(value),
            "invested": store.euros(invested), "gain": store.euros(gain),
            "gain_pct": (gain / invested) if gain is not None and invested else None,
            "fees_pct": h["fees_pct"], "fees_year": store.euros(int(fees_year)), "cost20": store.euros(int(cost20)),
            "weight": (value / total_holdings) if total_holdings else 0, "updated_at": h["updated_at"],
        })
    alloc = allocation(data)
    total = sum(a["value"] for a in alloc)
    target = data.settings.get("allocation_cible") or {}
    target_sum = sum(float(v or 0) for v in target.values())
    rebalance = []
    if total and abs(target_sum - 100) < 0.5:
        current = {a["id"]: a["value"] for a in alloc}
        for cls, lbl in store.ASSET_CLASSES.items():
            t = float(target.get(cls) or 0) / 100
            have = current.get(cls, 0)
            drift = (have / total - t) * 100
            diff = t * total - have
            rebalance.append({"id": cls, "label": lbl, "target": t, "current": have / total, "drift": drift,
                              "amount": round(diff, 2), "act": abs(drift) >= 3})
    invest_accounts = [a for a in data.accounts if a["type"] in INVEST_TYPES]
    series = []
    for m in month_range(max(data.first_month(), add_months(cur, -24)), cur):
        d = data.today if m == cur else month_end(m)
        series.append({"month": m, "label": month_short(m) + " " + m[2:4],
                       "value": store.euros(sum(data.account_value(a, d) for a in invest_accounts))})
    invested_known = [h for h in holdings if h["invested"] is not None]
    return {
        "holdings": holdings,
        "accounts": [{"id": a["id"], "name": a["name"], "type": a["type"], "institution": a["institution"],
                      "value": store.euros(data.account_value(a, data.today)),
                      "lines": sum(1 for h in holdings if h["account_id"] == a["id"])}
                     for a in data.accounts if a["type"] not in ("courant", "credit")],
        "totals": {
            "value": round(sum(h["value"] for h in holdings), 2),
            "invested": round(sum(h["invested"] for h in invested_known), 2) if invested_known else None,
            "gain": round(sum(h["gain"] for h in invested_known), 2) if invested_known else None,
            "fees_year": round(sum(h["fees_year"] for h in holdings), 2),
            "cost20": round(sum(h["cost20"] for h in holdings), 2),
            "invest_accounts_value": store.euros(sum(data.account_value(a, data.today) for a in invest_accounts)),
        },
        "allocation": alloc, "target": target, "target_sum": target_sum, "rebalance": rebalance,
        "history": series, "rate_pct": rate * 100,
    }


def goals_page(con: sqlite3.Connection, today: date | None = None) -> dict:
    data = load(con, today)
    flows = monthly_flows(data)
    return {"goals": goals(data), "independence": independence(data, flows),
            "net_worth": store.euros(data.net_worth(data.today))}


def accounts_page(con: sqlite3.Connection, today: date | None = None) -> dict:
    data = load(con, today)
    rows = []
    for a in store.list_accounts(con):
        acc = next(x for x in data.accounts if x["id"] == a["id"])
        rows.append(a | {"value": store.euros(data.account_value(acc, data.today)),
                         "type_label": store.ACCOUNT_TYPES.get(a["type"], a["type"]),
                         "balance": store.euros(a["balance_cents"]),
                         "uses_transactions": data.uses_transactions(acc)})
    imports = [dict(r) for r in con.execute(
        "SELECT i.*, a.name AS account_name FROM imports i JOIN accounts a ON a.id = i.account_id "
        "ORDER BY i.id DESC LIMIT 10")]
    return {"accounts": rows, "imports": imports, "net_worth": store.euros(data.net_worth(data.today))}
