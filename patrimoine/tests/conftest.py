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


TEST_PIN = "482915"


@pytest.fixture(autouse=True)
def fresh_lock(monkeypatch):
    """Verrou remis à zéro à chaque test, avec un argon2id allégé (le vrai réglage est vérifié dans test_verrou)."""
    from argon2 import PasswordHasher
    from patrimoine import verrou
    monkeypatch.setattr(verrou, "HASHER", PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1))
    verrou.close_all_sessions()
    verrou.invalidate_policy()
    yield
    verrou.close_all_sessions()
    verrou.invalidate_policy()


def unlock(c, pin: str = TEST_PIN) -> dict:
    """Premier lancement : crée le code PIN et garde le jeton de session pour les requêtes suivantes."""
    r = c.post("/api/verrou/creer", json={"pin": pin, "confirmation": pin})
    assert r.status_code == 200, r.text
    c.headers["Authorization"] = f"Bearer {r.json()['token']}"
    return r.json()


@pytest.fixture
def anon(home):
    """Client qui n'a pas déverrouillé l'application."""
    from fastapi.testclient import TestClient
    from patrimoine.web.api import app
    with TestClient(app, base_url="http://localhost:8502") as c:
        yield c


@pytest.fixture
def client(anon):
    unlock(anon)
    return anon
