import pytest

from patrimoine.categories import Categorizer, Rule
from patrimoine.textutil import merchant_key, pretty_label, suggested_pattern

cz = Categorizer()


@pytest.mark.parametrize("label, amount, expected", [
    ("CB UBER EATS PARIS", -2490, "restaurants"),
    ("CB UBER TRIP", -1590, "transport"),                         # Uber seul : transport
    ("VIR SEPA RECU /DE ACME SAS /MOTIF SALAIRE NOV", 351400, "salaire"),
    ("CB WINAMAX", -2000, "paris"),
    ("VIR SEPA RECU /DE WINAMAX SAS", 8000, "paris"),             # gains : même catégorie que les mises
    ("CB PHARMACIE DU MARCHE", -1290, "sante"),                   # « pharmacie » l'emporte sur « marché »
    ("PRLV SEPA FREE MOBILE", -1999, "factures"),
    ("CB AMAZON PRIME FR", -699, "abonnements"),
    ("CB AMAZON MKTP FR", -4599, "shopping"),
    ("VIR SEPA EMIS VERS LIVRET A", -20000, "epargne"),
    ("RETRAIT DAB BNP PARIS", -4000, "especes"),
    ("PRLV SEPA DGFIP IMPOT", -18600, "impots"),
    ("CB SUPER U", -3400, "courses"),
    ("VIR SEPA EMIS VERS JEAN DUPONT", -5000, "autres"),          # inconnu : autres dépenses
    ("VIR SEPA RECU /DE JEAN DUPONT", 2500, "revenus"),           # inconnu crédit : autres revenus
])
def test_default_rules(label, amount, expected):
    assert cz.categorize(label, amount)[0] == expected


def test_salary_word_only_counts_for_credits():
    assert cz.categorize("REGULARISATION SALAIRE", -5000)[0] != "salaire"


def test_user_rule_wins_and_is_marked():
    c = Categorizer([Rule("MONOPRIX", "restaurants", user=True)])
    assert c.categorize("CB MONOPRIX PARIS 15", -1200) == ("restaurants", "regle")


def test_prefix_pattern():
    c = Categorizer([Rule("BOULANG*", "restaurants", user=True)])
    assert c.categorize("CB BOULANGERIE DUPAIN", -320)[0] == "restaurants"


def test_whole_word_matching():
    assert cz.categorize("CB BARBIER DU COIN", -2000)[0] != "restaurants"   # « BAR » n'est pas « BARBIER »


def test_bank_category_used_as_fallback():
    assert cz.categorize("CB XYZ SARL 1234", -1500, "Alimentation")[0] == "courses"
    assert cz.categorize("VIR ACME", 300000, "Salaires")[0] == "salaire"


@pytest.mark.parametrize("label, key, pretty", [
    ("CARTE X1234 13/03 MONOPRIX PARIS 15", "MONOPRIX PARIS", "Monoprix Paris"),
    ("PRLV SEPA FREE MOBILE", "FREE MOBILE", "Free Mobile"),
    ("CB NETFLIX.COM", "NETFLIX COM", "Netflix.com"),
    ("VIR SEPA RECU /DE ACME SAS /MOTIF SALAIRE NOV", "ACME SAS", "Acme SAS Salaire"),
    ("PAIEMENT PAR CARTE X1234 MONOPRIX 26/11", "MONOPRIX", "Monoprix"),
])
def test_label_cleaning(label, key, pretty):
    assert merchant_key(label) == key
    assert pretty_label(label) == pretty


def test_suggested_pattern():
    assert suggested_pattern("CB UBER EATS PARIS") == "UBER EATS"
    assert suggested_pattern("CARTE X1234 MONOPRIX PARIS 15") == "MONOPRIX"
