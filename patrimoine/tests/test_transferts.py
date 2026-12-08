"""Virements entre ses propres comptes : ni dépense ni revenu. Noms et banques fictifs."""
from datetime import date

from conftest import TODAY
from patrimoine import analytics, store
from patrimoine.importers.csvbank import Row


def account(con, name, institution, kind="courant"):
    return store.create_account(con, name, institution, kind, 0, on=date(2026, 10, 1))


def add(con, account_id, day, label, cents, extra=""):
    store.import_rows(con, account_id, [Row(day, label, extra, cents, None, "")])


def tx(con, label):
    return con.execute("SELECT category, category_source FROM transactions WHERE label = ?", (label,)).fetchone()


def flows(con, month="2026-11"):
    return analytics.monthly_flows(analytics.load(con, TODAY))[month]


def test_transfer_between_two_banks_is_neither_income_nor_expense(con):
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    add(con, lbp, "2026-11-03", "VIREMENT POUR M JEAN DUPONT", -20000)
    add(con, ca, "2026-11-04", "VIR SEPA RECU /DE M. JEAN DUPONT", 20000)
    add(con, ca, "2026-11-05", "CB CARREFOUR MARKET", -4590)
    assert tuple(tx(con, "VIREMENT POUR M JEAN DUPONT")) == ("virements", "transfert")
    assert tuple(tx(con, "VIR SEPA RECU /DE M. JEAN DUPONT")) == ("virements", "transfert")
    f = flows(con)
    assert f["income"] == 0 and f["expenses"] == 4590           # seules les courses comptent


def test_card_top_up_of_an_online_bank(con):
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    rev = account(con, "Jean Dupont", "Revolut")
    add(con, ca, "2026-11-07", "CB REVOLUT**1234 06/11", -5000)        # la banque de l'autre compte est citée
    add(con, rev, "2026-11-06", "Top-Up by *1234", 5000)
    assert tx(con, "CB REVOLUT**1234 06/11")["category"] == "virements"
    assert tx(con, "Top-Up by *1234")["category"] == "virements"


def test_same_amount_is_not_enough(con):
    """Une dépense par carte et le virement d'un ami du même montant ne sont pas un virement interne."""
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    add(con, ca, "2026-11-10", "CB FNAC PARIS", -5000)
    add(con, lbp, "2026-11-10", "VIR SEPA RECU /DE PAUL MARTIN", 5000)
    assert tx(con, "CB FNAC PARIS")["category_source"] == "auto"
    assert tx(con, "VIR SEPA RECU /DE PAUL MARTIN")["category"] == "revenus"


def test_too_far_apart_is_not_a_pair(con):
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    add(con, lbp, "2026-11-01", "VIREMENT POUR M JEAN DUPONT", -7000)
    add(con, ca, "2026-11-12", "VIR SEPA RECU /DE M. JEAN DUPONT", 7000)
    assert tx(con, "VIREMENT POUR M JEAN DUPONT")["category_source"] != "transfert"


def test_saving_from_the_current_account_stays_saving(con):
    courant = account(con, "JEAN DUPONT", "La Banque Postale")
    livret = account(con, "LIVRET A JEAN DUPONT", "La Banque Postale", "epargne")
    add(con, courant, "2026-11-15", "VIREMENT VERS LIVRET A", -30000)
    add(con, livret, "2026-11-15", "VIREMENT RECU COMPTE CHEQUES", 30000)
    assert tx(con, "VIREMENT VERS LIVRET A")["category"] == "epargne"            # taux d'épargne juste
    assert tx(con, "VIREMENT RECU COMPTE CHEQUES")["category"] == "virements"   # pas compté deux fois
    f = flows(con)
    assert f["savings"] == 30000 and f["income"] == 0 and f["expenses"] == 0


def test_manual_choices_and_user_rules_are_kept(con):
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    store.add_rule(con, "LOYER", "logement")
    add(con, lbp, "2026-11-02", "VIREMENT LOYER JEAN DUPONT", -60000)       # règle de l'utilisateur
    add(con, ca, "2026-11-02", "VIR SEPA RECU /DE M. JEAN DUPONT", 60000)
    assert tuple(tx(con, "VIREMENT LOYER JEAN DUPONT")) == ("logement", "regle")
    add(con, lbp, "2026-11-20", "VIREMENT POUR M JEAN DUPONT", -1500)
    add(con, ca, "2026-11-20", "VIR RECU M JEAN DUPONT", 1500)
    tid = con.execute("SELECT id FROM transactions WHERE label = 'VIR RECU M JEAN DUPONT'").fetchone()[0]
    store.update_transaction(con, tid, category="revenus")                   # corrigée à la main
    store.link_internal_transfers(con)
    assert tuple(tx(con, "VIR RECU M JEAN DUPONT")) == ("revenus", "manuel")


def test_removing_one_side_restores_the_usual_category(con):
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    add(con, lbp, "2026-11-03", "VIREMENT POUR M JEAN DUPONT", -20000)
    add(con, ca, "2026-11-04", "VIR SEPA RECU /DE M. JEAN DUPONT", 20000)
    store.delete_account(con, ca)
    assert tuple(tx(con, "VIREMENT POUR M JEAN DUPONT")) == ("autres", "auto")


def test_recategorizing_keeps_transfers(con):
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    add(con, lbp, "2026-11-03", "VIREMENT POUR M JEAN DUPONT", -20000)
    add(con, ca, "2026-11-04", "VIR SEPA RECU /DE M. JEAN DUPONT", 20000)
    store.add_rule(con, "NETFLIX", "abonnements")                             # reclasse tout le reste
    assert tx(con, "VIREMENT POUR M JEAN DUPONT")["category"] == "virements"
    assert tx(con, "VIR SEPA RECU /DE M. JEAN DUPONT")["category"] == "virements"


def test_existing_data_is_reclassified(con):
    """Données déjà en base avant cette version (classées revenus/autres) : un passage suffit."""
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    for acc, day, label, cents, cat in ((lbp, "2026-11-03", "VIREMENT POUR M JEAN DUPONT", -20000, "autres"),
                                        (ca, "2026-11-04", "VIR SEPA RECU /DE M. JEAN DUPONT", 20000, "revenus")):
        con.execute("INSERT INTO transactions(account_id, date, label, amount_cents, category, category_source, "
                    "dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, 'auto', ?, '2026-11-05')", (acc, day, label, cents, cat, label))
    con.commit()
    assert store.link_internal_transfers(con) == 2
    assert flows(con)["income"] == 0 and flows(con)["expenses"] == 0
    assert store.link_internal_transfers(con) == 0                            # rien de plus au second passage


def test_nearest_candidates_first_within_the_window():
    days = [1, 2, 3, 10, 11]
    assert store._nearest(days, 5, 5, 2) == [2, 1]                # 3 (2 jours), puis 2 (3 jours)
    assert store._nearest(days, 5, 5, 10) == [2, 1, 0, 3]         # 11 est à 6 jours : hors fenêtre
    assert store._nearest([4, 8], 6, 5, 10) == [1, 0]             # égalité : la plus tardive d'abord
    assert store._nearest([], 6, 5, 10) == []


def test_noise_on_the_same_account_does_not_hide_the_transfer(con):
    """Des dizaines d'entrées du même montant sur le compte d'origine n'empêchent pas de trouver l'autre côté."""
    lbp = account(con, "MONSIEUR DUPONT JEAN", "La Banque Postale")
    ca = account(con, "JEAN DUPONT", "Crédit Agricole du Centre")
    store.import_rows(con, lbp, [Row("2026-11-03", f"VIR RECU REMBOURSEMENT {i}", "", 20000, None, "") for i in range(40)])
    add(con, lbp, "2026-11-03", "VIREMENT POUR M JEAN DUPONT", -20000)
    add(con, ca, "2026-11-04", "VIR SEPA RECU /DE M. JEAN DUPONT", 20000)
    assert tuple(tx(con, "VIREMENT POUR M JEAN DUPONT")) == ("virements", "transfert")


def test_crafted_statements_stay_fast(con):
    """Relevés piégés : des milliers de virements identiques le même jour. Avant, le travail était quadratique
    (3 000 + 3 000 lignes : plus de 30 s et près de 1 Go) ; il est maintenant proportionnel au nombre de lignes."""
    import time
    a = account(con, "A", "Banque A")
    b = account(con, "B", "Banque B")
    rows = [(a, "2026-11-02", "VIR SEPA EMIS", -100, f"d{i}") for i in range(3000)]
    rows += [(b, "2026-11-02", "VIR SEPA RECU", 100, f"c{i}") for i in range(3000)]
    con.executemany("INSERT INTO transactions(account_id, date, label, extra, amount_cents, category, category_source, "
                    "dedupe_key, created_at) VALUES (?, ?, ?, '', ?, 'autres', 'auto', ?, '2026-11-02')", rows)
    con.commit()
    start = time.perf_counter()
    changed = store.link_internal_transfers(con)
    assert time.perf_counter() - start < 5
    pairs = con.execute("SELECT SUM(amount_cents < 0), SUM(amount_cents > 0) FROM transactions "
                        "WHERE category_source = 'transfert'").fetchone()
    assert changed > 0 and pairs[0] == pairs[1] == changed // 2     # des paires complètes, jamais un côté seul
    assert store.link_internal_transfers(con) == 0                 # stable au passage suivant (démarrage)
