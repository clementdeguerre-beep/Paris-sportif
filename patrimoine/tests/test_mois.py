"""Mois demandés dans l'adresse (?month=) : A6-05.

Avant : « 9999-12 » ou des chiffres non ASCII (« ٢٠٢٥-٠١ », « ２０２５-０１ ») passaient la vérification. La suite des
mois ne s'arrêtait plus (« 10000-01 » vient avant « 9999-12 » dans l'ordre alphabétique, et les chiffres ASCII avant
tous les autres) : une seule requête faisait tourner l'application sans fin et épuisait la mémoire.
"""
import pytest

from patrimoine import analytics

IMPOSSIBLE = ["9999-12", "٢٠٢٥-٠١", "２０２５-０１", "𝟐𝟎𝟐𝟓-01", "0000-01", "1899-12", "2201-01", "2025-1２"]


@pytest.fixture
def budget(monkeypatch):
    """Garde-fou du test : plus de 100 000 mois parcourus pour une page, c'est une boucle sans fin."""
    calls, real = [0], analytics.add_months

    def counted(m, k):
        calls[0] += 1
        if calls[0] > 100_000:
            raise RuntimeError("boucle sans fin sur les mois")
        return real(m, k)

    monkeypatch.setattr(analytics, "add_months", counted)
    return calls


@pytest.mark.parametrize("path", ["/api/overview", "/api/spending", "/api/transactions"])
@pytest.mark.parametrize("month", IMPOSSIBLE)
def test_impossible_months_are_refused_at_once(client, budget, path, month):
    r = client.get(path, params={"month": month})
    assert r.status_code == 422 and "month" in r.json()["detail"], r.text


@pytest.mark.parametrize("month", ["1900-01", "2026-11", "2200-12"])
def test_possible_months_still_work(client, budget, month):
    client.post("/api/demo", json={})
    for path in ("/api/overview", "/api/spending", "/api/transactions"):
        assert client.get(path, params={"month": month}).status_code == 200, path


@pytest.mark.parametrize("month", IMPOSSIBLE)
def test_the_analysis_itself_never_loops(client, budget, month):
    """Même appelée sans passer par l'API (ligne de commande, autre route), l'analyse ne boucle pas : un mois
    impossible est remplacé par le mois choisi d'office."""
    from patrimoine import db
    data = analytics.overview(db.connect(), month)
    assert data["month"]["id"] != month


def test_month_ranges_are_bounded(budget):
    assert analytics.month_range("2025-11", "2026-02") == ["2025-11", "2025-12", "2026-01", "2026-02"]
    assert analytics.month_range("2026-02", "2025-11") == []
    assert analytics.month_range("1899-08", "1900-01")[0] == "1899-08"      # 6 mois avant le premier mois possible
    for a, b in [("1900-01", "9999-12"), ("9999-07", "10000-01"), ("2024-08", "𝟐𝟎𝟐𝟓-01"), ("2025-1２", "2025-12")]:
        with pytest.raises(ValueError):
            analytics.month_range(a, b)
