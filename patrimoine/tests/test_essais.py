"""Essais de code (invariants I3 et I9) : chaque essai de PIN ou de code de secours est compté AVANT d'être vérifié,
et ne s'efface qu'une fois les données ouvertes par ce code.

Ce qui est attaqué ici, par un programme du même compte :
- il empêche Patrimoine d'écrire verrou.sqlite (fichier tenu en écriture, disque plein, lecture seule) ou l'arrête
  brutalement pendant la vérification : un essai qui ne peut pas être compté n'est pas vérifié ;
- il écrit lui-même dans verrou.sqlite (compteur abaissé, enveloppe ouverte par un code qu'il a choisi, valeur
  étrangère) : aucun essai rendu, et seule la clé qui ouvre les données prouve le code (reconfirmation comprise).
"""
import contextlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_PIN, unlock
from patrimoine import coffre, db, verrou
from test_coffre import SECRET_LABEL, add_secret_account, restart
from test_verrou import WRONG_PIN, clocks, locked_out  # noqa: F401 (clocks : fixture)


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


# --------------------------------------------------------------------------- A2-37 : compteur remis à zéro
def tamper(**values) -> None:
    """Un programme du même compte écrit directement dans verrou.sqlite (sans passer par Patrimoine)."""
    con = sqlite3.connect(db.auth_path())
    try:
        sets = ", ".join(f"{k} = ?" for k in values)
        con.execute(f"UPDATE auth_lock SET {sets} WHERE id = 1", list(values.values()))
        con.commit()
    finally:
        con.close()


def planted_slot(pin: str) -> str:
    """Enveloppe d'une clé quelconque, ouverte par un code choisi par l'attaquant."""
    return verrou.make_slot(coffre.new_key(), pin)


PLANTED_PIN = "739264"


def test_a_counter_lowered_by_another_program_gives_no_extra_attempt(anon, clocks):
    """A2-37. Avant : remettre pin_failures à 0 dans verrou.sqlite rendait des essais, sans fin."""
    wall, steady = clocks
    unlock(anon)
    locked_out(anon)
    assert [anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}).status_code for _ in range(2)] == [401, 401]
    tamper(pin_failures=0, pin_blocked_until=0)
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 2          # ce processus se souvient
    r = anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})
    assert r.status_code == 429 and r.json()["tries_before_disable"] == 2     # 3e échec, pas le 1er
    steady[0] += 31
    wall[0] += 31
    tamper(pin_failures=0, pin_blocked_until=0)
    assert anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}).status_code == 429   # 4e : 2 min
    steady[0] += 121
    wall[0] += 121
    tamper(pin_failures=0, pin_blocked_until=0)
    assert anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}).status_code == 423   # 5e : bloqué
    tamper(pin_failures=0, pin_blocked_until=0)
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 423    # même le bon code
    assert anon.get("/api/verrou").json()["pin"]["disabled"] is True


@pytest.mark.parametrize("vault", ["ferme", "ouvert"])
def test_an_envelope_planted_by_another_program_does_not_reset_the_counter(anon, vault):
    """A2-37, variante : une enveloppe posée par un autre programme s'ouvre avec SON code, mais n'ouvre pas les
    données. Avant : ce « succès » remettait le compteur à zéro (puis l'enveloppe d'origine était remise)."""
    unlock(anon)
    locked_out(anon)
    if vault == "ferme":
        restart()
    for _ in range(2):
        anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})
    con = db.connect_auth()
    real = con.execute("SELECT pin_slot FROM auth_lock").fetchone()[0]
    con.close()
    tamper(pin_slot=planted_slot(PLANTED_PIN))
    r = anon.post("/api/verrou/pin", json={"pin": PLANTED_PIN})
    assert r.status_code != 200 and "token" not in r.json()
    tamper(pin_slot=real)
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 3            # l'essai planté a compté
    assert failures() == 3


def test_reconfirmation_needs_the_code_that_opens_the_data(client):
    """Reconfirmation (I9) : le code doit ouvrir LES données, pas une enveloppe posée à côté. Avant : une enveloppe
    plantée avec un code choisi permettait de confirmer export, effacement ou ajout d'un appareil biométrique."""
    session = verrou.session_for(client.headers["Authorization"].split()[1], touch=False)
    session.confirmed_until = 0
    tamper(pin_slot=planted_slot(PLANTED_PIN))
    r = client.post("/api/verrou/confirmer", json={"pin": PLANTED_PIN})
    assert r.status_code != 200
    with pytest.raises(verrou.LockError):
        verrou.require_confirmed(session)
    assert client.post("/api/verrou/biometrie/inscription/options").status_code == 403
    assert failures() == 1


@pytest.mark.parametrize("vault", ["ferme", "ouvert"])
def test_a_planted_recovery_envelope_counts_as_a_wrong_code(anon, vault):
    """A2-37, code de secours : une enveloppe posée par un autre programme ne remet aucun compteur à zéro (ni celui
    du code de secours, ni celui du PIN) et l'essai compte."""
    unlock(anon)
    locked_out(anon)
    if vault == "ferme":
        restart()
    anon.post("/api/verrou/pin", json={"pin": WRONG_PIN})
    shown, raw = verrou.new_recovery_code()
    tamper(recovery_slot=planted_slot(raw))
    r = anon.post("/api/verrou/secours", json={"code": shown})
    assert r.status_code != 200 and "token" not in r.json()
    assert failures("recovery_failures") == 1 and failures() == 1
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 1


def test_a_new_pin_clears_the_failures_counted_after_the_recovery_code(anon):
    """Après le code de secours, le nouveau PIN efface aussi les échecs comptés entre-temps contre l'ancien (en
    mémoire comme sur le disque), comme avant ce correctif."""
    recovery = unlock(anon)["recovery_code"]
    locked_out(anon)
    r = anon.post("/api/verrou/secours", json={"code": recovery})
    auth = {"Authorization": f"Bearer {r.json()['token']}"}
    assert [anon.post("/api/verrou/pin", json={"pin": WRONG_PIN}).status_code for _ in range(2)] == [401, 401]
    tamper(pin_failures=0)                                  # ce processus se souvient quand même des 2 échecs
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 2
    new = "605172"
    assert anon.post("/api/verrou/changer", json={"new": new, "confirmation": new}, headers=auth).status_code == 200
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 0 and failures() == 0


@pytest.mark.parametrize("foreign", ["beaucoup", -3, 2 ** 40, 1.5, None])
def test_a_foreign_counter_value_counts_as_disabled(anon, foreign):
    """Valeur qu'aucune version de Patrimoine n'écrit : en cas de doute, refus (PIN désactivé, sans erreur 500) ;
    le code de secours remet tout en ordre."""
    recovery = unlock(anon)["recovery_code"]
    locked_out(anon)
    con = sqlite3.connect(db.auth_path())
    if foreign is None:     # la colonne refuse NULL : un autre programme recrée la table sans cette contrainte
        con.executescript("PRAGMA writable_schema = ON; UPDATE sqlite_schema SET sql = replace(sql, "
                          "'pin_failures           INTEGER NOT NULL DEFAULT 0', 'pin_failures INTEGER') "
                          "WHERE name = 'auth_lock'; PRAGMA writable_schema = OFF;")
    con.close()
    tamper(pin_failures=foreign)
    status = anon.get("/api/verrou")
    assert status.status_code == 200 and status.json()["pin"]["disabled"] is True
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 423
    r = anon.post("/api/verrou/secours", json={"code": recovery})
    assert r.status_code == 200 and r.json()["must_change"] is True
    assert anon.get("/api/verrou").json()["pin"]["failures"] == 0


def test_no_attempt_while_another_program_holds_the_data(anon, monkeypatch):
    """La ligne de commande tient les données ouvertes : le code n'est ni vérifié ni compté (il ne pourrait pas être
    prouvé), et le message le dit."""
    unlock(anon)
    locked_out(anon)
    restart()
    derived = count_derivations(monkeypatch)
    holder = coffre._acquire_file_lock()
    try:
        r = anon.post("/api/verrou/pin", json={"pin": TEST_PIN})
        assert r.status_code == 409 and r.json()["busy"] is True and "autre programme" in r.json()["detail"]
        r = anon.post("/api/verrou/secours", json={"code": "AAAA-BBBB-CCCC-DDDD"})
        assert r.status_code == 409 and r.json()["busy"] is True
    finally:
        holder.close()
    assert derived == [] and failures() == 0 and failures("recovery_failures") == 0
    assert anon.post("/api/verrou/pin", json={"pin": TEST_PIN}).status_code == 200


# --------------------------------------------------------------------------- A2-58 : empreintes de l'ancien format
def planted_hash(code: str) -> str:
    """Empreinte argon2 de l'ancien format (version sans coffre), calculée par l'attaquant pour un code choisi."""
    return verrou.HASHER.hash(code)


def accounts_after_real_unlock(c, column: str, real) -> list[str]:
    """L'enveloppe d'origine remise et l'empreinte retirée : le vrai PIN ouvre-t-il encore les mêmes données ?"""
    tamper(**{column: real, column.replace("_slot", "_hash"): None})
    locked_out(c)
    unlock(c)
    data = db.connect()
    try:
        return [row[0] for row in data.execute("SELECT name FROM accounts")]
    finally:
        data.close()


def slot(column: str):
    con = db.connect_auth()
    try:
        return con.execute(f"SELECT {column} FROM auth_lock").fetchone()[0]
    finally:
        con.close()


@pytest.mark.parametrize("vault", ["ferme", "ouvert"])
def test_a_planted_old_pin_hash_opens_nothing_and_overwrites_nothing(anon, vault):
    """A2-58. Un autre programme retire l'enveloppe du PIN et pose l'empreinte (ancien format) d'un code qu'il a
    choisi. Avant, données fermées : ce code « convertissait » des données déjà chiffrées ; le fichier chiffré était
    remplacé par un coffre vide (données perdues) et une session ouverte."""
    unlock(anon)
    add_secret_account(anon)
    locked_out(anon)
    if vault == "ferme":
        restart()
    before, real = coffre.path().read_bytes(), slot("pin_slot")
    tamper(pin_slot=None, pin_hash=planted_hash(PLANTED_PIN))
    r = anon.post("/api/verrou/pin", json={"pin": PLANTED_PIN})
    assert r.status_code != 200 and "token" not in r.json(), r.text
    assert coffre.path().read_bytes() == before and coffre.is_open() is (vault == "ouvert")
    assert failures() == 1                                                    # l'essai planté a compté
    assert SECRET_LABEL in accounts_after_real_unlock(anon, "pin_slot", real)


@pytest.mark.parametrize("vault", ["ferme", "ouvert"])
def test_a_planted_old_recovery_hash_opens_nothing_and_overwrites_nothing(anon, vault):
    """A2-58, code de secours : même attaque avec l'empreinte d'un code de secours choisi par l'attaquant."""
    unlock(anon)
    add_secret_account(anon)
    locked_out(anon)
    if vault == "ferme":
        restart()
    before, real = coffre.path().read_bytes(), slot("recovery_slot")
    shown, raw = verrou.new_recovery_code()
    tamper(recovery_slot=None, recovery_hash=planted_hash(raw))
    r = anon.post("/api/verrou/secours", json={"code": shown})
    assert r.status_code != 200 and "token" not in r.json(), r.text
    assert coffre.path().read_bytes() == before and coffre.is_open() is (vault == "ouvert")
    assert failures("recovery_failures") == 1
    assert SECRET_LABEL in accounts_after_real_unlock(anon, "recovery_slot", real)


def test_reconfirmation_ignores_a_planted_old_pin_hash(client):
    """A2-58, reconfirmation (I9) : l'empreinte plantée ne confirme ni export, ni effacement, ni nouvel appareil."""
    session = verrou.session_for(client.headers["Authorization"].split()[1], touch=False)
    session.confirmed_until = 0
    tamper(pin_slot=None, pin_hash=planted_hash(PLANTED_PIN))
    assert client.post("/api/verrou/confirmer", json={"pin": PLANTED_PIN}).status_code != 200
    with pytest.raises(verrou.LockError):
        verrou.require_confirmed(session)
    assert client.post("/api/verrou/biometrie/inscription/options").status_code == 403
    assert failures() == 1


def test_the_terminal_ignores_a_planted_old_pin_hash(con, monkeypatch, capsys):
    """A2-58, ligne de commande : même refus, et le fichier chiffré n'est pas réécrit."""
    from patrimoine import cli
    con.close()
    restart()
    before = coffre.path().read_bytes()
    tamper(pin_slot=None, pin_hash=planted_hash(PLANTED_PIN))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PLANTED_PIN)
    with pytest.raises(SystemExit):
        cli.main(["info"])
    assert "Opérations" not in capsys.readouterr().out
    assert coffre.path().read_bytes() == before and not coffre.is_open()


def test_new_data_never_replace_encrypted_data(client):
    """Dernier filet : quel que soit le chemin, un coffre neuf ne remplace jamais un fichier chiffré existant."""
    add_secret_account(client)
    before = coffre.path().read_bytes()
    restart()
    with pytest.raises(coffre.Existe):
        coffre.create(coffre.new_key())
    assert coffre.path().read_bytes() == before
