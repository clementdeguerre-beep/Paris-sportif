"""Connexion automatique aux banques par Enable Banking (DSP2, lecture seule).

Le mode « restricted production » d'Enable Banking est gratuit pour un usage personnel et non
commercial : l'application n'accède qu'aux comptes que l'on a soi-même reliés dans le panneau
d'Enable Banking (https://enablebanking.com/cp/applications).

Déroulé :
1. dans le panneau, l'utilisateur crée une application « Production », y déclare l'adresse de
   retour et télécharge la clé privée (.pem) ; il relie ses comptes pour activer le mode gratuit ;
2. dans Patrimoine, il saisit l'identifiant de l'application et dépose la clé ;
3. « Ajouter une banque » : POST /auth donne l'adresse de la banque, où l'utilisateur s'identifie ;
4. la banque renvoie vers l'adresse de retour avec `?code=…&state=…` ; POST /sessions ouvre une
   session (jusqu'à 180 jours selon la banque) et liste les comptes ;
5. synchronisation : GET /accounts/{uid}/balances et /accounts/{uid}/transactions
   (pages successives avec `continuation_key`). Seules les opérations comptabilisées (BOOK)
   sont gardées : les opérations en attente peuvent encore changer.

Authentification : jeton JWT RS256 signé avec la clé privée ; en-tête `kid` = identifiant de
l'application ; `iss` = enablebanking.com, `aud` = api.enablebanking.com, durée de vie d'une heure
(24 h au plus acceptées). La clé est gardée dans le coffre (chiffrée sur le disque avec les données,
voir coffre.py) et n'est jamais renvoyée à l'interface.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import jwt

from patrimoine import coffre, config, store
from patrimoine.importers.csvbank import Row
from patrimoine.textutil import clean_spaces, normalize

DEFAULT_API = "https://api.enablebanking.com"


def api_base() -> str:
    """PATRIMOINE_EB_API : autre adresse d'API pour les essais contre une fausse API locale. Seules une adresse
    https ou une adresse locale sont acceptées : les données bancaires ne circulent jamais en clair sur le réseau."""
    url = os.environ.get("PATRIMOINE_EB_API") or DEFAULT_API
    parsed = urlparse(url)
    if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")):
        return url
    return DEFAULT_API


API = api_base()
CONTROL_PANEL = "https://enablebanking.com/cp/applications"
# pages à indiquer dans le formulaire d'une application « Production » (usage personnel)
PRIVACY_URL = ("https://github.com/clementdeguerre-beep/Paris-sportif/blob/claude/magical-cray-hh3qpu/"
               "patrimoine/CONFIDENTIALITE.md")
TERMS_URL = PRIVACY_URL + "#conditions-dutilisation"
SYNC_EVERY = timedelta(hours=6)          # les banques limitent les consultations sans l'utilisateur à 4 par jour
FIRST_SYNC_DAYS = 365                    # la banque renvoie ce qu'elle a (souvent 90 jours au moins)
# solde préféré : comptabilisé du moment, puis comptabilisé de clôture, puis disponible…
BALANCE_ORDER = ["ITBD", "CLBD", "ITAV", "XPCD", "CLAV", "OPBD", "OTHR", "INFO", "PRCD"]
ACCOUNT_KIND = {"SVGS": "epargne", "CACC": "courant", "CARD": "courant", "TRAN": "courant", "LOAN": "credit"}


APP_ID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
AMOUNT_RE = re.compile(r"[+-]?\d{1,13}(?:[.,]\d{1,6})?")
UNKNOWN_RETURN = ("Retour de la banque non reconnu (demande expirée ou déjà utilisée) : recommence depuis "
                  "« Ajouter une banque » si la connexion n'apparaît pas.")
# refus de la banque (codes OAuth 2.0, RFC 6749 § 4.1.2.1) : messages fixes, jamais le texte libre de l'adresse
# de retour (error_description), qu'un tiers qui aurait vu l'adresse pourrait choisir
REFUSALS = {
    "access_denied": "Autorisation refusée ou annulée à la banque : rien n'a été relié. Recommence depuis "
                     "« Ajouter une banque » si c'était une erreur.",
    "temporarily_unavailable": "La banque est momentanément indisponible : réessaie un peu plus tard.",
    "server_error": "La banque a rencontré une erreur pendant l'autorisation : réessaie un peu plus tard.",
}
REFUSAL_OTHER = ("La banque a refusé la demande d'autorisation (erreur technique{code}). Réessaie ; si cela se "
                 "répète, vérifie la configuration dans le panneau Enable Banking.")


def refusal_message(error: str) -> str:
    """Message fixe pour un refus de la banque ; le code inconnu n'est repris que s'il ressemble à un code."""
    code = (error or "").strip().lower()
    if code in REFUSALS:
        return REFUSALS[code]
    shown = f" « {code} »" if re.fullmatch(r"[a-z0-9_.-]{1,40}", code) else ""
    return REFUSAL_OTHER.format(code=shown)


log = logging.getLogger("patrimoine.banque")


class BankError(Exception):
    """Erreur affichée telle quelle à l'utilisateur ; status et detail gardent la réponse d'Enable Banking."""

    def __init__(self, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail

    @property
    def wrong_period(self) -> bool:
        """La banque refuse la période d'historique demandée (trop longue, date de fin manquante…)."""
        return self.status in (400, 422) and "period" in (self.detail or "").lower()


def default_redirect() -> str:
    return f"http://localhost:{config.PORT}/api/banques/retour"


def key_path() -> Path:
    """Clé des versions précédentes, en clair à côté des données : rangée dans le coffre à son ouverture."""
    return config.data_dir() / "enablebanking.pem"


def stored_key(con: sqlite3.Connection) -> str | None:
    row = con.execute("SELECT private_key FROM bank_secret WHERE id = 1").fetchone()
    return row[0] if row else None


def adopt_key_file(con: sqlite3.Connection) -> None:
    """À l'ouverture du coffre : la clé .pem d'une version précédente y entre (chiffrée), puis le fichier en clair
    est supprimé, seulement une fois le coffre réécrit sur le disque. Un fichier qui ne correspond pas à la clé
    gardée (déposé à la main ?) reste là : on ne supprime pas ce qu'on n'a pas repris."""
    path = key_path()
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8")
    current = stored_key(con)
    if not current and text.strip():
        con.execute("INSERT OR REPLACE INTO bank_secret(id, private_key) VALUES (1, ?)", (text.strip() + "\n",))
        con.commit()
        current = text.strip() + "\n"
    if current and current.strip() == text.strip():
        coffre.persist()
        path.unlink(missing_ok=True)
    else:
        log.warning("clé Enable Banking : le fichier .pem ne correspond pas à la clé gardée, il est laissé en place")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- client HTTP
class Client:
    def __init__(self, app_id: str, private_key: str, http: httpx.Client | None = None, base: str | None = None):
        self.app_id = app_id.strip()
        self.key = private_key
        self.base = (base or API).rstrip("/")
        self.http = http or httpx.Client(timeout=40)
        self._token: str | None = None
        self._exp = 0

    def token(self) -> str:
        now = int(time.time())
        if not self._token or now > self._exp - 60:
            self._exp = now + 3600
            self._token = jwt.encode({"iss": "enablebanking.com", "aud": "api.enablebanking.com",
                                      "iat": now, "exp": self._exp},
                                     self.key, algorithm="RS256", headers={"kid": self.app_id})
        return self._token

    def request(self, method: str, path: str, *, params: dict | None = None, json: dict | None = None) -> dict:
        try:
            r = self.http.request(method, self.base + path, params=params, json=json,
                                  headers={"Authorization": f"Bearer {self.token()}"})
        except httpx.HTTPError as exc:
            raise BankError(f"Enable Banking injoignable ({exc.__class__.__name__}) : vérifie la connexion "
                            "internet et réessaie.") from exc
        if r.status_code >= 400:
            raise BankError(error_message(r.status_code, r, self.app_id), r.status_code, response_detail(r))
        if not r.content:
            return {}
        return r.json()

    # appels de l'API
    def application(self) -> dict:
        return self.request("GET", "/application")

    def aspsps(self, country: str) -> list[dict]:
        return self.request("GET", "/aspsps", params={"country": country.upper()}).get("aspsps", [])

    def start_auth(self, name: str, country: str, redirect_url: str, state: str, valid_until: str) -> dict:
        return self.request("POST", "/auth", json={
            "access": {"valid_until": valid_until}, "aspsp": {"name": name, "country": country},
            "state": state, "redirect_url": redirect_url, "psu_type": "personal"})

    def create_session(self, code: str) -> dict:
        return self.request("POST", "/sessions", json={"code": code})

    def delete_session(self, session_id: str) -> None:
        self.request("DELETE", f"/sessions/{session_id}")

    def balances(self, uid: str) -> list[dict]:
        return self.request("GET", f"/accounts/{uid}/balances").get("balances", [])

    def transactions(self, uid: str, date_from: str, date_to: str | None = None) -> list[dict]:
        out: list[dict] = []
        base = {"date_from": date_from} | ({"date_to": date_to} if date_to else {})
        params: dict = dict(base)
        for _ in range(100):                         # garde-fou contre une pagination sans fin
            page = self.request("GET", f"/accounts/{uid}/transactions", params=params)
            out += page.get("transactions") or []
            key = page.get("continuation_key")
            if not key:
                break
            params = base | {"continuation_key": key}
        return out


def response_detail(response) -> str:
    try:
        data = response.json()
        return str(data.get("message") or data.get("detail") or data.get("error") or "")
    except ValueError:
        return (response.text or "")[:200]


def error_message(status: int, response, app_id: str = "") -> str:
    detail = ""
    try:
        data = response.json()
        detail = data.get("message") or data.get("detail") or data.get("error") or ""
        if isinstance(detail, (dict, list)):
            detail = str(detail)
    except ValueError:
        detail = (response.text or "")[:200]
    if "application" in str(detail).lower() and "not exist" in str(detail).lower():
        return (f"Enable Banking ne connaît pas l'application « {app_id} ». Vérifie l'identifiant dans la "
                "configuration : il doit être exactement celui affiché dans le panneau Enable Banking, entre "
                "parenthèses après le nom de l'application, et le fichier .pem déposé doit porter ce même nom.")
    if status == 401:
        return ("Enable Banking refuse l'identification : l'identifiant de l'application et la clé privée (.pem) "
                "ne correspondent pas, ou l'application n'est pas encore activée (« Activate by linking accounts » "
                f"dans le panneau). {detail}").strip()
    if status == 429:
        return ("La banque limite le nombre de consultations (4 par jour sans toi) : réessaie plus tard. "
                f"{detail}").strip()
    if status == 403:
        return ("Accès refusé : l'application n'est peut-être pas encore activée (« Activate by linking accounts » "
                "dans le panneau Enable Banking), ou ce compte n'y a pas été relié, ou l'accord a expiré. "
                f"{detail}").strip()
    return f"Enable Banking a répondu {status} : {detail or 'erreur inconnue'}."


# --------------------------------------------------------------------------- configuration
def configured(con: sqlite3.Connection) -> bool:
    return bool(store.get_settings(con).get("eb_app_id")) and bool(stored_key(con))


def save_credentials(con: sqlite3.Connection, app_id: str, private_key: str | None, redirect_url: str) -> None:
    app_id = app_id.strip()
    if not app_id:
        raise BankError("Indique l'identifiant de l'application (Application ID).")
    if not APP_ID_RE.match(app_id):
        raise BankError(f"« {app_id} » n'est pas un identifiant d'application Enable Banking. Il ressemble à "
                        "7e670dee-b8f0-4bc8-bf1f-5a5d5d32cd1f (lettres et chiffres séparés par des tirets) : c'est "
                        "celui affiché entre parenthèses après le nom de l'application dans le panneau, et le nom "
                        "du fichier .pem. Ton navigateur a peut-être rempli la case tout seul.")
    redirect_url = redirect_url.strip() or default_redirect()
    if not redirect_url.startswith(("http://", "https://")):
        raise BankError("L'adresse de retour doit commencer par http:// ou https://.")
    if private_key:
        private_key = private_key.strip() + "\n"
        try:
            jwt.encode({"test": 1}, private_key, algorithm="RS256")
        except Exception as exc:
            raise BankError("Cette clé privée n'est pas lisible : dépose le fichier .pem téléchargé lors de la "
                            "création de l'application.") from exc
        con.execute("INSERT OR REPLACE INTO bank_secret(id, private_key) VALUES (1, ?)", (private_key,))
    elif not stored_key(con):
        raise BankError("Dépose la clé privée (.pem) de l'application.")
    store.set_settings(con, {"eb_app_id": app_id, "eb_redirect_url": redirect_url})
    con.commit()
    key_path().unlink(missing_ok=True)          # ancienne copie en clair d'une version précédente


def forget_credentials(con: sqlite3.Connection) -> None:
    con.execute("DELETE FROM bank_secret")
    store.set_settings(con, {"eb_app_id": "", "eb_redirect_url": ""})
    con.commit()
    key_path().unlink(missing_ok=True)


def client_for(con: sqlite3.Connection, http: httpx.Client | None = None) -> Client:
    s = store.get_settings(con)
    key = stored_key(con)
    if not s.get("eb_app_id") or not key:
        raise BankError("Connexion automatique pas encore configurée.")
    return Client(s["eb_app_id"], key, http=http)


def redirect_url(con: sqlite3.Connection) -> str:
    return store.get_settings(con).get("eb_redirect_url") or default_redirect()


# --------------------------------------------------------------------------- liens avec les banques
def start(con: sqlite3.Connection, client: Client, name: str, country: str, *, link_id: int | None = None,
          max_validity_s: int | None = None) -> str:
    """Prépare l'autorisation et renvoie l'adresse de la banque où l'utilisateur doit s'identifier."""
    state = secrets.token_urlsafe(24)
    days = 180
    if max_validity_s:
        days = max(1, min(days, int(max_validity_s // 86400)))
    valid_until = (now_utc() + timedelta(days=days) - timedelta(hours=1)).isoformat(timespec="seconds")
    res = client.start_auth(name, country, redirect_url(con), state, valid_until)
    if not res.get("url"):
        raise BankError("Enable Banking n'a pas donné d'adresse de connexion.")
    if not str(res["url"]).startswith("https://"):     # l'interface ouvre cette adresse : jamais autre chose que https
        raise BankError("Enable Banking a renvoyé une adresse de connexion inattendue (pas en https) : connexion annulée.")
    if link_id:
        con.execute("UPDATE bank_links SET state = ?, status = 'reconnexion', last_error = NULL WHERE id = ?",
                    (state, link_id))
    else:
        con.execute("INSERT INTO bank_links(provider, aspsp_name, aspsp_country, state, status, created_at) "
                    "VALUES ('enablebanking', ?, ?, ?, 'en_attente', ?)", (name, country.upper(), state, store.now_iso()))
    con.commit()
    return res["url"]


def pending(con: sqlite3.Connection, state: str) -> bool:
    """Une demande de connexion attend-elle ce « state » (jeton à usage unique tiré au hasard par start) ?"""
    return bool(state) and con.execute("SELECT 1 FROM bank_links WHERE state = ?", (state,)).fetchone() is not None


def finish(con: sqlite3.Connection, code: str, state: str, error: str = "", description: str = "",
           client: Client | None = None) -> int:
    """Retour de la banque, que le navigateur y soit renvoyé ou que l'adresse soit collée : ouvre la session et
    renvoie le numéro du lien. N'importe quel site peut fabriquer une adresse de retour : seule une demande en cours
    (« state » connu d'ici seulement) est traitée, et un refus n'affiche qu'un message fixe choisi d'après le code
    d'erreur (le texte libre `description` n'est jamais montré)."""
    if not pending(con, state):
        raise BankError(UNKNOWN_RETURN)
    if error:
        raise BankError(refusal_message(error))
    if not code:
        raise BankError("Retour de la banque sans code d'autorisation.")
    return complete(con, client or client_for(con), code, state)


def finish_pasted(con: sqlite3.Connection, url: str, client: Client | None = None) -> int:
    """Adresse de retour collée par l'utilisateur quand la page de retour ne s'est pas affichée."""
    query = parse_qs(urlparse(url.strip()).query)
    get = lambda key: (query.get(key) or [""])[0]               # noqa: E731
    if not get("state") and not get("error"):
        raise BankError("Cette adresse ne contient pas de code d'autorisation (paramètres code et state) : copie "
                        "l'adresse complète de la page où la banque t'a renvoyé.")
    return finish(con, get("code"), get("state"), get("error"), get("error_description"), client)


def complete(con: sqlite3.Connection, client: Client, code: str, state: str) -> int:
    """Ouvre la session à partir du code renvoyé par la banque ; renvoie le numéro du lien."""
    link = con.execute("SELECT * FROM bank_links WHERE state = ?", (state,)).fetchone()
    if link is None:
        raise BankError("Demande de connexion inconnue ou déjà utilisée : recommence depuis « Ajouter une banque ».")
    session = client.create_session(code)
    session_id = session.get("session_id")
    if not session_id:
        raise BankError("Enable Banking n'a pas ouvert de session.")
    valid_until = (session.get("access") or {}).get("valid_until")
    old_session = link["session_id"]
    con.execute("UPDATE bank_links SET session_id = ?, valid_until = ?, status = 'actif', state = NULL, "
                "last_error = NULL WHERE id = ?", (session_id, valid_until, link["id"]))
    # les identifiants de compte changent à chaque session : on retrouve les comptes suivis par leur IBAN
    previous = {r["iban"]: r["account_id"] for r in con.execute(
        "SELECT iban, account_id FROM bank_accounts WHERE iban != '' AND account_id IS NOT NULL")}
    con.execute("DELETE FROM bank_accounts WHERE link_id = ?", (link["id"],))
    for acc in session.get("accounts") or []:
        uid = acc.get("uid")
        if not uid:
            continue
        iban = ((acc.get("account_id") or {}).get("iban") or "").replace(" ", "")
        name = clean_spaces(acc.get("name") or acc.get("product") or acc.get("details") or "") or "Compte"
        con.execute("INSERT OR REPLACE INTO bank_accounts(uid, link_id, account_id, name, iban, currency, kind, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (uid, link["id"], previous.get(iban) if iban else None, name, iban,
                     (acc.get("currency") or "EUR").upper(), ACCOUNT_KIND.get(acc.get("cash_account_type") or "", "courant"),
                     store.now_iso()))
    con.commit()
    if old_session and old_session != session_id:
        try:
            client.delete_session(old_session)
        except BankError:
            pass
    return link["id"]


def map_accounts(con: sqlite3.Connection, choices: list[dict]) -> None:
    """Relie chaque compte bancaire à un compte de Patrimoine (existant, nouveau ou aucun)."""
    for c in choices:
        ba = con.execute("SELECT b.*, l.aspsp_name FROM bank_accounts b JOIN bank_links l ON l.id = b.link_id "
                         "WHERE b.uid = ?", (c["uid"],)).fetchone()
        if ba is None:
            raise BankError("Compte bancaire inconnu : recommence la connexion.")
        target = c.get("account_id")
        if target == "new":
            target = store.create_account(con, c.get("name") or ba["name"], ba["aspsp_name"],
                                          c.get("type") or ba["kind"], None)
        elif target in (None, "", 0, "0", "none"):
            target = None
        else:
            target = int(target)
            store.get_account(con, target)
        con.execute("UPDATE bank_accounts SET account_id = ? WHERE uid = ?", (target, c["uid"]))
    con.commit()


def remove_link(con: sqlite3.Connection, link_id: int, client: Client | None = None) -> None:
    link = con.execute("SELECT * FROM bank_links WHERE id = ?", (link_id,)).fetchone()
    if link is None:
        return
    if client and link["session_id"]:
        try:
            client.delete_session(link["session_id"])
        except BankError:
            pass
    con.execute("DELETE FROM bank_links WHERE id = ?", (link_id,))
    con.commit()


# --------------------------------------------------------------------------- synchronisation
def bank_amount(value) -> float | None:
    """Montant envoyé par la banque (« 12.50 ») ; None s'il est illisible ou absurde. Les données d'un tiers ne
    passent pas par float() tel quel : « 1e400 », « Infinity » ou « NaN » y deviennent des nombres que la suite
    ne sait pas ranger (la synchronisation entière plantait), « 99999999999999999 » dépasse ce que la base stocke."""
    text = str(value if value is not None else "").strip()
    if not AMOUNT_RE.fullmatch(text):
        return None
    amount = float(text.replace(",", "."))
    return amount if abs(amount) <= store.MAX_EUROS else None


def to_row(t: dict) -> Row | None:
    """Opération Enable Banking -> ligne d'import (None si en attente, en devise ou illisible)."""
    if (t.get("status") or "BOOK").upper() != "BOOK":
        return None
    money = t.get("transaction_amount") or {}
    value = bank_amount(money.get("amount"))
    if value is None:
        return None
    value = abs(value)
    if (money.get("currency") or "EUR").upper() != "EUR":
        return None
    sign = -1 if (t.get("credit_debit_indicator") or "").upper() == "DBIT" else 1
    cents = sign * int(round(value * 100))
    day = str(t.get("transaction_date") or t.get("booking_date") or t.get("value_date") or "")[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        return None
    party = (t.get("creditor") if sign < 0 else t.get("debtor")) or {}
    party_name = clean_spaces(party.get("name") if isinstance(party, dict) else "")
    info = clean_spaces(" ".join(str(x) for x in (t.get("remittance_information") or []) if x))
    label = info or party_name or clean_spaces(t.get("note") or "") or "(sans libellé)"
    extra = party_name if party_name and normalize(party_name) not in normalize(label) else ""
    ref = t.get("entry_reference") or t.get("transaction_id")
    key = f"eb:{ref}" if ref else f"eb:{str(t.get('booking_date') or day)[:10]}|{cents}"
    return Row(day, label, extra, cents, None, "", key=key)


def pick_balance(balances: list[dict], today: date) -> tuple[int, date] | None:
    by_type = {}
    for b in balances:
        by_type.setdefault((b.get("balance_type") or "OTHR").upper(), b)
    for kind in BALANCE_ORDER + list(by_type):
        b = by_type.get(kind)
        if not b:
            continue
        value = bank_amount((b.get("balance_amount") or {}).get("amount"))
        if value is None:
            continue
        on = today
        if kind in ("CLBD", "CLAV", "OPBD") and b.get("reference_date"):
            try:
                on = min(date.fromisoformat(str(b["reference_date"])[:10]), today)
            except ValueError:
                pass
        return int(round(value * 100)), on
    return None


def drop_overlap(con: sqlite3.Connection, account_id: int, rows: list[Row]) -> list[Row]:
    """Écarte les opérations déjà importées par un relevé CSV/OFX (même montant, à 3 jours près)."""
    if not rows:
        return rows
    days = [date.fromisoformat(r.date) for r in rows]
    lo, hi = (min(days) - timedelta(days=3)).isoformat(), (max(days) + timedelta(days=3)).isoformat()
    pool: dict[int, list[date]] = defaultdict(list)
    for r in con.execute("SELECT date, amount_cents FROM transactions WHERE account_id = ? AND date BETWEEN ? AND ? "
                         "AND dedupe_key NOT LIKE 'eb:%'", (account_id, lo, hi)):
        pool[r["amount_cents"]].append(date.fromisoformat(r["date"]))
    out = []
    for r, d in zip(rows, days):
        candidates = pool.get(r.amount_cents) or []
        hit = next((i for i, x in enumerate(candidates) if abs((x - d).days) <= 3), None)
        if hit is None:
            out.append(r)
        else:
            candidates.pop(hit)
    return out


def fetch_transactions(client: Client, uid: str, since: date, today: date) -> list[dict]:
    """Opérations depuis `since` ; si la banque refuse la période (La Banque Postale accepte moins d'un an
    d'historique), on réessaie avec une date de fin, puis avec des périodes plus courtes."""
    attempts = [(since, None), (since, today)]
    for days in (180, 89, 30):
        start = today - timedelta(days=days)
        if start > since:
            attempts.append((start, today))
    last_error: BankError | None = None
    for start, end in attempts:
        try:
            return client.transactions(uid, start.isoformat(), end.isoformat() if end else None)
        except BankError as exc:
            if not exc.wrong_period:
                raise
            last_error = exc
    raise BankError("La banque refuse toutes les périodes d'historique demandées (jusqu'à 30 jours). "
                    f"Réessaie plus tard ou reconnecte-la. Réponse : {last_error.detail if last_error else ''}")


def sync_account(con: sqlite3.Connection, client: Client, ba: sqlite3.Row, today: date) -> dict:
    account_id = ba["account_id"]
    if ba["last_sync"]:
        since = date.fromisoformat(ba["last_sync"][:10]) - timedelta(days=7)
    else:
        last = con.execute("SELECT MAX(date) FROM transactions WHERE account_id = ?", (account_id,)).fetchone()[0]
        since = date.fromisoformat(last) - timedelta(days=3) if last else today - timedelta(days=FIRST_SYNC_DAYS)
    # le solde d'abord : même si l'historique pose problème, le patrimoine reste juste
    balance = pick_balance(client.balances(ba["uid"]), today)
    try:
        transactions = fetch_transactions(client, ba["uid"], since, today)
    except BankError:
        if balance:
            store.set_balance(con, account_id, balance[0], balance[1])
            con.commit()
        raise
    rows = [r for r in (to_row(t) for t in transactions) if r]
    rows = drop_overlap(con, account_id, rows)
    if rows:
        stats = store.import_rows(con, account_id, rows, filename=f"Synchronisation {ba['aspsp_name']}",
                                  fmt="Enable Banking", balance_cents=balance[0] if balance else None,
                                  balance_on=balance[1] if balance else None)
    else:
        stats = {"added": 0, "duplicates": 0, "rows": 0}
        if balance:
            store.set_balance(con, account_id, balance[0], balance[1])
    con.execute("UPDATE bank_accounts SET last_sync = ? WHERE uid = ?", (store.now_iso(), ba["uid"]))
    con.commit()
    return {"account_id": account_id, "name": ba["name"], "added": stats["added"],
            "balance": store.euros(balance[0]) if balance else None}


def sync(con: sqlite3.Connection, client: Client, *, link_id: int | None = None, today: date | None = None) -> dict:
    today = today or date.today()
    sql = "SELECT * FROM bank_links WHERE status IN ('actif', 'erreur')"
    links = con.execute(sql + (" AND id = ?" if link_id else ""), (link_id,) if link_id else ()).fetchall()
    done, errors = [], []
    for link in links:
        if link["valid_until"] and link["valid_until"] < now_utc().isoformat():
            con.execute("UPDATE bank_links SET status = 'expire' WHERE id = ?", (link["id"],))
            errors.append({"bank": link["aspsp_name"], "error": "Autorisation expirée : reconnecte la banque."})
            continue
        accounts = con.execute("SELECT b.*, l.aspsp_name FROM bank_accounts b JOIN bank_links l ON l.id = b.link_id "
                               "WHERE b.link_id = ? AND b.account_id IS NOT NULL", (link["id"],)).fetchall()
        try:
            for ba in accounts:
                done.append(sync_account(con, client, ba, today))
            con.execute("UPDATE bank_links SET status = 'actif', last_sync = ?, last_error = NULL WHERE id = ?",
                        (store.now_iso(), link["id"]))
        except BankError as exc:
            con.execute("UPDATE bank_links SET status = 'erreur', last_error = ? WHERE id = ?", (str(exc), link["id"]))
            errors.append({"bank": link["aspsp_name"], "error": str(exc)})
        except Exception as exc:             # réponse inattendue : cette banque passe en erreur, les autres continuent
            con.rollback()
            log.warning("synchronisation %s interrompue : %s", link["aspsp_name"], exc.__class__.__name__)
            message = "Réponse inattendue de la banque : synchronisation interrompue. Réessaie plus tard."
            con.execute("UPDATE bank_links SET status = 'erreur', last_error = ? WHERE id = ?", (message, link["id"]))
            errors.append({"bank": link["aspsp_name"], "error": message})
        con.commit()
    return {"accounts": done, "errors": errors, "added": sum(a["added"] for a in done)}


def due(con: sqlite3.Connection) -> bool:
    """Une synchronisation automatique est-elle due (dernière il y a plus de 6 heures) ?"""
    if not configured(con):
        return False
    limit = (datetime.now() - SYNC_EVERY).isoformat(timespec="seconds")
    return con.execute("SELECT COUNT(*) FROM bank_links WHERE status = 'actif' AND (last_sync IS NULL OR last_sync < ?)",
                       (limit,)).fetchone()[0] > 0


def overview(con: sqlite3.Connection) -> dict:
    links = []
    for link in con.execute("SELECT * FROM bank_links WHERE status != 'en_attente' ORDER BY id"):
        accounts = [dict(r) | {"iban_masked": mask_iban(r["iban"])} for r in con.execute(
            "SELECT b.uid, b.name, b.iban, b.currency, b.kind, b.account_id, b.last_sync, a.name AS account_name "
            "FROM bank_accounts b LEFT JOIN accounts a ON a.id = b.account_id WHERE b.link_id = ? ORDER BY b.name",
            (link["id"],))]
        for a in accounts:
            a.pop("iban", None)
        expired = bool(link["valid_until"]) and link["valid_until"] < now_utc().isoformat()
        links.append({"id": link["id"], "bank": link["aspsp_name"], "country": link["aspsp_country"],
                      "status": "expire" if expired else link["status"], "valid_until": link["valid_until"],
                      "last_sync": link["last_sync"], "last_error": link["last_error"], "accounts": accounts})
    s = store.get_settings(con)
    return {"configured": configured(con), "app_id": s.get("eb_app_id") or "", "redirect_url": redirect_url(con),
            "default_redirect": default_redirect(), "control_panel": CONTROL_PANEL, "privacy_url": PRIVACY_URL,
            "terms_url": TERMS_URL, "links": links, "auto_return": auto_return(redirect_url(con)),
            "last_sync": max((l["last_sync"] for l in links if l["last_sync"]), default=None)}


def adopt_redirect(con: sqlite3.Connection, application: dict) -> str | None:
    """Si l'adresse de retour réglée n'est pas déclarée dans l'application mais qu'une adresse de retour de
    Patrimoine l'est (par exemple la variante https), on la reprend. Renvoie l'adresse reprise."""
    urls = application.get("redirect_urls")
    if not isinstance(urls, list) or not urls or redirect_url(con) in urls:
        return None
    ours = [u for u in urls if isinstance(u, str) and u.split("?")[0].rstrip("/").endswith("/api/banques/retour")]
    if not ours:
        return None
    store.set_settings(con, {"eb_redirect_url": ours[0]})
    return ours[0]


def auto_return(url: str) -> bool:
    """La banque peut-elle renvoyer directement vers Patrimoine ? Sinon (https, autre adresse), l'utilisateur
    colle l'adresse de la page de retour."""
    return url.startswith((f"http://localhost:{config.PORT}/", f"http://127.0.0.1:{config.PORT}/"))


def check_application(application: dict, wanted_redirect: str) -> list[str]:
    """Points à corriger dans le panneau, d'après la description de l'application renvoyée par l'API."""
    warnings = []
    if application.get("active") is False:
        warnings.append("L'application n'est pas encore activée : dans le panneau Enable Banking, ouvre-la et clique "
                        "« Activate by linking accounts », puis relie tes comptes (une fois par banque).")
    urls = application.get("redirect_urls")
    if isinstance(urls, list) and urls and wanted_redirect not in urls:
        warnings.append(f"L'adresse de retour {wanted_redirect} n'est pas déclarée dans l'application (déclarées : "
                        f"{', '.join(map(str, urls))}). Ajoute-la dans le panneau, ou mets ici celle qui y est déclarée.")
    return warnings


def mask_iban(iban: str) -> str:
    iban = (iban or "").replace(" ", "")
    return f"{iban[:4]} •••• {iban[-4:]}" if len(iban) > 8 else iban
