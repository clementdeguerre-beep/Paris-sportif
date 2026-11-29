"""Lecture des relevés : un fichier par modèle de banque, plus les cas limites."""
import pytest

from conftest import fixture_bytes
from patrimoine.importers import csvbank


def amounts(res):
    return [r.amount_cents for r in res.rows]


@pytest.mark.parametrize("name, institution, expected", [
    ("boursorama.csv", "Boursorama", [-2345, 351400, -1999, -850, -850]),
    ("credit_agricole.csv", "Crédit Agricole", [-2345, 351400, -1999]),
    ("societe_generale.csv", "Société Générale", [-2345, 351400, -1999]),
    ("banque_postale.csv", "La Banque Postale", [-2345, 351400, -1999]),
    ("caisse_epargne.csv", "Caisse d'Épargne / Banque Populaire", [-2345, 351400]),
    ("fortuneo.csv", "Fortuneo", [-2345, 351400]),
    ("n26.csv", "N26", [-2345, 351400]),
    ("lcl.csv", "", [-2345, 351400, -1999]),
])
def test_bank_formats(name, institution, expected):
    res = csvbank.parse(fixture_bytes(name))
    assert res.warnings == []
    assert res.institution == institution
    assert amounts(res) == expected
    assert res.rows[0].date.startswith("2026-11-2")


def test_boursorama_details():
    res = csvbank.parse(fixture_bytes("boursorama.csv"))
    assert res.encoding == "UTF-8" and res.delimiter == ";" and res.decimal == ","
    assert res.rows[0].label == "CARTE 26/11/26 MONOPRIX CB*1234"
    assert res.rows[0].bank_category == "Alimentation"          # catégorie, pas categoryParent
    assert res.balance_cents == 123456
    assert res.date_min == "2026-11-24" and res.date_max == "2026-11-27"


def test_credit_agricole_preamble_multiline_and_cp1252():
    res = csvbank.parse(fixture_bytes("credit_agricole.csv"))
    assert res.encoding == "Windows-1252"
    assert res.header_row is not None and res.header_row > 0
    assert res.rows[0].label == "PAIEMENT PAR CARTE X1234 MONOPRIX 26/11"   # libellé sur deux lignes recollé
    assert res.balance_cents == 123456 and res.balance_source == "en-tête du fichier"


def test_societe_generale_keeps_detail():
    res = csvbank.parse(fixture_bytes("societe_generale.csv"))
    assert res.rows[1].label == "VIR RECU ACME SAS"
    assert "SALAIRE" in res.rows[1].extra


def test_banque_postale_takes_euros_not_francs():
    res = csvbank.parse(fixture_bytes("banque_postale.csv"))
    assert res.columns[res.mapping.amount] == "Montant(EUROS)"
    assert res.balance_cents == 123456


def test_caisse_epargne_prefers_operation_date_and_simple_label():
    res = csvbank.parse(fixture_bytes("caisse_epargne.csv"))
    assert res.rows[0].date == "2026-11-26"        # « Date operation », pas la date de comptabilisation
    assert res.rows[0].label == "MONOPRIX" and res.rows[0].extra == "CB MONOPRIX FACT 261126"
    assert res.rows[1].bank_category == "Salaires"  # sous-catégorie, la plus précise


def test_revolut_fees_states_and_balance():
    res = csvbank.parse(fixture_bytes("revolut.csv"))
    assert res.institution == "Revolut" and res.delimiter == "," and res.decimal == "."
    assert amounts(res) == [-2345, 50000, -10050]   # frais déduits, PENDING et REVERTED ignorés
    assert res.skipped == 2
    assert res.balance_cents == 137605              # solde de l'opération la plus récente
    assert res.rows[0].date == "2026-11-25"         # date de début (heure ignorée)


def test_n26_label_and_reference():
    res = csvbank.parse(fixture_bytes("n26.csv"))
    assert res.rows[1].label == "ACME SAS" and res.rows[1].extra == "Salaire novembre"


def test_headerless_file_guessed_from_values():
    res = csvbank.parse(fixture_bytes("lcl.csv"))
    assert res.header_row is None and res.format == "Fichier sans en-tête"
    assert res.rows[0].label == "CB MONOPRIX 26/11/26"
    assert res.skipped == 1                         # la ligne « Solde final » sans date


def test_manual_mapping_overrides_detection():
    res = csvbank.parse(fixture_bytes("fortuneo.csv"), {"date": 1, "label": 2, "debit": 3, "credit": 4})
    assert res.mapping.date == 1 and len(res.rows) == 2


def test_missing_columns_gives_warning_not_crash():
    res = csvbank.parse("Nom;Ville\nDupont;Paris\nMartin;Lyon\n".encode())
    assert res.rows == [] and res.warnings


@pytest.mark.parametrize("data, message", [
    (b"", "vide"),
    (b"PK\x03\x04xxxx", "Excel"),
    (b"<html><body>Session expiree</body></html>", "page web"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", "xls"),
])
def test_rejected_files(data, message):
    with pytest.raises(csvbank.ImportProblem, match=message):
        csvbank.parse(data)


@pytest.mark.parametrize("text, decimal, value", [
    ("-1 234,56", ",", -1234.56), ("1.234,56", ",", 1234.56), ("-23.45", ".", -23.45), ("12,50 €", ",", 12.5),
    ("+3514,00", ",", 3514.0), ("(12,00)", ",", -12.0), ("12,50-", ",", -12.5), ("1 234,5", ",", 1234.5),
    ("−45,00", ",", -45.0), ("abc", ",", None), ("", ",", None), ("1,234.56", ".", 1234.56),
])
def test_parse_amount(text, decimal, value):
    assert csvbank.parse_amount(text, decimal) == value


@pytest.mark.parametrize("text, iso", [
    ("14/03/2024", "2024-03-14"), ("14/03/24", "2024-03-14"), ("2024-03-14 10:23:45", "2024-03-14"),
    ("14.03.2024", "2024-03-14"), ("20240314", "2024-03-14"), ("31/02/2024", None), ("Solde", None),
])
def test_parse_date(text, iso):
    d = csvbank.parse_date(text)
    assert (d.isoformat() if d else None) == iso


def test_us_date_order_detected():
    assert csvbank.detect_date_order(["03/14/2024", "03/02/2024"]) == "mdy"
    assert csvbank.detect_date_order(["14/03/2024", "02/03/2024"]) == "dmy"


def test_ofx_banque_postale():
    res = csvbank.parse(fixture_bytes("banque_postale.ofx"))
    assert res.format == "Fichier OFX" and res.warnings == []
    assert amounts(res) == [-2345, 351400, -1999]            # virgule décimale acceptée
    assert res.rows[0].label == "ACHAT CB MONOPRIX 26.11.26" and res.rows[0].extra == "CARTE NUMERO 123"
    assert res.rows[1].date == "2026-11-26"
    assert res.balance_cents == 123456 and res.balance_source == "fichier OFX"


def test_xlsx_credit_agricole():
    import io
    from datetime import datetime
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Téléchargement du 28/11/2026"])
    ws.append([])
    ws.append(["Date", "Libellé", "Débit euros", "Crédit euros"])
    ws.append([datetime(2026, 11, 27), "PAIEMENT PAR CARTE\nX1234 MONOPRIX 26/11", 23.45, None])
    ws.append([datetime(2026, 11, 26), "VIREMENT EN VOTRE FAVEUR ACME SAS SALAIRE", None, 3514])
    buf = io.BytesIO()
    wb.save(buf)
    res = csvbank.parse(buf.getvalue())
    assert res.encoding == "Excel (.xlsx)" and res.institution == "Crédit Agricole"
    assert amounts(res) == [-2345, 351400]
    assert res.rows[0].date == "2026-11-27" and res.rows[0].label == "PAIEMENT PAR CARTE X1234 MONOPRIX 26/11"


def test_broken_zip_is_explained():
    with pytest.raises(csvbank.ImportProblem, match="Excel illisible"):
        csvbank.parse(b"PK\x03\x04 pas vraiment un classeur")


def test_revolut_keeps_main_product_and_euros():
    res = csvbank.parse(fixture_bytes("revolut_mixte.csv"))
    assert amounts(res) == [-2345, -20000, -1890]        # épargne et dollars écartés
    assert len(res.notes) == 2 and res.warnings == []
    assert res.balance_cents == 75765
