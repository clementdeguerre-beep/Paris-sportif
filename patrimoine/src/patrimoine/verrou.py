"""Verrouillage de l'interface : code PIN à 6 chiffres, code de secours et biométrie (WebAuthn).

Ce que le verrou protège : l'accès à l'interface et à l'API (localhost:8502) par une autre
personne devant l'ordinateur déverrouillé, ou par un programme qui appellerait l'API ; et, avec le coffre
(coffre.py), les fichiers eux-mêmes : les données financières et la clé Enable Banking sont chiffrées sur le
disque avec une clé que seuls le PIN et le code de secours ouvrent.

- Le PIN et le code de secours ne sont jamais stockés. Chacun sert à dériver (argon2id, sel aléatoire) une clé
  qui enveloppe la clé des données (AES-256-GCM) : le bon code ouvre l'enveloppe, un mauvais échoue. Il n'y a
  donc rien d'autre à comparer, et deviner le PIN à partir des fichiers coûte une dérivation argon2id par essai.
- Après un redémarrage du serveur, le premier déverrouillage se fait avec le PIN ou le code de secours (comme
  un téléphone), sauf avec un appareil biométrique qui connaît l'extension WebAuthn « PRF » : après la
  vérification de l'utilisateur, il calcule un secret de 256 bits propre à la clé d'accès, jamais stocké, dont
  une clé est dérivée (HKDF) pour ouvrir une enveloppe de la clé des données réservée à cet appareil. La
  signature est vérifiée d'abord ; une enveloppe déjà créée n'est jamais remplacée par ce qu'envoie le navigateur.
- Les essais sont comptés côté serveur (y compris après un redémarrage) : 5 essais en tout. Attente de 30 s
  après le 3e échec, de 2 min après le 4e ; au 5e, le PIN est désactivé jusqu'au code de secours (ou à la
  biométrie) et tous les onglets ouverts sont refermés. Les attentes se mesurent aussi sur l'horloge monotone
  du système : avancer l'heure ne les raccourcit pas, la reculer ne les allonge pas au-delà de l'attente prévue.
- La biométrie passe par WebAuthn (clés d'accès) : l'empreinte ou le visage restent dans l'appareil
  (capteur du Chromebook, Windows Hello, Face ID du téléphone…). Patrimoine ne reçoit qu'une
  signature, vérifiée avec la clé publique enregistrée.
- Les sessions vivent en mémoire du serveur : un redémarrage verrouille tout. Le jeton n'est gardé
  par l'interface qu'en mémoire de l'onglet (ni cookie, ni stockage du navigateur).
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from patrimoine import cadenas, coffre, config, db

log = logging.getLogger("patrimoine.verrou")

PIN_LENGTH = 6
FREE_TRIES = 2                                    # échecs sans attente
BLOCKS = {3: 30, 4: 120}                          # n-ième échec d'affilée -> attente (secondes)
PIN_DISABLED_AFTER = 5                            # au 5e échec : code de secours ou biométrie, onglets refermés
RECOVERY_BLOCKS = {5: 60, 6: 300, 7: 900}         # puis 1 heure par échec
IDLE_CHOICES = (1, 2, 5, 10, 15, 30)              # minutes sans activité avant verrouillage
BACKGROUND_CHOICES = (0, 60, 300)                 # secondes en arrière-plan avant verrouillage
IDLE_GRACE = 60                                   # marge côté serveur (l'interface signale l'activité chaque minute)
SESSION_MAX_AGE = 12 * 3600                       # au-delà, on redemande le code même en activité
CHALLENGE_TTL = 300                               # durée de validité d'une demande biométrique
RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # ni 0/O ni 1/I/L : pas de confusion à la relecture
RECOVERY_LENGTH = 16                              # 31^16 ≈ 2^79 combinaisons
RP_ID = "localhost"                               # la biométrie n'existe que sur http://localhost:<port>
RP_NAME = "Patrimoine"
SETUP_CONFIRM_TTL = 600                           # juste après la création du PIN : le temps d'activer la biométrie
JOURNAL_PER_EVENT = 200                           # lignes gardées par type d'événement de sécurité


def _confirm_ttl() -> int:
    """Durée du « mode confirmé » après une saisie du PIN ou la biométrie (1 min : quelqu'un qui trouverait
    l'application ouverte juste après n'aurait que peu de temps ; PATRIMOINE_CONFIRM_TTL pour les essais)."""
    try:
        return max(1, min(3600, int(os.environ.get("PATRIMOINE_CONFIRM_TTL") or 60)))
    except ValueError:
        return 60


CONFIRM_TTL = _confirm_ttl()



def make_hasher() -> PasswordHasher:
    """argon2id (RFC 9106, profil 64 Mio) : vérifie encore les empreintes des versions sans coffre, le temps
    de les convertir au premier déverrouillage."""
    return PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4, hash_len=32, salt_len=16)


HASHER = make_hasher()

# dérivation de la clé qui enveloppe la clé des données : argon2id, 128 Mio, 3 passes, 4 fils (environ 0,1 à
# 0,5 s selon l'ordinateur, une fois par essai : c'est aussi le prix de chaque essai pour qui aurait copié les
# fichiers) ; bornes : une enveloppe modifiée sur le disque ne peut pas réclamer des gigaoctets de mémoire
KDF_DEFAULT = {"t": 3, "m": 128 * 1024, "p": 4}
KDF = dict(KDF_DEFAULT)
KDF_LIMITS = {"t": (1, 10), "m": (8, 1024 * 1024), "p": (1, 8)}
SLOT_AAD = b"patrimoine-cle-des-donnees-1"
# Biométrie qui ouvre aussi les données (extension WebAuthn « PRF ») : l'authentificateur de l'appareil calcule,
# après la vérification de l'empreinte ou du visage, un secret de 32 octets propre à la clé d'accès et au « sel »
# demandé. Ce secret n'est jamais stocké ; la clé des données est enveloppée par une clé qui en est dérivée.
PRF_INFO = b"patrimoine-prf-1:"
PRF_SALT_INFO = b"patrimoine-prf-sel-1:"
TAG_INFO = b"patrimoine-etiquette-cle-d-acces-1"
PIN_FIRST = ("Patrimoine vient de démarrer : déverrouille une première fois avec ton code PIN (il ouvre tes "
             "données chiffrées). Ensuite, la biométrie suffit.")
VAULT_UNREADABLE = ("Le code est bon, mais le fichier chiffré des données (patrimoine.coffre) est illisible : abîmé "
                    "ou modifié. Remets une copie intacte de ce fichier si tu en as une ; sinon, « patrimoine verrou "
                    "reinitialiser » repart de zéro et tu pourras restaurer une sauvegarde exportée.")
UNREADABLE_COUNTED = ("Le code ouvre le fichier du verrou, mais le fichier chiffré des données (patrimoine.coffre) est "
                      "illisible : abîmé ou modifié. Par prudence, cet essai compte comme un essai raté. Remets une copie "
                      "intacte de ce fichier si tu en as une ; sinon, « patrimoine verrou reinitialiser » repart de zéro "
                      "et tu pourras restaurer une sauvegarde exportée.")
DEVICE_UNKNOWN = ("Cet appareil biométrique n'est pas reconnu : inscrit avant une mise à jour de sécurité, ou ajouté "
                  "par un autre programme. Déverrouille avec ton code PIN, puis ajoute-le de nouveau dans Réglages → "
                  "Verrouillage.")
UNWRITABLE = ("Le fichier du verrou (verrou.sqlite) ne peut pas être modifié en ce moment : disque plein, fichier en "
              "lecture seule ou tenu par un autre programme. Par prudence, le code n'a pas été vérifié et rien n'a été "
              "ouvert. Libère de la place ou ferme l'autre programme, puis réessaie.")


def now() -> float:
    return time.time()


def mono() -> float:
    """Horloge monotone du système : ni le changement d'heure ni le réglage du fuseau ne la font sauter."""
    return time.monotonic()


# fin des attentes en cours sur l'horloge monotone (mémoire du processus) : l'heure murale gardée dans la base sert
# après un redémarrage, bornée à l'attente prévue
_waits: dict[str, float] = {}
# plus haut nombre d'échecs que ce processus a compté, par compteur (« plancher ») : un programme qui remet le
# compteur de verrou.sqlite à zéro pendant que l'application tourne ne rend aucun essai. Seul un code qui ouvre
# vraiment les données (voir _prove) l'efface ; un redémarrage aussi (limite connue : le disque fait foi ensuite)
_floor: dict[str, int] = {}
COUNT_MAX = 1_000_000                             # au-delà, ou valeur qui n'est pas un entier : valeur étrangère


def forget_waits() -> None:
    """Attentes et planchers en mémoire oubliés : nouveau PIN, réinitialisation, ou (tests) nouveau processus."""
    _waits.clear()
    _floor.clear()


def _count(value) -> int:
    """Compteur d'échecs lu dans verrou.sqlite. Une valeur étrangère (texte, négative, démesurée), qu'aucune version
    de Patrimoine n'écrit, compte comme un blocage : en cas de doute, refus."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= COUNT_MAX:
        return value
    return COUNT_MAX


def _failures(row: sqlite3.Row, counter: str) -> int:
    """Échecs d'affilée : le plus grand de verrou.sqlite et de ce que ce processus a déjà compté."""
    return max(_count(row[counter]), _floor.get(counter, 0))


def _remaining(key: str, until: float, planned: int) -> int:
    """Attente restante : la plus longue de l'échéance monotone (avancer l'horloge ne la raccourcit pas) et de
    l'échéance murale enregistrée, celle-ci bornée à l'attente prévue (reculer l'horloge n'impose pas des mois)."""
    wall = min(max(0.0, until - now()), float(planned)) if until else 0.0
    left = max(0.0, _waits.get(key, 0.0) - mono())
    return int(round(max(wall, left)))


def _recovery_wait_for(failures: int) -> int:
    return RECOVERY_BLOCKS.get(failures, 3600 if failures > max(RECOVERY_BLOCKS) else 0)


class LockError(Exception):
    """Refus expliqué à l'utilisateur ; `status` est le code HTTP, `extra` des précisions pour l'écran."""

    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


# --------------------------------------------------------------------------- codes trop simples
# codes très fréquents que les règles ci-dessous ne couvrent pas (motifs du pavé, nombres connus)
COMMON = {
    "147258", "258369", "369258", "963852", "852741", "741852", "147852", "258147", "852963", "369147",
    "159753", "357159", "951357", "753951", "159357", "357951", "147369", "963741", "741963", "789456",
    "456123", "123789", "789123", "321654", "654987", "987321", "102030", "010203", "112358", "314159",
    "271828", "142857", "100200", "200300", "520131", "520521", "201314", "131420", "123654", "654123",
    "123987", "121314", "212223", "135790", "246810", "142536", "123465", "123457", "123458", "123459",
    "123450", "012346", "741258", "852369", "258456", "456852", "753159", "202122", "123124", "123412",
    "123451", "124578", "125478", "134679", "147896", "963214", "321456", "987456", "741236", "236987",
    "159632", "357896", "951236", "102938", "019283", "564738", "918273", "123698", "987123", "369852",
    # parmi les 150 codes à 6 chiffres les plus fréquents des listes publiques de mots de passe divulgués (SecLists)
    "123455", "128500", "132435", "141627", "162534", "192837", "235689", "315475", "362436", "415263",
    "420247", "784512", "787898", "794613", "906090",
}


def _valid_day(day: int, month: int) -> bool:
    if not 1 <= month <= 12:
        return False
    return 1 <= day <= (29 if month == 2 else 30 if month in (4, 6, 9, 11) else 31)


def looks_like_date(pin: str) -> bool:
    """JJMMAA, MMJJAA, AAMMJJ, AAAAMM ou MMAAAA : anniversaires et années se devinent vite."""
    a, b, c = int(pin[:2]), int(pin[2:4]), int(pin[4:])
    if _valid_day(a, b) or _valid_day(b, a) or _valid_day(c, b):
        return True
    year_first, year_last = int(pin[:4]), int(pin[2:])
    return (1930 <= year_first <= 2039 and 1 <= c <= 12) or (1 <= a <= 12 and 1930 <= year_last <= 2039)


# lignes droites de 3 touches sur un pavé numérique (1 2 3 / 4 5 6 / 7 8 9, 0 sous le 8), dans les deux sens
_PAD_LINES = {"123", "456", "789", "147", "258", "369", "580", "159", "357"}
_PAD_LINES |= {line[::-1] for line in _PAD_LINES}


def _easy_half(half: str) -> bool:
    """Trois chiffres faciles à taper ou à deviner : ligne du pavé, ou petite suite de pas 1 ou 2 (135, 864…)."""
    d = [int(ch) for ch in half]
    return half in _PAD_LINES or (d[1] - d[0] == d[2] - d[1] and abs(d[1] - d[0]) in (1, 2))


def pin_problem(pin: str) -> str | None:
    """Pourquoi ce code est refusé (None s'il convient). Mêmes règles dans static/verrou.js."""
    if not isinstance(pin, str) or not re.fullmatch(r"\d{6}", pin):
        return "Le code PIN fait exactement 6 chiffres."
    if len(set(pin)) <= 2:
        return "Trop peu de chiffres différents (comme 111111 ou 121212) : choisis un code moins prévisible."
    digits = [int(ch) for ch in pin]
    steps = {(digits[i + 1] - digits[i]) % 10 for i in range(PIN_LENGTH - 1)}
    if len(steps) == 1 and steps <= {1, 2, 8, 9}:
        return "C'est une suite de chiffres (comme 123456 ou 654321) : trop facile à deviner."
    if pin == pin[::-1]:
        return "C'est un code miroir (comme 123321) : trop facile à deviner."
    if pin[:3] == pin[3:] or (pin[0] == pin[1] and pin[2] == pin[3] and pin[4] == pin[5]):
        return "Le code se répète (comme 123123 ou 112233) : trop facile à deviner."
    if pin in COMMON:
        return "Ce code fait partie des plus utilisés : choisis-en un autre."
    if _easy_half(pin[:3]) and _easy_half(pin[3:]):
        return "C'est un motif (deux lignes du pavé ou deux petites suites, comme 852456 ou 135246) : trop facile."
    if looks_like_date(pin):
        return "Ce code ressemble à une date (anniversaire, année…) : choisis-en un autre."
    return None


# --------------------------------------------------------------------------- clé des données (enveloppes)
def _derive(secret: str, salt: bytes, kdf: dict) -> bytes:
    return hash_secret_raw(secret.encode(), salt, time_cost=kdf["t"], memory_cost=kdf["m"], parallelism=kdf["p"],
                           hash_len=32, type=Type.ID)


def make_slot(data_key: bytes, secret: str) -> str:
    """Enveloppe de la clé des données, ouverte par `secret` (PIN ou code de secours normalisé)."""
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    sealed = AESGCM(_derive(secret, salt, KDF)).encrypt(nonce, bytes(data_key), SLOT_AAD)
    return json.dumps({"v": 1, "kdf": "argon2id", **KDF, "salt": base64.b64encode(salt).decode(),
                       "nonce": base64.b64encode(nonce).decode(), "cle": base64.b64encode(sealed).decode()})


def open_slot(slot: str | None, secret: str) -> bytes | None:
    """Clé des données si `secret` est le bon (le chiffrement authentifié tient lieu de vérification), sinon None."""
    if not slot:
        return None
    try:
        d = json.loads(slot)
        kdf = {k: int(d[k]) for k in ("t", "m", "p")}
        if d.get("v") != 1 or any(not lo <= kdf[k] <= hi for k, (lo, hi) in KDF_LIMITS.items()):
            return None
        salt, nonce, sealed = (base64.b64decode(d[k], validate=True) for k in ("salt", "nonce", "cle"))
        return AESGCM(_derive(secret, salt, kdf)).decrypt(nonce, sealed, SLOT_AAD)
    except (InvalidTag, ValueError, KeyError, TypeError, AttributeError):
        return None


def _slot_outdated(slot: str) -> bool:
    try:
        d = json.loads(slot)
        return any(int(d[k]) != v for k, v in KDF.items())
    except (ValueError, KeyError, TypeError):
        return False


def prf_output(value) -> bytes | None:
    """Secret PRF envoyé par le navigateur (base64url de 32 octets) ; None s'il est absent ou mal formé."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        return None
    return base64.urlsafe_b64decode(value + "=")


def _prf_key(output: bytes, credential_id: str) -> bytes:
    """Clé d'enveloppe tirée du secret PRF (déjà 256 bits d'entropie : une dérivation rapide suffit)."""
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=PRF_INFO + credential_id.encode()).derive(output)


def make_prf_slot(data_key: bytes, output: bytes, credential_id: str) -> str:
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(_prf_key(output, credential_id)).encrypt(nonce, bytes(data_key), SLOT_AAD + b":prf")
    return json.dumps({"v": 1, "kdf": "hkdf-sha256", "nonce": base64.b64encode(nonce).decode(),
                       "cle": base64.b64encode(sealed).decode()})


def open_prf_slot(slot: str | None, output: bytes | None, credential_id: str) -> bytes | None:
    """Clé des données si `output` est le secret PRF de cette clé d'accès (vérifié par le chiffrement authentifié)."""
    if not slot or output is None:
        return None
    try:
        d = json.loads(slot)
        if d.get("v") != 1:
            return None
        nonce, sealed = (base64.b64decode(d[k], validate=True) for k in ("nonce", "cle"))
        return AESGCM(_prf_key(output, credential_id)).decrypt(nonce, sealed, SLOT_AAD + b":prf")
    except (InvalidTag, ValueError, KeyError, TypeError, AttributeError):
        return None


def passkey_tag(data_key: bytes, credential_id: str, public_key: bytes) -> str:
    """Étiquette d'un appareil biométrique inscrit par Patrimoine : HMAC de son identifiant et de sa clé publique,
    avec une clé tirée de la clé des données. Un programme qui écrit dans verrou.sqlite sans connaître cette clé ne
    peut ni ajouter un appareil à lui, ni remplacer la clé publique d'un appareil inscrit."""
    tag_key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=TAG_INFO).derive(bytes(data_key))
    return hmac.new(tag_key, credential_id.encode() + b"\x00" + bytes(public_key), "sha256").hexdigest()


def _trusted(row: sqlite3.Row, data_key: bytes) -> bool:
    """Appareil inscrit par Patrimoine avec ces données ? Une valeur étrangère vaut « non » (et un nombre à la place
    de la clé publique n'est jamais converti en octets : bytes(10**12) réserverait un téraoctet)."""
    tag, cred_id, public_key = row["tag"], row["credential_id"], row["public_key"]
    if not (isinstance(tag, str) and isinstance(cred_id, str) and isinstance(public_key, bytes)):
        return False
    try:
        return hmac.compare_digest(tag, passkey_tag(data_key, cred_id, public_key))
    except (TypeError, ValueError, UnicodeError):          # caractères non ASCII dans l'étiquette, demi-caractères…
        return False


# --------------------------------------------------------------------------- stockage
def _row(con: sqlite3.Connection) -> sqlite3.Row:
    """Ligne unique du verrou. Lecture seule d'ordinaire : aucune transaction d'écriture ne reste ouverte
    (sinon les requêtes simultanées s'attendraient les unes les autres)."""
    row = con.execute("SELECT * FROM auth_lock WHERE id = 1").fetchone()
    if row is None:
        con.execute("INSERT OR IGNORE INTO auth_lock(id) VALUES (1)")
        con.commit()
        row = con.execute("SELECT * FROM auth_lock WHERE id = 1").fetchone()
    return row


def _set(con: sqlite3.Connection, values: dict) -> None:
    values = dict(values, updated_at=datetime.now().isoformat(timespec="seconds"))
    sets = ", ".join(f"{k} = ?" for k in values)          # noms de colonnes : uniquement ceux de ce module
    con.execute(f"UPDATE auth_lock SET {sets} WHERE id = 1", list(values.values()))  # nosec B608


def _update(con: sqlite3.Connection, **values) -> None:
    _set(con, values)
    con.commit()
    invalidate_policy()


def _rollback(con: sqlite3.Connection) -> None:
    try:
        con.rollback()
    except sqlite3.Error:
        pass


COUNTERS = ("pin_failures", "recovery_failures")


def _charge(con: sqlite3.Connection, counter: str) -> int:
    """Compte l'essai AVANT de vérifier le code (invariant I3 : au plus 5 essais de PIN, même en cas de panne) et
    renvoie le nombre d'échecs d'affilée, celui-ci compris.

    Si le compteur ne peut pas être écrit (disque plein, fichier en lecture seule, autre programme qui tient
    verrou.sqlite), le code n'est pas vérifié du tout : vérifier d'abord et compter ensuite rendrait les essais
    illimités dès que l'écriture échoue, et le bon code ouvrirait les données sans avoir été compté. Un arrêt
    brutal pendant la vérification laisse l'essai compté : en cas de doute, il compte. Le compteur ne repart à zéro
    qu'une fois les données ouvertes par ce code (_prove), et ce processus n'oublie pas les échecs qu'il a comptés,
    même si un autre programme abaisse le compteur sur le disque (_floor)."""
    assert counter in COUNTERS
    try:
        row = con.execute(f"SELECT {counter} FROM auth_lock WHERE id = 1").fetchone()  # nosec B608 (nom fixe)
        count = min(max(_count(row[0] if row else None), _floor.get(counter, 0)) + 1, COUNT_MAX)
        con.execute(f"UPDATE auth_lock SET {counter} = ? WHERE id = 1", (count,))  # nosec B608
        con.commit()
    except sqlite3.Error as exc:
        _rollback(con)
        raise LockError(503, UNWRITABLE, unwritable=True) from exc
    _floor[counter] = max(_floor.get(counter, 0), count)
    invalidate_policy()
    return count


def _zeroed(*counters: str) -> dict:
    """Colonnes de verrou.sqlite qui remettent ces compteurs d'échecs (et leurs attentes) à zéro."""
    values = {}
    for counter in counters:
        assert counter in COUNTERS
        values |= {counter: 0, f"{counter.split('_')[0]}_blocked_until": 0}
    return values


def _forget(*counters: str) -> None:
    """Ces compteurs d'échecs oubliés en mémoire (plancher et attente) : après leur remise à zéro sur le disque."""
    for counter in counters:
        assert counter in COUNTERS
        _floor.pop(counter, None)
        _waits.pop(counter.split("_")[0], None)               # pin | recovery


def _prove(con: sqlite3.Connection, *counters: str, **values) -> None:
    """Le code (ou l'appareil) vient d'ouvrir LES données : la clé qu'il donne est celle du coffre, ouvert avec elle
    ou déjà ouvert avec la même. Ses échecs sont alors effacés, en mémoire et sur le disque. Une enveloppe posée par
    un autre programme s'ouvre avec un code qu'il a choisi, mais n'ouvre pas les données : elle n'efface rien."""
    _forget(*counters)
    _record(con, values | _zeroed(*counters))


def _record(con: sqlite3.Connection, values: dict | None = None, *events: tuple[str, str]) -> bool:
    """Ce qui suit un essai déjà compté (attente, remise à zéro, journal) : une seule transaction, qui ne fait pas
    échouer l'essai si verrou.sqlite refuse l'écriture. Rien ne s'ouvre pour autant : le compteur est déjà sur le
    disque (_charge) ; au pire, une attente n'est mesurée qu'en mémoire (horloge monotone) ou le compteur reste
    plus haut que nécessaire."""
    try:
        if values:
            _set(con, values)
        for event, detail in events:
            _note(con, event, detail)
        con.commit()
    except sqlite3.Error as exc:
        _rollback(con)
        log.warning("verrou.sqlite n'a pas pu être écrit (%s) : %s",
                    ", ".join(e for e, _ in events) or ", ".join(values or ()), exc)
        return False
    finally:
        if values:
            invalidate_policy()
    return True


# --------------------------------------------------------------------------- journal de sécurité
EVENTS = {
    "creation": "Code PIN créé",
    "pin_ok": "Déverrouillé avec le code PIN",
    "pin_echec": "Code PIN incorrect",
    "pin_bloque": "Code PIN bloqué temporairement après plusieurs erreurs",
    "pin_desactive": "Code PIN bloqué après 5 erreurs, onglets verrouillés",
    "secours_ok": "Déverrouillé avec le code de secours",
    "secours_echec": "Code de secours incorrect",
    "bio_ok": "Déverrouillé avec la biométrie",
    "bio_echec": "Biométrie refusée",
    "pin_change": "Code PIN modifié",
    "secours_nouveau": "Nouveau code de secours créé",
    "bio_ajout": "Appareil biométrique ajouté",
    "bio_retrait": "Appareil biométrique retiré",
    "bio_prf": "La biométrie ouvre aussi les données après un redémarrage",
    "reglages": "Réglages du verrouillage modifiés",
    "confirmation": "Action sensible confirmée",
    "verrouillage_partout": "Verrouillé sur tous les onglets",
    "reinitialisation": "Verrou réinitialisé en ligne de commande",
    "chiffrement": "Données chiffrées sur le disque (nouveau code de secours)",
    "coffre_recree": "Fichier chiffré introuvable : coffre vide recréé",
    "export": "Sauvegarde exportée",
    "restauration": "Sauvegarde restaurée",
    "effacement": "Toutes les données effacées",
    "demo": "Données remplacées par la démonstration",
    "demo_effacee": "Données de démonstration effacées",
    "compte_supprime": "Compte supprimé avec son historique",
    "banque_config": "Connexion Enable Banking configurée",
    "banque_oubli": "Connexion Enable Banking supprimée",
}
SUCCESS = ("creation", "pin_ok", "secours_ok", "bio_ok")
FAILURES = ("pin_echec", "secours_echec", "bio_echec")


def _note(con: sqlite3.Connection, event: str, detail: str = "") -> None:
    """Ligne du journal dans la transaction en cours (sans l'enregistrer) : voir log_event."""
    con.execute("INSERT INTO auth_events(at, event, detail) VALUES (?, ?, ?)",
                (datetime.now().isoformat(timespec="seconds"), event, (detail or "")[:200]))
    con.execute("DELETE FROM auth_events WHERE event = ? AND id <= "
                "(SELECT MAX(id) FROM auth_events WHERE event = ?) - ?", (event, event, JOURNAL_PER_EVENT))


def log_event(con: sqlite3.Connection, event: str, detail: str = "") -> None:
    """Trace d'une action sensible (jamais de code, de jeton ni de donnée bancaire).

    Chaque type d'événement garde ses JOURNAL_PER_EVENT dernières lignes (le journal reste borné : quelques
    milliers de lignes au plus). Une rafale d'échecs, que n'importe quel programme de l'ordinateur peut provoquer
    sans déverrouiller (réponses biométriques bidon), ne chasse donc que des échecs du même type : jamais la trace
    d'un export, d'un effacement, d'un changement de PIN ni des essais de PIN ratés."""
    _note(con, event, detail)
    con.commit()


def journal(con: sqlite3.Connection, limit: int = 50) -> list[dict]:
    rows = con.execute("SELECT at, event, detail FROM auth_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"at": r["at"], "event": r["event"], "label": EVENTS.get(r["event"], r["event"]), "detail": r["detail"]}
            for r in rows]


def failures_since_last_success(con: sqlite3.Connection) -> int:
    marks = ",".join("?" * len(SUCCESS))
    last = con.execute(f"SELECT MAX(id) FROM auth_events WHERE event IN ({marks})",  # nosec B608
                       SUCCESS).fetchone()[0] or 0
    marks = ",".join("?" * len(FAILURES))
    return con.execute(f"SELECT COUNT(*) FROM auth_events WHERE id > ? AND event IN ({marks})",  # nosec B608
                       (last, *FAILURES)).fetchone()[0]


def _legacy_allowed() -> bool:
    """Empreintes de l'ancien format (version sans coffre) : elles ne servent qu'une fois, pour chiffrer la base en
    clair de cette version. Dès que des données chiffrées existent, une empreinte ne peut venir que d'un autre
    programme : elle ne prouve rien, et l'essai compte comme raté (A2-58)."""
    return not (coffre.is_open() or coffre.exists())


def _pin_usable(row: sqlite3.Row) -> bool:
    return bool(row["pin_slot"] or row["pin_hash"])


def _set_up(row: sqlite3.Row) -> bool:
    """Verrou en place : un PIN, ou seulement le code de secours (PIN oublié pendant la conversion d'une version
    sans coffre : le code de secours ouvre les données jusqu'au choix du nouveau PIN)."""
    return _pin_usable(row) or bool(row["recovery_slot"])


def configured(con: sqlite3.Connection) -> bool:
    return _set_up(_row(con))


def _hash(secret: str) -> str:
    return HASHER.hash(secret)


def _matches(stored: str | None, secret: str) -> bool:
    if not stored:
        return False
    try:
        return HASHER.verify(stored, secret)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def normalize_recovery(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def new_recovery_code() -> tuple[str, str]:
    """(code affiché une seule fois, même code normalisé qui sert à envelopper la clé des données)."""
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(RECOVERY_LENGTH))
    shown = "-".join(raw[i:i + 4] for i in range(0, RECOVERY_LENGTH, 4))
    return shown, raw


# --------------------------------------------------------------------------- état et réglages
def _pin_state(row: sqlite3.Row, t: float) -> dict:
    failures = _failures(row, "pin_failures")
    wait = _remaining("pin", row["pin_blocked_until"], BLOCKS.get(failures, 0))
    disabled = failures >= PIN_DISABLED_AFTER or (_set_up(row) and not _pin_usable(row))
    return {"failures": failures, "wait": wait, "disabled": disabled, "limit": PIN_DISABLED_AFTER,
            "tries_before_block": max(0, FREE_TRIES - failures),
            "tries_before_disable": max(0, PIN_DISABLED_AFTER - failures)}


def status(con: sqlite3.Connection) -> dict:
    """État public du verrou : ce que l'écran de verrouillage doit afficher (aucune donnée personnelle)."""
    row = _row(con)
    count, opening = con.execute("SELECT COUNT(*), COUNT(prf_slot) FROM auth_passkeys").fetchone()
    return {"configured": _set_up(row), "pin": _pin_state(row, now()), "passkeys": count,
            "passkeys_open_data": opening,          # appareils dont la biométrie ouvre aussi les données chiffrées
            "preferred": row["preferred"] if count else "pin", "idle_minutes": row["idle_minutes"],
            "background_seconds": row["background_seconds"],
            # code de secours qui vient de servir : plus disponible (un nouveau vient avec le nouveau PIN)
            "has_recovery": bool(row["recovery_slot"] or row["recovery_hash"]) and not _recovery_in_progress(),
            "recovery_wait": _remaining("recovery", row["recovery_blocked_until"],
                                        _recovery_wait_for(_failures(row, "recovery_failures"))),
            "vault_open": coffre.is_open(),
            "https": cadenas.context() is not None}       # cadenas : la page passe en https si le navigateur le reconnaît


def update_settings(con: sqlite3.Connection, session: "Session | None" = None, *, idle_minutes: int | None = None,
                    background_seconds: int | None = None, preferred: str | None = None) -> dict:
    values: dict = {}
    row = _row(con)
    if idle_minutes is not None:
        if idle_minutes not in IDLE_CHOICES:
            raise LockError(400, "Délai d'inactivité non proposé.")
        values["idle_minutes"] = idle_minutes
    if background_seconds is not None:
        if background_seconds not in BACKGROUND_CHOICES:
            raise LockError(400, "Délai en arrière-plan non proposé.")
        values["background_seconds"] = background_seconds
    if preferred is not None:
        if preferred not in ("pin", "biometrie"):
            raise LockError(400, "Méthode de déverrouillage inconnue.")
        values["preferred"] = preferred
    weaker = (values.get("idle_minutes", 0) > row["idle_minutes"]
              or values.get("background_seconds", -1) > row["background_seconds"])
    if weaker and session is not None:
        require_confirmed(session)              # verrouiller plus tard : seulement après avoir retapé le PIN
    if values:
        _update(con, **values)
        log_event(con, "reglages", ", ".join(f"{k}={v}" for k, v in values.items()))
    return status(con)


# --------------------------------------------------------------------------- sessions (en mémoire)
@dataclass
class Session:
    created: float
    last_seen: float
    method: str                 # creation | pin | secours | biometrie
    epoch: int
    must_change: bool = False   # après le code de secours : nouveau PIN obligatoire
    confirmed_until: float = 0  # « mode confirmé » : actions sensibles permises jusqu'à cette date


@dataclass
class Policy:
    epoch: int
    idle_minutes: int
    configured: bool
    read_at: float


_sessions: dict[str, Session] = {}
_lock = threading.Lock()            # sessions et défis biométriques


class _OneAttemptAtATime:
    """Un seul essai de code à la fois : entre les fils de ce processus, et entre processus (l'application et la
    ligne de commande lisent le même compteur d'échecs). Des essais lancés en parallèle ne passent donc pas entre
    deux mises à jour du compteur."""

    def __init__(self):
        self._thread = threading.Lock()
        self._fd: int | None = None

    def __enter__(self):
        self._thread.acquire()
        try:
            coffre._prepare_dir()
            fd = os.open(config.data_dir() / ".essais.verrou", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except BaseException:
                os.close(fd)
                raise
        except BaseException:
            self._thread.release()
            raise
        self._fd = fd
        return self

    def __exit__(self, *exc) -> None:
        fd, self._fd = self._fd, None
        try:
            if fd is not None:
                os.close(fd)                # libère aussi le verrou de fichier
        finally:
            self._thread.release()


_attempts = _OneAttemptAtATime()
_policy: Policy | None = None
POLICY_TTL = 2.0                    # une réinitialisation faite en ligne de commande s'applique en 2 s


def _key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invalidate_policy() -> None:
    global _policy
    _policy = None


def policy() -> Policy:
    global _policy
    if _policy is None or mono() - _policy.read_at > POLICY_TTL:
        con = db.connect_auth()
        try:
            row = _row(con)
            _policy = Policy(row["epoch"], row["idle_minutes"], _set_up(row), mono())
        finally:
            con.close()
    return _policy


def open_session(con: sqlite3.Connection, method: str, must_change: bool = False) -> str:
    token = secrets.token_urlsafe(32)
    t = mono()                     # sessions en mémoire : horloge monotone (changer l'heure ne les prolonge pas)
    epoch = _row(con)["epoch"]
    # déverrouiller vaut confirmation pendant quelques minutes (sauf code de secours : nouveau PIN d'abord)
    confirmed = 0 if must_change else t + (SETUP_CONFIRM_TTL if method == "creation" else CONFIRM_TTL)
    with _lock:
        for key in [k for k, s in _sessions.items() if t - s.created > SESSION_MAX_AGE]:
            del _sessions[key]
        _sessions[_key(token)] = Session(t, t, method, epoch, must_change, confirmed)
    return token


def require_confirmed(session: Session) -> None:
    """Actions sensibles (export, restauration, effacement, banque, biométrie, verrou affaibli) : PIN récent."""
    if session.must_change or session.confirmed_until < mono():
        raise LockError(403, "Confirme avec ton code PIN pour continuer.", confirm=True)


def confirm_pin(con: sqlite3.Connection, session: Session, pin: str) -> None:
    with _attempts:
        _verified_pin(con, pin)
        session.confirmed_until = mono() + CONFIRM_TTL
        _record(con, None, ("confirmation", "code PIN"))


def session_for(token: str | None, touch: bool = True) -> Session | None:
    """La session de ce jeton si elle est encore valable (et on note l'activité)."""
    if not token or len(token) > 200:
        return None
    pol = policy()
    key = _key(token)
    t = mono()
    with _lock:
        s = _sessions.get(key)
        if s is None:
            return None
        if (not pol.configured or s.epoch != pol.epoch or t - s.created > SESSION_MAX_AGE
                or t - s.last_seen > pol.idle_minutes * 60 + IDLE_GRACE):
            del _sessions[key]
            return None
        if touch:
            s.last_seen = t
        return s


def close_session(token: str | None) -> None:
    if token:
        with _lock:
            _sessions.pop(_key(token), None)


def close_other_sessions(token: str | None) -> None:
    keep = _key(token) if token else None
    with _lock:
        for key in [k for k in _sessions if k != keep]:
            del _sessions[key]


def close_all_sessions() -> None:
    with _lock:
        _sessions.clear()
        _challenges.clear()


def _recovery_in_progress() -> bool:
    """Une session ouverte par le code de secours attend-elle encore son nouveau PIN ? Le code reste alors valable
    sur le disque (sans lui, un redémarrage avant le nouveau PIN rendrait les données illisibles), mais il ne doit
    pas servir une deuxième fois : à quelqu'un qui l'aurait vu taper, par exemple."""
    pol = policy()
    t = mono()
    with _lock:
        return any(s.must_change and s.method == "secours" and s.epoch == pol.epoch
                   and t - s.created <= SESSION_MAX_AGE and t - s.last_seen <= pol.idle_minutes * 60 + IDLE_GRACE
                   for s in _sessions.values())


# --------------------------------------------------------------------------- coffre (données chiffrées)
def _forget_legacy() -> None:
    """Supprime l'ancienne base en clair une fois ses données dans le coffre (un échec ne bloque rien)."""
    try:
        coffre.remove_legacy()
    except OSError:
        log.exception("suppression de l'ancienne base en clair")


def _open_vault(con: sqlite3.Connection, key: bytes) -> None:
    """Ouvre le coffre avec la clé sortie d'une enveloppe. Sans fichier chiffré : conversion interrompue à terminer
    (base en clair encore là), ou fichier disparu (coffre vide recréé, noté au journal)."""
    try:
        if coffre.is_open():
            if not coffre.same_key(key):          # enveloppe remplacée sur le disque : on ne ferme rien
                raise coffre.Illisible()
            return
        if coffre.exists():
            coffre.open(key)
            # base en clair déjà chiffrée lors d'une conversion, mais pas supprimée (coupure, erreur) : on termine.
            # Une base en clair sans ce repère (retour à une ancienne version…) n'est ni lue ni effacée.
            if coffre.legacy_left_behind():
                _forget_legacy()
            return
        legacy = coffre.legacy_path()
        had_legacy = legacy.exists()
        coffre.create(key, legacy if had_legacy else None)
    except coffre.Illisible as exc:
        raise LockError(409, VAULT_UNREADABLE, unreadable=True) from exc
    except coffre.Occupe as exc:
        raise LockError(409, str(exc), busy=True) from exc
    except coffre.Existe as exc:
        raise LockError(409, str(exc)) from exc
    if had_legacy:
        _forget_legacy()
    else:
        log_event(con, "coffre_recree")


def _restore(con: sqlite3.Connection, row: sqlite3.Row, *columns: str) -> None:
    _update(con, **{c: row[c] for c in columns})


def _encrypt_legacy(con: sqlite3.Connection, *, pin: str | None = None, recovery: str | None = None) -> str | None:
    """Premier déverrouillage après une version sans coffre (PIN et code de secours gardés en empreintes, base en
    clair) : nouvelle clé de données, enveloppée par le code qui vient d'être vérifié ; la base en clair est
    chiffrée puis supprimée.

    Avec le PIN : l'ancien code de secours n'était connu que par son empreinte, il ne peut pas envelopper la clé ;
    un nouveau est tiré et renvoyé (à montrer une fois). Avec le code de secours (PIN oublié) : c'est lui qui ouvre
    les données jusqu'au nouveau PIN, qui donnera aussi un nouveau code de secours."""
    row = _row(con)
    key = coffre.new_key()
    shown = None
    if pin is not None:
        shown, raw = new_recovery_code()
        slots = {"pin_slot": make_slot(key, pin), "recovery_slot": make_slot(key, raw)}
    else:
        slots = {"pin_slot": None, "recovery_slot": make_slot(key, recovery or "")}
    # enveloppes d'abord : après une coupure juste après, le prochain déverrouillage termine la conversion
    _update(con, **slots, pin_hash=None, recovery_hash=None)
    try:
        coffre.create(key, coffre.legacy_path())
    except BaseException as exc:
        _restore(con, row, "pin_slot", "recovery_slot", "pin_hash", "recovery_hash")
        if isinstance(exc, coffre.Occupe):
            raise LockError(409, str(exc), busy=True) from exc
        if isinstance(exc, coffre.Existe):
            raise LockError(409, str(exc)) from exc
        raise
    _forget_legacy()
    log_event(con, "chiffrement")
    return shown


def _not_busy() -> None:
    """Données tenues par un autre programme (la ligne de commande pendant une commande, par exemple) : refus avant
    de compter ou de vérifier quoi que ce soit, le code ne pourrait pas être prouvé."""
    if not coffre.is_open() and coffre.held_elsewhere():
        raise LockError(409, str(coffre.Occupe()), busy=True)


def _open_counted(con: sqlite3.Connection, key: bytes) -> None:
    """Ouvre les données avec la clé sortie d'une enveloppe : c'est la seule preuve que le code est le bon. Si elles
    ne s'ouvrent pas, l'essai reste compté : une enveloppe posée par un autre programme s'ouvre avec le code qu'il a
    choisi, mais pas les données."""
    try:
        _open_vault(con, key)
    except LockError as exc:
        if exc.extra.get("unreadable"):
            raise LockError(409, UNREADABLE_COUNTED, unreadable=True) from exc
        raise


def _unlock_with_pin(con: sqlite3.Connection, pin: str) -> str | None:
    _not_busy()
    key = _check_pin(con, pin)
    if key is None:
        shown = _encrypt_legacy(con, pin=pin)
        _prove(con, "pin_failures")
        return shown
    _open_counted(con, key)
    _pin_proven(con, key, pin)
    return None


def open_vault_with_pin(con: sqlite3.Connection, pin: str) -> str | None:
    """Ligne de commande : PIN vérifié (l'essai compte, comme dans l'interface) puis données ouvertes. Renvoie un
    nouveau code de secours quand ce déverrouillage vient de chiffrer les données d'une version précédente (à
    montrer une fois), sinon None."""
    with _attempts:
        recovery = _unlock_with_pin(con, pin)
        _purge_untrusted(con)
        _record(con, None, ("pin_ok", "ligne de commande"))
        return recovery


# --------------------------------------------------------------------------- création, PIN, secours
def setup(con: sqlite3.Connection, pin: str, confirmation: str) -> dict:
    """Premier lancement : choix du PIN et création du coffre (avec les données d'une version précédente, s'il y
    en a). Refusé dès qu'un PIN existe, et tant qu'un coffre existe : effacer le verrou ne donne pas les données."""
    with _attempts:
        if configured(con):
            raise LockError(409, "Un code PIN existe déjà : déverrouille avec lui.")
        if coffre.exists() or coffre.is_open():
            raise LockError(409, "Des données chiffrées existent déjà, mais plus aucun code pour les ouvrir. Si tu as "
                                 "perdu ton code PIN et ton code de secours, « patrimoine verrou reinitialiser » "
                                 "repart de zéro (tu pourras restaurer une sauvegarde exportée).")
        if pin != confirmation:
            raise LockError(400, "Les deux codes ne correspondent pas.")
        why = pin_problem(pin)
        if why:
            raise LockError(400, why)
        shown, raw = new_recovery_code()
        key = coffre.new_key()
        row = _row(con)
        _update(con, pin_slot=make_slot(key, pin), recovery_slot=make_slot(key, raw), pin_hash=None,
                recovery_hash=None, pin_failures=0, pin_blocked_until=0, recovery_failures=0,
                recovery_blocked_until=0, epoch=row["epoch"] + 1,
                webauthn_user_id=row["webauthn_user_id"] or secrets.token_urlsafe(16),
                created_at=datetime.now().isoformat(timespec="seconds"))
        forget_waits()
        try:
            coffre.create(key, coffre.legacy_path())
        except BaseException as exc:
            _restore(con, row, "pin_slot", "recovery_slot", "pin_hash", "recovery_hash")
            if isinstance(exc, coffre.Occupe):
                raise LockError(409, str(exc), busy=True) from exc
            if isinstance(exc, coffre.Existe):
                raise LockError(409, str(exc)) from exc
            raise
        _forget_legacy()
        close_all_sessions()
        log_event(con, "creation")
        return {"token": open_session(con, "creation"), "recovery_code": shown}


def _register_failure(con: sqlite3.Connection, failures: int, t: float) -> LockError:
    """Essai raté, déjà compté par _charge : attente ou blocage, puis journal."""
    events = [("pin_echec", f"{failures} d'affilée")]
    if failures >= PIN_DISABLED_AFTER:
        _waits.pop("pin", None)
        close_all_sessions()                  # reconnexion complète : tous les onglets ouverts se referment
        _record(con, {"pin_blocked_until": 0}, *events, ("pin_desactive", ""))
        return LockError(423, f"Code incorrect. Après {PIN_DISABLED_AFTER} essais, le code PIN est bloqué et tous les "
                              "onglets ont été verrouillés : déverrouille avec ton code de secours ou la biométrie.",
                         disabled=True, blocked=True, wrong=True)
    wait = BLOCKS.get(failures, 0)
    if wait:
        _waits["pin"] = mono() + wait
        events.append(("pin_bloque", _duration(wait)))
    _record(con, {"pin_blocked_until": t + wait if wait else 0}, *events)
    if wait:
        left = PIN_DISABLED_AFTER - failures
        return LockError(429, f"Code incorrect, trop d'essais d'affilée : attends {_duration(wait)} avant de réessayer. "
                              f"Encore {left} essai{'s' if left > 1 else ''} avant le blocage du code PIN.",
                         wait=wait, tries_before_disable=left)
    left = FREE_TRIES - failures
    return LockError(401, f"Code incorrect. Encore {left} essai{'s' if left > 1 else ''} avant un blocage temporaire.",
                     tries_before_block=left)


def _duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    return f"{seconds // 3600} h"


def _check_pin(con: sqlite3.Connection, pin: str) -> bytes | None:
    """Vérifie le PIN en comptant l'essai et renvoie la clé des données (None : PIN juste, mais gardé en empreinte
    par une version sans coffre, et aucune donnée chiffrée encore). L'essai reste compté tant que les données ne s'ouvrent pas avec cette clé (voir
    _pin_proven). Lève LockError en cas d'échec ou de blocage."""
    row = _row(con)
    if not _pin_usable(row):
        if row["recovery_slot"]:
            raise LockError(423, "Ton nouveau code PIN n'a pas encore été choisi : déverrouille avec ton code de "
                                 "secours.", disabled=True, blocked=False)
        raise LockError(409, "Aucun code PIN n'est encore défini.")
    t = now()
    state = _pin_state(row, t)
    if state["disabled"]:
        raise LockError(423, "Le code PIN est bloqué après trop d'essais : déverrouille avec ton code de secours "
                             "ou la biométrie.", disabled=True, blocked=True)
    if state["wait"]:
        raise LockError(429, f"Trop d'essais : réessaie dans {_duration(state['wait'])}.", wait=state["wait"])
    failures = _charge(con, "pin_failures")                     # compté avant d'être vérifié
    key = None
    ok = isinstance(pin, str) and re.fullmatch(r"\d{6}", pin) is not None
    if ok and row["pin_slot"]:
        key = open_slot(row["pin_slot"], pin)
        ok = key is not None
    elif ok:
        ok = _legacy_allowed() and _matches(row["pin_hash"], pin)
    if ok and coffre.is_open() and (key is None or not coffre.same_key(key)):
        ok = False      # n'ouvre pas les données déjà ouvertes : enveloppe ou empreinte posée par un autre programme
    if not ok:
        raise _register_failure(con, failures, t)
    return key


def _pin_proven(con: sqlite3.Connection, key: bytes | None, pin: str) -> None:
    """Le PIN vient d'ouvrir les données (voir _prove) ; son enveloppe est refaite si le réglage de dérivation a
    été renforcé depuis sa création."""
    slot = _row(con)["pin_slot"]
    extra = {"pin_slot": make_slot(key, pin)} if key is not None and slot and _slot_outdated(slot) else {}
    _prove(con, "pin_failures", **extra)


def _verified_pin(con: sqlite3.Connection, pin: str) -> None:
    """PIN tapé pendant que les données sont ouvertes (reconfirmation, changement, nouveau code de secours) : il
    doit ouvrir CES données, pas une enveloppe posée à côté."""
    key = _check_pin(con, pin)
    if key is None or not coffre.same_key(key):     # données verrouillées entre-temps : rien n'est prouvé
        raise LockError(409, "Patrimoine vient d'être verrouillé : déverrouille-le de nouveau, puis recommence.")
    _pin_proven(con, key, pin)


def _opened(con: sqlite3.Connection, event: str, method: str, must_change: bool = False) -> dict:
    """Session ouverte ; on signale les essais ratés depuis la dernière ouverture (tentative d'intrusion ?)."""
    failed = failures_since_last_success(con)
    removed = _purge_untrusted(con)
    _record(con, None, (event, ""))
    return {"token": open_session(con, method, must_change=must_change), "must_change": must_change,
            "failed_attempts": failed} | ({"removed_devices": removed} if removed else {})


def unlock_pin(con: sqlite3.Connection, pin: str) -> dict:
    with _attempts:
        recovery = _unlock_with_pin(con, pin)
        return _opened(con, "pin_ok", "pin") | ({"recovery_code": recovery} if recovery else {})


def unlock_recovery(con: sqlite3.Connection, code: str) -> dict:
    with _attempts:
        row = _row(con)
        if not (row["recovery_slot"] or row["recovery_hash"]):
            raise LockError(409, "Aucun code de secours n'est défini.")
        if _recovery_in_progress():
            raise LockError(409, "Ce code de secours vient déjà de servir : choisis ton nouveau code PIN dans la "
                                 "fenêtre où tu l'as tapé (un nouveau code de secours te sera donné).")
        t = now()
        wait = _remaining("recovery", row["recovery_blocked_until"],
                          _recovery_wait_for(_failures(row, "recovery_failures")))
        if wait:
            raise LockError(429, f"Trop d'essais : réessaie dans {_duration(wait)}.", wait=wait)
        _not_busy()
        failures = _charge(con, "recovery_failures")            # compté avant d'être vérifié
        raw = normalize_recovery(code)
        key = None
        ok = len(raw) == RECOVERY_LENGTH
        if ok and row["recovery_slot"]:
            key = open_slot(row["recovery_slot"], raw)
            ok = key is not None
        elif ok:
            ok = _legacy_allowed() and _matches(row["recovery_hash"], raw)
        if ok and coffre.is_open() and (key is None or not coffre.same_key(key)):
            ok = False      # n'ouvre pas les données déjà ouvertes : enveloppe ou empreinte posée par un autre programme
        if not ok:
            wait = _recovery_wait_for(failures)
            if wait:
                _waits["recovery"] = mono() + wait
            _record(con, {"recovery_blocked_until": t + wait if wait else 0}, ("secours_echec", ""))
            if wait:
                raise LockError(429, f"Code de secours incorrect. Réessaie dans {_duration(wait)}.", wait=wait)
            raise LockError(401, "Code de secours incorrect.")
        if key is None:
            _encrypt_legacy(con, recovery=raw)
        else:
            _open_counted(con, key)
        # le code de secours prouve l'identité : nouveau PIN obligatoire, qui viendra avec un nouveau code de secours ;
        # d'ici là il ne resservira pas (voir _recovery_in_progress)
        _prove(con, "recovery_failures", "pin_failures")
        return _opened(con, "secours_ok", "secours", must_change=True)


def change_pin(con: sqlite3.Connection, session: Session, token: str, current: str | None, new: str,
               confirmation: str) -> str | None:
    """Nouveau PIN (la clé des données est enveloppée à nouveau) ; après un code de secours, renvoie aussi le
    nouveau code de secours (l'ancien ne doit plus servir)."""
    with _attempts:
        key = coffre.key()                  # une session n'existe que coffre ouvert
        if not session.must_change:
            _verified_pin(con, current or "")
        if new != confirmation:
            raise LockError(400, "Les deux nouveaux codes ne correspondent pas.")
        why = pin_problem(new)
        if why:
            raise LockError(400, why)
        row = _row(con)
        if open_slot(row["pin_slot"], new) is not None or _matches(row["pin_hash"], new):
            raise LockError(400, "Choisis un code différent de l'ancien.")
        # nouveau PIN (et, après un code de secours, nouveau code de secours) : les échecs des anciens ne comptent plus
        counters = ("pin_failures", "recovery_failures") if session.must_change else ("pin_failures",)
        values = {"pin_slot": make_slot(key, new), "pin_hash": None} | _zeroed(*counters)
        recovery = None
        if session.must_change:
            recovery, raw = new_recovery_code()
            values |= {"recovery_slot": make_slot(key, raw), "recovery_hash": None}
        _update(con, **values)
        _forget(*counters)
        session.must_change = False
        session.confirmed_until = mono() + CONFIRM_TTL
        close_other_sessions(token)
        log_event(con, "pin_change")
        if recovery:
            log_event(con, "secours_nouveau")
        return recovery


def regenerate_recovery(con: sqlite3.Connection, pin: str) -> str:
    with _attempts:
        key = coffre.key()
        _verified_pin(con, pin)
        shown, raw = new_recovery_code()
        _update(con, recovery_slot=make_slot(key, raw), recovery_hash=None, **_zeroed("recovery_failures"))
        _forget("recovery_failures")                # nouveau code : les échecs de l'ancien ne comptent plus
        log_event(con, "secours_nouveau")
        return shown


def reset(con: sqlite3.Connection) -> None:
    """Ligne de commande (« code oublié » sans code de secours) : efface PIN, secours et biométrie. La clé des
    données disparaît avec eux : le fichier chiffré, devenu illisible, est supprimé (une sauvegarde exportée se
    restaure ensuite). coffre.Occupe tant que l'application déverrouillée tourne : elle le réécrirait aussitôt."""
    with _attempts:
        row = _row(con)
        coffre.destroy()
        con.execute("DELETE FROM auth_passkeys")
        _update(con, pin_hash=None, recovery_hash=None, pin_slot=None, recovery_slot=None, pin_failures=0,
                pin_blocked_until=0, recovery_failures=0, recovery_blocked_until=0, preferred="pin",
                epoch=row["epoch"] + 1)
        forget_waits()
        close_all_sessions()
        log_event(con, "reinitialisation")


# --------------------------------------------------------------------------- biométrie (WebAuthn)
_challenges: dict[str, float] = {}      # défi (base64url) -> date limite ; un défi ne sert qu'une fois


def _remember_challenge(challenge: bytes, purpose: str) -> None:
    from webauthn.helpers import bytes_to_base64url
    t = mono()
    with _lock:
        for key in [k for k, exp in _challenges.items() if exp < t]:
            del _challenges[key]
        while len(_challenges) >= 20:                     # garde-fou mémoire
            _challenges.pop(next(iter(_challenges)))
        _challenges[f"{purpose}:{bytes_to_base64url(challenge)}"] = t + CHALLENGE_TTL


def _take_challenge(credential: dict, purpose: str) -> bytes:
    """Défi présent dans la réponse du navigateur, s'il a bien été émis ici et n'a pas encore servi."""
    from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, parse_client_data_json
    try:
        client_data = parse_client_data_json(base64url_to_bytes(credential["response"]["clientDataJSON"]))
        challenge = client_data.challenge
    except Exception as exc:
        raise LockError(400, "Réponse biométrique illisible.") from exc
    with _lock:
        expires = _challenges.pop(f"{purpose}:{bytes_to_base64url(challenge)}", None)
    if not expires or expires < mono():
        raise LockError(400, "Demande biométrique expirée ou déjà utilisée : réessaie.")
    return challenge


def expected_origin(port: int, scheme: str = "http") -> str:
    """Origine attendue dans la réponse du navigateur : localhost, le port où CE serveur écoute et le schéma de la
    connexion elle-même (https si elle est chiffrée, voir web/aiguillage.py). Jamais déduite de l'en-tête Host, que
    n'importe quel programme peut falsifier (une page piégée sur un autre port de localhost pourrait sinon faire
    valider sa propre réponse biométrique)."""
    return f"{'https' if scheme == 'https' else 'http'}://{RP_ID}:{int(port)}"


def check_host(host: str) -> None:
    if (host or "").split(":")[0] != RP_ID:
        raise LockError(400, f"La biométrie fonctionne seulement à l'adresse localhost (pas {host}).")


def _purge_untrusted(con: sqlite3.Connection, only_id: int | None = None) -> int:
    """Données ouvertes : retire les appareils que Patrimoine n'a pas inscrits avec ces données (sans étiquette, ou
    avec une fausse). Ils ne peuvent rien prouver ; un appareil inscrit par une version précédente se réinscrit
    (décision C2). Si verrou.sqlite refuse l'écriture, ils restent là, mais refusés à chaque usage."""
    if not coffre.is_open():
        return 0
    key = coffre.key()
    if only_id is None:
        rows = con.execute("SELECT * FROM auth_passkeys").fetchall()
    else:
        rows = con.execute("SELECT * FROM auth_passkeys WHERE id = ?", (only_id,)).fetchall()
    bad = [r["id"] for r in rows if not _trusted(r, key)]
    if not bad:
        return 0
    try:
        con.executemany("DELETE FROM auth_passkeys WHERE id = ?", [(i,) for i in bad])
        if not con.execute("SELECT COUNT(*) FROM auth_passkeys").fetchone()[0]:
            _set(con, {"preferred": "pin"})
        for _ in bad:
            _note(con, "bio_retrait", "appareil non reconnu")
        con.commit()
    except sqlite3.Error:
        _rollback(con)
        log.warning("appareils biométriques non reconnus : retrait impossible pour l'instant")
        return 0
    invalidate_policy()
    return len(bad)


def list_passkeys(con: sqlite3.Connection) -> list[dict]:
    _purge_untrusted(con)
    return [{"id": r["id"], "name": r["name"], "created_at": r["created_at"], "last_used_at": r["last_used_at"],
             "opens_data": bool(r["prf_slot"])}
            for r in con.execute("SELECT id, name, created_at, last_used_at, prf_slot FROM auth_passkeys ORDER BY id")]


def _prf_salt(con: sqlite3.Connection) -> str:
    """« Sel » PRF demandé à l'authentificateur (non secret) : propre à cette installation de Patrimoine."""
    user_id = _row(con)["webauthn_user_id"] or ""
    return base64.urlsafe_b64encode(hashlib.sha256(PRF_SALT_INFO + user_id.encode()).digest()).rstrip(b"=").decode()


def _keep_prf(con: sqlite3.Connection, row: sqlite3.Row, output: bytes | None) -> None:
    """Données ouvertes et biométrie vérifiée avec un secret PRF : la première fois, la clé des données reçoit une
    enveloppe que cette clé d'accès seule sait ouvrir (biométrie suffisante dès le redémarrage). Une enveloppe
    existante n'est jamais remplacée par ce que le navigateur envoie : pour en changer, retirer puis rajouter
    l'appareil."""
    if output is None or row["prf_slot"] or not coffre.is_open():
        return
    con.execute("UPDATE auth_passkeys SET prf_slot = ?, prf_salt = ? WHERE id = ?",
                (make_prf_slot(coffre.key(), output, row["credential_id"]), row["prf_salt"] or _prf_salt(con),
                 row["id"]))
    con.commit()
    log_event(con, "bio_prf")


def registration_options(con: sqlite3.Connection) -> dict:
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, AuthenticatorTransport,
                                          PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                          UserVerificationRequirement)
    row = _row(con)
    if not row["webauthn_user_id"]:
        _update(con, webauthn_user_id=secrets.token_urlsafe(16))
        row = _row(con)
    exclude = []
    for p in con.execute("SELECT credential_id, transports FROM auth_passkeys"):
        transports = []
        for t in json.loads(p["transports"] or "[]"):
            try:
                transports.append(AuthenticatorTransport(t))
            except ValueError:
                pass
        exclude.append(PublicKeyCredentialDescriptor(id=base64url_to_bytes(p["credential_id"]),
                                                     transports=transports or None))
    options = generate_registration_options(
        rp_id=RP_ID, rp_name=RP_NAME, user_name="patrimoine", user_display_name="Patrimoine",
        user_id=row["webauthn_user_id"].encode(), timeout=120000, exclude_credentials=exclude,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED))
    _remember_challenge(options.challenge, "inscription")
    data = json.loads(options_to_json(options))
    data["extensions"] = {"prf": {"eval": {"first": _prf_salt(con)}}}
    return data


def register_passkey(con: sqlite3.Connection, credential: dict, origin: str, attachment: str = "",
                     prf: str | None = None) -> dict:
    from webauthn import verify_registration_response
    from webauthn.helpers import bytes_to_base64url
    from webauthn.helpers.exceptions import WebAuthnException
    if not isinstance(credential, dict):
        raise LockError(400, "Réponse biométrique illisible.")
    challenge = _take_challenge(credential, "inscription")
    try:
        verified = verify_registration_response(credential=credential, expected_challenge=challenge,
                                                expected_rp_id=RP_ID, expected_origin=origin,
                                                require_user_verification=True)
    except Exception as exc:                    # aucune trace interne renvoyée
        raise LockError(400, "La biométrie n'a pas pu être vérifiée : recommence.") from exc
    transports = [t for t in ((credential.get("response") or {}).get("transports") or [])
                  if t in ("usb", "nfc", "ble", "smart-card", "internal", "cable", "hybrid")]
    label = "Cet appareil" if attachment == "platform" else (
        "Téléphone ou clé de sécurité" if attachment == "cross-platform" else "Clé d'accès")
    name = f"{label} · ajoutée le {date.today().strftime('%d/%m/%Y')}"
    try:
        cred_id = bytes_to_base64url(verified.credential_id)
        cur = con.execute("INSERT INTO auth_passkeys(credential_id, public_key, sign_count, transports, name, created_at, "
                          "prf_salt, tag) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (cred_id, verified.credential_public_key, verified.sign_count, json.dumps(transports), name,
                           datetime.now().isoformat(timespec="seconds"), _prf_salt(con),
                           passkey_tag(coffre.key(), cred_id, verified.credential_public_key)))
    except sqlite3.IntegrityError as exc:
        raise LockError(409, "Cette clé d'accès est déjà enregistrée.") from exc
    con.commit()
    log_event(con, "bio_ajout", label)
    row = con.execute("SELECT * FROM auth_passkeys WHERE id = ?", (cur.lastrowid,)).fetchone()
    _keep_prf(con, row, prf_output(prf))     # secret PRF calculé dès l'inscription (selon l'appareil)
    return {"id": cur.lastrowid, "name": name, "opens_data": bool(
        con.execute("SELECT prf_slot FROM auth_passkeys WHERE id = ?", (cur.lastrowid,)).fetchone()[0])}


def delete_passkey(con: sqlite3.Connection, passkey_id: int) -> None:
    deleted = con.execute("DELETE FROM auth_passkeys WHERE id = ?", (passkey_id,)).rowcount
    if not con.execute("SELECT COUNT(*) FROM auth_passkeys").fetchone()[0]:
        _update(con, preferred="pin")
    con.commit()
    if deleted:
        log_event(con, "bio_retrait")


def authentication_options(con: sqlite3.Connection) -> dict:
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.structs import (AuthenticatorTransport, PublicKeyCredentialDescriptor,
                                          UserVerificationRequirement)
    if not configured(con):
        raise LockError(409, "Aucun code PIN n'est encore défini.")
    _purge_untrusted(con)
    rows = con.execute("SELECT id, credential_id, transports, prf_salt, prf_slot FROM auth_passkeys").fetchall()
    if not rows:
        raise LockError(404, "Aucune biométrie n'est enregistrée : utilise ton code PIN.")
    if not coffre.is_open():
        # données fermées (après un redémarrage) : seules les clés d'accès qui savent les ouvrir sont proposées
        rows = [p for p in rows if p["prf_slot"]]
        if not rows:
            raise LockError(409, PIN_FIRST, pin_first=True)
    salt = _prf_salt(con)
    if any(not p["prf_salt"] for p in rows):          # appareils inscrits avant la biométrie « PRF »
        con.execute("UPDATE auth_passkeys SET prf_salt = ? WHERE prf_salt IS NULL", (salt,))
        con.commit()
    allow = []
    for p in rows:
        transports = []
        for t in json.loads(p["transports"] or "[]"):
            try:
                transports.append(AuthenticatorTransport(t))
            except ValueError:
                pass
        allow.append(PublicKeyCredentialDescriptor(id=base64url_to_bytes(p["credential_id"]),
                                                   transports=transports or None))
    options = generate_authentication_options(rp_id=RP_ID, allow_credentials=allow, timeout=120000,
                                              user_verification=UserVerificationRequirement.REQUIRED)
    _remember_challenge(options.challenge, "deverrouillage")
    data = json.loads(options_to_json(options))
    data["extensions"] = {"prf": {"evalByCredential": {p["credential_id"]: {"first": p["prf_salt"] or salt}
                                                       for p in rows}}}
    return data


def _verify_assertion(con: sqlite3.Connection, credential: dict, origin: str) -> sqlite3.Row:
    """Vérifie une réponse biométrique (défi émis ici, origine, signature, vérification de l'utilisateur)."""
    from webauthn import verify_authentication_response
    from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
    if not isinstance(credential, dict):
        raise LockError(400, "Réponse biométrique illisible.")
    challenge = _take_challenge(credential, "deverrouillage")
    try:
        cred_id = bytes_to_base64url(base64url_to_bytes(str(credential.get("rawId") or credential.get("id") or "")))
    except Exception as exc:
        raise LockError(400, "Réponse biométrique illisible.") from exc
    row = con.execute("SELECT * FROM auth_passkeys WHERE credential_id = ?", (cred_id,)).fetchone()
    if row is None:
        log_event(con, "bio_echec", "clé inconnue")
        raise LockError(401, "Cette clé d'accès n'est pas (ou plus) enregistrée dans Patrimoine.")
    if coffre.is_open() and not _trusted(row, coffre.key()):
        _purge_untrusted(con, row["id"])
        _record(con, None, ("bio_echec", "appareil non reconnu"))
        raise LockError(401, DEVICE_UNKNOWN)
    try:
        verified = verify_authentication_response(credential=credential, expected_challenge=challenge,
                                                  expected_rp_id=RP_ID, expected_origin=origin,
                                                  credential_public_key=row["public_key"],
                                                  credential_current_sign_count=row["sign_count"],
                                                  require_user_verification=True)
    except Exception as exc:                    # signature, origine, site, vérification absente…
        log_event(con, "bio_echec", "vérification refusée")
        raise LockError(401, "Biométrie refusée : la vérification a échoué. Utilise ton code PIN.") from exc
    con.execute("UPDATE auth_passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?",
                (verified.new_sign_count, datetime.now().isoformat(timespec="seconds"), row["id"]))
    con.commit()
    return row


def unlock_passkey(con: sqlite3.Connection, credential: dict, origin: str, prf: str | None = None) -> dict:
    """Biométrie vérifiée (défi, origine, signature, vérification de l'utilisateur). Données fermées (après un
    redémarrage) : elles s'ouvrent avec l'enveloppe PRF de cette clé d'accès, sinon le PIN reste nécessaire."""
    with _attempts:
        if not coffre.is_open() and not con.execute("SELECT 1 FROM auth_passkeys WHERE prf_slot IS NOT NULL").fetchone():
            raise LockError(409, PIN_FIRST, pin_first=True)
        row = _verify_assertion(con, credential, origin)
        output = prf_output(prf)
        if coffre.is_open():
            _keep_prf(con, row, output)
        else:
            key = open_prf_slot(row["prf_slot"], output, row["credential_id"])
            if key is None:
                log_event(con, "bio_echec", "données non ouvertes (secret de l'appareil absent ou différent)")
                raise LockError(409, PIN_FIRST, pin_first=True)
            if not _trusted(row, key):              # étiquette absente ou fausse : rien n'est ouvert
                _record(con, None, ("bio_echec", "appareil non reconnu"))
                raise LockError(401, DEVICE_UNKNOWN)
            _open_vault(con, key)                   # et la clé doit ouvrir les données
        # la biométrie prouve l'identité : le PIN redevient utilisable s'il était bloqué
        _prove(con, "pin_failures")
        return _opened(con, "bio_ok", "biometrie")


def confirm_passkey(con: sqlite3.Connection, session: Session, credential: dict, origin: str,
                    prf: str | None = None) -> None:
    with _attempts:
        if not coffre.is_open():                    # appareil vérifiable seulement données ouvertes
            raise LockError(401, "Patrimoine vient d'être verrouillé : déverrouille-le de nouveau, puis recommence.")
        row = _verify_assertion(con, credential, origin)
        _keep_prf(con, row, prf_output(prf))
        session.confirmed_until = mono() + CONFIRM_TTL
        log_event(con, "confirmation", "biométrie")
