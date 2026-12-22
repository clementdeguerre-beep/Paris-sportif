"""Fausse API Enable Banking PIÉGÉE (locale) : joue un tiers malveillant ou défaillant pour les bancs n° 3.

Aucun service en ligne : un petit serveur HTTP local qui répond comme Enable Banking, mais avec des charges utiles
hostiles. Le mode est lu à chaque requête dans un fichier (OFFENSIF_FAKE_MODE_FILE, sinon le dossier de travail) :
- « xss »      : noms de banques, de comptes, libellés et contreparties contenant du HTML / des sorties d'attribut ;
- « montants » : montants et soldes absurdes (1e400, NaN, Infinity, 17 chiffres) pour tenter de casser la synchro.

Usage : python fake_eb.py <port>
"""
import json
import os
import pathlib
import sys
import tempfile
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

MODE_FILE = pathlib.Path(os.environ.get("OFFENSIF_FAKE_MODE_FILE")
                         or pathlib.Path(tempfile.gettempdir()) / "patrimoine-offensif" / "fake-mode")
REDIRECT = os.environ.get("OFFENSIF_FAKE_REDIRECT", "http://localhost:8542/api/banques/retour")
T = date.today()
d = lambda n: (T - timedelta(days=n)).isoformat()

PAYLOADS = [
    '<i data-pwn="1">balise</i>',
    '"><i data-pwn="2">',
    "'><i data-pwn=\"3\">",
    '</text><g data-pwn="4"></g><text>',
    '<img src=x onerror="window.__pwn=1" data-pwn="5">',
    '<svg data-pwn="6" onload="window.__pwn=1"></svg>',
    '" data-pwn="7" x="',
    "' data-pwn='8' x='",
    '<a href="javascript:window.__pwn=1" data-pwn="9">clic</a>',
    '<style data-pwn="10">body{display:none}</style>',
    '<form data-pwn="11" action="https://piege.example"><button>ok</button></form>',
    '<meta data-pwn="12" http-equiv="refresh" content="0;url=https://piege.example">',
    '<iframe data-pwn="13" src="https://piege.example"></iframe>',
    '&lt;i data-pwn="14"&gt;',
    '<!-- <i data-pwn="15"> -->',
    '${window.__pwn=1}',
]


def mode():
    try:
        return MODE_FILE.read_text().strip()
    except OSError:
        return "xss"


def transactions():
    if mode() == "montants":
        weird = ["1e400", "NaN", "Infinity", "-Infinity", "99999999999999999", "1e15", "0x10", "1_000", "12,5"]
        return [{"entry_reference": f"M{i}", "status": "BOOK", "credit_debit_indicator": "DBIT", "booking_date": d(1),
                 "transaction_amount": {"amount": a, "currency": "EUR"}, "remittance_information": [f"MONTANT PIEGE {a}"]}
                for i, a in enumerate(weird)] + [
                {"entry_reference": "MOK", "status": "BOOK", "credit_debit_indicator": "DBIT", "booking_date": d(2),
                 "transaction_amount": {"amount": "10.00", "currency": "EUR"}, "remittance_information": ["OPERATION NORMALE"]}]
    out = []
    for i, p in enumerate(PAYLOADS):
        out.append({"entry_reference": f"X{i}", "status": "BOOK", "credit_debit_indicator": "DBIT" if i % 2 else "CRDT",
                    "booking_date": d(i % 20 + 1), "transaction_amount": {"amount": f"{10 + i}.50", "currency": "EUR"},
                    "remittance_information": [f"CB {p}"],
                    "creditor": {"name": f"MARCHAND {p}"}, "debtor": {"name": f"EMETTEUR {p}"}})
    return out


def balance():
    return "1e400" if mode() == "montants" else "2145.30"


class H(BaseHTTPRequestHandler):
    def _json(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/application":
            return self._json(200, {"name": "Banque piégée", "environment": "PRODUCTION", "active": True,
                                    "redirect_urls": [REDIRECT]})
        if u.path == "/aspsps":
            return self._json(200, {"aspsps": [{"name": f"Banque {p}", "country": q.get("country", ["FR"])[0],
                                                "psu_types": ["personal"], "maximum_consent_validity": 15552000}
                                               for p in PAYLOADS] + [{"name": "La Banque Postale", "country": "FR",
                                                                      "psu_types": ["personal"]}]})
        parts = u.path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "accounts" and parts[2] == "balances":
            return self._json(200, {"balances": [{"balance_amount": {"amount": balance(), "currency": "EUR"},
                                                  "balance_type": "ITBD"}]})
        if len(parts) == 3 and parts[0] == "accounts" and parts[2] == "transactions":
            return self._json(200, {"transactions": transactions() if parts[1] == "u1" else [], "continuation_key": None})
        return self._json(404, {"message": "inconnu"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/auth":
            return self._json(200, {"url": f"https://banque.invalid/auth?state={body['state']}", "authorization_id": "a1"})
        if self.path == "/sessions":
            return self._json(200, {"session_id": "s-piege", "access": {"valid_until": (T + timedelta(days=180)).isoformat() + "T00:00:00+00:00"},
                                    "accounts": [
                                        {"uid": "u1", "account_id": {"iban": "FR7600000000000000000000001"},
                                         "name": 'COMPTE <i data-pwn="20">piege</i> " data-pwn="21', "currency": "EUR",
                                         "cash_account_type": "CACC"},
                                        {"uid": "u2", "account_id": {"iban": "FR7600000000000000000000002"},
                                         "name": "LIVRET ' data-pwn='22' <svg data-pwn=\"23\">", "currency": "EUR",
                                         "cash_account_type": "SVGS"}]})
        return self._json(404, {"message": "inconnu"})

    def do_DELETE(self):
        return self._json(200, {})

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8598), H).serve_forever()
