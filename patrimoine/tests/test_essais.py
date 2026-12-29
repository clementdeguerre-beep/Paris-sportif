"""Essais de code (invariant I3) : chaque essai de PIN ou de code de secours est compté AVANT d'être vérifié.

Ce qui est attaqué ici : un programme qui empêche Patrimoine d'écrire verrou.sqlite (il le tient ouvert en écriture,
le disque est plein, le fichier est passé en lecture seule) ou qui l'arrête brutalement pendant la vérification.
Un essai qui ne peut pas être compté n'est pas vérifié : sinon les essais deviendraient illimités.
"""
import contextlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_PIN, unlock
from patrimoine import coffre, db, verrou
from test_coffre import restart
from test_verrou import WRONG_PIN, locked_out


@contextlib.contextmanager
def held_lock_file(monkeypatch):
    """Un autre programme tient verrou.sqlite en écriture : les lectures passent (journal WAL), toute écriture
    échoue (« database is locked »), comme avec un disque plein ou un fichier en lecture seule."""
    holder = sqlite3.connect(db.auth_path(), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    real = db.connect_auth

    def connect():
        con = real()
        con.execute("PRAGMA busy_timeout = 0")          # pas d'attente de 10 s à chaque écriture refusée
        return con

    monkeypatch.setattr(db, "connect_auth", connect)
    try:
        yield
    finally:
        monkeypatch.setattr(db, "connect_auth", real)
        holder.execute("ROLLBACK")
        holder.close()


def count_derivations(monkeypatch) -> list:
    """Chaque calcul argon2id (vérification d'un code) est noté."""
    calls, real = [], verrou._derive
    monkeypatch.setattr(verrou, "_derive", lambda *a: (calls.append(1), real(*a))[1])
    return calls


@pytest.fixture
def server(home):
    """Comme le vrai serveur : une erreur interne devient une réponse 500 au lieu de remonter dans le test."""
    from patrimoine.web.api import app
    with TestClient(app, base_url="http://localhost:8502", raise_server_exceptions=False) as c:
        yield c


def failures(column: str = "pin_failures") -> int:
    con = db.connect_auth()
    try:
        return con.execute(f"SELECT {column} FROM auth_lock WHERE id = 1").fetchone()[0]
    finally:
        con.close()


# --------------------------------------------------------------------------- A2-33 : essais non comptés
def test_pin_attempts_that_cannot_be_counted_are_not_checked(server, monkeypatch):
    """A2-33. Avant : chaque essai était vérifié (argon2) puis le compteur ne pouvait pas être écrit ; essais
    illimités, et le bon code ouvrait les données (« vault_open » le trahissait)."""
    unlock(server)
    locked_out(server)
    restart()
    derivations = count_derivations(monkeypatch)
    with held_lock_file(monkeypatch):
        for pin in [WRONG_PIN] * 7 + [TEST_PIN]:
            r = server.post("/api/verrou/pin", json={"pin": pin})
            assert r.status_code == 503 and r.json()["unwritable"] is True, r.text
            assert "verrou.sqlite" in r.json()["detail"]
        assert server.get("/api/verrou").json()["vault_open"] is False
    assert derivations == [] and not coffre.is_open()          # aucun code vérifié, rien d'ouvert
    assert failures() == 0                                     # rien n'a été compté non plus
    assert server.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 200


def test_recovery_attempts_that_cannot_be_counted_are_not_checked(server, monkeypatch):
    code = unlock(server)["recovery_code"]
    locked_out(server)
    restart()
    derivations = count_derivations(monkeypatch)
    with held_lock_file(monkeypatch):
        for attempt in ["AAAA-BBBB-CCCC-DDDD", code]:
            r = server.post("/api/verrou/secours", json={"code": attempt})
            assert r.status_code == 503 and r.json()["unwritable"] is True, r.text
    assert derivations == [] and not coffre.is_open()
    assert failures("recovery_failures") == 0


def test_reconfirmation_that_cannot_be_counted_is_not_checked(server, monkeypatch):
    unlock(server)
    session = verrou.session_for(server.headers["Authorization"].split()[1], touch=False)
    session.confirmed_until = 0                                # la minute de confirmation est passée
    derivations = count_derivations(monkeypatch)
    with held_lock_file(monkeypatch):
        r = server.post("/api/verrou/confirmer", json={"pin": TEST_PIN})
        assert r.status_code == 503 and r.json()["unwritable"] is True, r.text
        r = server.post("/api/verrou/secours/nouveau", json={"pin": TEST_PIN})
        assert r.status_code == 503 and "recovery_code" not in r.json()
    assert derivations == []
    with pytest.raises(verrou.LockError):
        verrou.require_confirmed(session)                     # toujours pas confirmé


def test_terminal_attempts_that_cannot_be_counted_are_not_checked(con, monkeypatch, capsys):
    from patrimoine import cli
    con.close()
    restart()
    derivations = count_derivations(monkeypatch)
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": TEST_PIN)
    with held_lock_file(monkeypatch), pytest.raises(SystemExit) as stop:
        cli.main(["info"])
    assert "verrou.sqlite" in str(stop.value) and "Opérations" not in capsys.readouterr().out
    assert derivations == [] and not coffre.is_open()


class Killed(BaseException):
    """Arrêt brutal du processus (kill -9, coupure de courant) juste après le calcul, avant toute écriture."""


@pytest.mark.parametrize("kind", ["pin", "secours"])
def test_an_attempt_is_counted_before_its_code_is_checked(con, monkeypatch, kind):
    """A2-33, variante : arrêt brutal entre la vérification et l'écriture du compteur. Avant : l'essai n'était pas
    compté (on pouvait recommencer sans fin en arrêtant le serveur au bon moment)."""
    con.close()
    restart()
    real = verrou._derive

    def derive_then_die(*args):
        real(*args)
        raise Killed()

    monkeypatch.setattr(verrou, "_derive", derive_then_die)
    auth = db.connect_auth()
    try:
        with pytest.raises(Killed):
            if kind == "pin":
                verrou.unlock_pin(auth, WRONG_PIN)
            else:
                verrou.unlock_recovery(auth, "AAAA-BBBB-CCCC-DDDD")
    finally:
        auth.close()
    assert failures("pin_failures" if kind == "pin" else "recovery_failures") == 1
