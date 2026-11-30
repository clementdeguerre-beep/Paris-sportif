from datetime import date
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
TODAY = date(2026, 11, 29)       # date fixe : les calculs ne dépendent pas du jour où l'on lance les tests


def fixture_bytes(name: str) -> bytes:
    data = (FIXTURES / name).read_bytes()
    if name in ("credit_agricole.csv", "lcl.csv"):       # ces banques exportent en Windows-1252
        data = data.decode("utf-8").encode("cp1252")
    return data


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("PATRIMOINE_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("PATRIMOINE_NO_AUTOSYNC", "1")
    return tmp_path / "data"


@pytest.fixture
def con(home):
    from patrimoine import db
    c = db.connect()
    yield c
    c.close()


@pytest.fixture
def demo_con(con):
    from patrimoine.demo import load_demo
    load_demo(con, TODAY)
    return con


@pytest.fixture
def client(home):
    from fastapi.testclient import TestClient
    from patrimoine.web.api import app
    with TestClient(app, base_url="http://localhost:8502") as c:
        yield c
