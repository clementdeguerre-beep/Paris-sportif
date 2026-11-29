from datetime import date

from conftest import TODAY, fixture_bytes
from patrimoine import analytics, store
from patrimoine.importers import csvbank


def test_overview_on_demo(demo_con):
    ov = analytics.overview(demo_con, today=TODAY)
    assert ov["month"]["id"] == "2026-11" and ov["month"]["in_progress"]
    assert 150_000 < ov["hero"]["value"] < 220_000
    assert abs(sum(a["share"] for a in ov["allocation"]) - 1) < 1e-9
    assert [a["id"] for a in ov["allocation"]] == ["actions", "obligations", "epargne", "crypto", "liquidites"]
    assert len(ov["history"]) == 13 and ov["history"][-1]["value"] == ov["hero"]["value"]
    k = ov["kpis"]
    assert k["income"] > 3000 and 0.1 < k["savings_rate"] < 0.5
    assert k["emergency_months"] > 6
    # restaurants en hausse ce mois-ci dans la démo : alerte et budget dépassé
    assert ov["insights"][0]["category"] == "restaurants"
    assert any(b["category"] == "restaurants" and b["state"] == "over" for b in ov["budgets"])
    assert ov["betting"]["count"] > 0 and ov["betting"]["net"] < 0


def test_subscriptions_detect_price_increase(demo_con):
    subs = {s["key"]: s for s in analytics.subscriptions(analytics.load(demo_con, TODAY))}
    assert "NETFLIX COM" in subs and subs["NETFLIX COM"]["amount"] == 13.49
    assert subs["CANAL"]["change"] == 2.0 and subs["CANAL"]["since"]
    assert not any("LOYER" in k or "LILAS" in k for k in subs)          # le loyer n'est pas un abonnement
    assert not any("MONOPRIX" in k for k in subs)                       # les courses non plus


def test_month_choice():
    data = analytics.Data(date(2026, 12, 3), [], [{"id": 1, "account_id": 1, "date": "2026-11-28", "label": "x",
                                                   "extra": "", "amount_cents": -100, "category": "autres"},
                                                  {"id": 2, "account_id": 1, "date": "2026-12-01", "label": "x",
                                                   "extra": "", "amount_cents": -100, "category": "autres"}],
                          {}, [], {}, {}, [])
    assert analytics.pick_month(data) == "2026-11"          # début de mois : le mois dernier, complet
    data.today = date(2026, 12, 15)
    assert analytics.pick_month(data) == "2026-12"
    assert analytics.pick_month(data, "2026-06") == "2026-06"
    assert analytics.pick_month(data, "n'importe quoi") == "2026-12"


def test_balance_history_from_anchor(con):
    acc = store.create_account(con, "Courant", "Banque", "courant", None, on=TODAY)
    res = csvbank.parse(fixture_bytes("boursorama.csv"))
    store.import_rows(con, acc, res.rows, balance_cents=res.balance_cents)
    data = analytics.load(con, TODAY)
    a = data.accounts[0]
    assert data.account_value(a, date(2026, 11, 27)) == 123456          # ancre : solde du fichier
    assert data.account_value(a, date(2026, 11, 26)) == 123456 + 2345    # avant le paiement Monoprix
    assert data.account_value(a, date(2026, 11, 1)) == 123456 - (351400 - 2345 - 1999 - 850 - 850)


def test_reimport_skips_duplicates_but_keeps_same_day_twins(con):
    acc = store.create_account(con, "Courant", "Banque", "courant", None, on=TODAY)
    rows = csvbank.parse(fixture_bytes("boursorama.csv")).rows
    first = store.import_rows(con, acc, rows)
    assert first["added"] == 5                       # les deux cafés identiques du 24/11 sont gardés
    again = store.import_rows(con, acc, rows)
    assert again["added"] == 0 and again["duplicates"] == 5
    assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 5


def test_rule_recategorizes_but_respects_manual_choice(con):
    acc = store.create_account(con, "Courant", "", "courant", 0, on=TODAY)
    rows = csvbank.parse(fixture_bytes("boursorama.csv")).rows
    store.import_rows(con, acc, rows)
    ids = [r["id"] for r in con.execute("SELECT id FROM transactions WHERE label LIKE '%COMPTOIR%' ORDER BY id")]
    store.update_transaction(con, ids[0], category="loisirs")                 # correction à la main
    out = store.add_rule(con, "LE COMPTOIR", "restaurants")
    assert out["updated"] == 0 or out["updated"] == 1
    cats = [r["category"] for r in con.execute("SELECT category FROM transactions WHERE label LIKE '%COMPTOIR%' ORDER BY id")]
    assert cats == ["loisirs", "restaurants"]


def test_goals_and_independence(demo_con):
    page = analytics.goals_page(demo_con, today=TODAY)
    goals = {g["name"]: g for g in page["goals"]}
    assert goals["Voyage au Japon"]["status"] in ("dans les temps", "en avance")
    assert goals["Apport immobilier"]["status"] == "en retard"
    assert goals["Fonds d'urgence"]["account_name"] == "LDDS"
    fi = page["independence"]
    assert fi["annual_expenses"] > 20_000 and fi["monthly_saving"] > 0


def test_investments_rebalance(demo_con):
    inv = analytics.investments(demo_con, today=TODAY)
    assert inv["target_sum"] == 100
    acts = {r["id"]: r for r in inv["rebalance"] if r["act"]}
    assert acts["obligations"]["amount"] > 0 and acts["crypto"]["amount"] < 0
    assert inv["totals"]["fees_year"] > 0 and inv["totals"]["gain"] > 0
    assert len(inv["history"]) == 13


def test_credit_account_is_a_debt(con):
    store.create_account(con, "Prêt auto", "Banque", "credit", 520000, on=TODAY)
    store.create_account(con, "Livret A", "Banque", "epargne", 1000000, on=TODAY)
    hero = analytics.hero(analytics.load(con, TODAY))
    assert hero["value"] == 4800 and hero["debts"] == -5200


def test_fmt_eur():
    assert analytics.fmt_eur(123456) == "1 235 €"
    assert analytics.fmt_eur(2840) == "28,40 €"
    assert analytics.fmt_eur(-39228) == "−392 €"
