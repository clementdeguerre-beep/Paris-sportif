"""Garde du serveur local, devant toutes les routes.

1. Requêtes de modification acceptées seulement depuis l'application elle-même (anti-CSRF) : un site
   malveillant ouvert dans le même navigateur ne peut rien changer. Depuis un autre site, seule l'ouverture
   d'une page entière passe (lien, retour de la banque) : pas de sonde ni de chargement de morceaux.
2. Verrou : toute route /api exige un jeton de session (en-tête Authorization), sauf la petite liste
   PUBLIC (écran de verrouillage, santé du serveur, retour de la banque protégé par son « state »).
3. Taille des requêtes bornée avant lecture : pas de saturation de la mémoire par un envoi énorme.
4. En-têtes de sécurité sur toutes les réponses.
"""
from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from patrimoine import verrou

# styles : feuille de l'application seulement ; les attributs style="…" (positions des graphiques) restent permis,
# mais aucune balise <style> injectée ne serait appliquée
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; style-src-elem 'self'; style-src-attr 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'; frame-src 'none'; worker-src 'none'; manifest-src 'self'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Origin-Agent-Cluster": "?1",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Permissions-Policy": ("camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
                           "publickey-credentials-get=(self), publickey-credentials-create=(self)"),
}
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
# routes ouvertes sans déverrouillage (méthode, chemin) : rien n'y donne accès aux données
PUBLIC = {
    ("GET", "/api/health"),
    ("GET", "/api/verrou"),
    ("POST", "/api/verrou/creer"),                    # refusé dès qu'un code PIN existe
    ("POST", "/api/verrou/pin"),
    ("POST", "/api/verrou/secours"),
    ("POST", "/api/verrou/biometrie/options"),
    ("POST", "/api/verrou/biometrie/verifier"),
    ("POST", "/api/verrou/verrouiller"),              # ferme la session du jeton présenté
    ("GET", "/api/banques/retour"),                   # retour de la banque : jeton « state » à usage unique
    ("GET", "/api/https/sonde"),                      # cadenas : réponse vide, voir https_probe()
}
# après le code de secours, la session sert seulement à choisir le nouveau PIN
MUST_CHANGE_ALLOWED = {"/api/verrou", "/api/verrou/changer", "/api/verrou/actif", "/api/verrou/session",
                       "/api/verrou/verrouiller"}
NO_TOUCH = {"/api/verrou/session"}       # vérification périodique : ne prolonge pas la session
PUBLIC_BODY = 64 * 1024
BODY_LIMITS = {"/api/import/preview": 25 * 1024 * 1024, "/api/import/commit": 25 * 1024 * 1024,
               "/api/restore": 64 * 1024 * 1024}
DEFAULT_BODY = 1024 * 1024


def bearer(headers: Headers) -> str | None:
    value = headers.get("authorization", "")
    return value[7:].strip() if value[:7].lower() == "bearer " else None


def foreign_subrequest(headers: Headers) -> bool:
    """Requête lancée par une page d'un autre site (en-têtes Fetch Metadata du navigateur) autre qu'une ouverture
    de page entière : image, script, fetch, iframe… Un site tiers ne peut ni sonder l'application ni en charger des
    morceaux. Restent permis : un lien ou un favori vers l'application, et le retour de la banque."""
    if headers.get("sec-fetch-site") not in ("cross-site", "same-site"):
        return False
    return not (headers.get("sec-fetch-mode") == "navigate" and headers.get("sec-fetch-dest") == "document")


def cross_site(headers: Headers) -> bool:
    host = headers.get("host", "")
    origin = headers.get("origin")
    # l'application n'envoie que des requêtes « same-origin » : un autre site, ou un autre port de localhost
    # (« same-site »), est refusé même sans en-tête Origin
    return (headers.get("sec-fetch-site") in ("cross-site", "same-site")
            or bool(origin and origin not in (f"http://{host}", f"https://{host}")))


def https_probe(scope, headers: Headers) -> bool:
    """Sonde du cadenas (cadenas.py) : la page http://localhost:8502 vérifie que le navigateur reconnaît le certificat
    en appelant https://localhost:8502/api/https/sonde. Pour le navigateur, http et https sont deux « sites »
    différents : c'est la seule requête d'un autre site acceptée, seulement en https, seulement depuis la même adresse
    en http (l'en-tête Origin est posé par le navigateur, une page ne peut pas le choisir)."""
    return (scope["method"] == "GET" and scope["path"] == "/api/https/sonde" and scope.get("scheme") == "https"
            and headers.get("origin") == f"http://{headers.get('host', '')}")


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]
        headers = Headers(scope=scope)
        is_api = path.startswith("/api/")

        async def send_secure(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    out[name] = value
                if is_api:
                    out["Cache-Control"] = "no-store"
            await send(message)

        async def refuse(status: int, detail: str, **extra):
            await JSONResponse({"detail": detail, **extra}, status_code=status)(scope, receive, send_secure)

        if not path.startswith("/"):        # « GET http://autre-site/api/… » : forme d'adresse jamais envoyée ici
            return await refuse(400, "Requête refusée : adresse invalide.")
        if method not in SAFE_METHODS and cross_site(headers):
            return await refuse(403, "Requête refusée : elle ne vient pas de l'application Patrimoine.")
        if foreign_subrequest(headers) and not https_probe(scope, headers):
            return await refuse(403, "Requête refusée : elle vient d'un autre site.")

        public = (method, path) in PUBLIC
        if is_api and not public:
            token = bearer(headers)
            session = verrou.session_for(token, touch=path not in NO_TOUCH)
            if session is None:
                return await refuse(401, "Patrimoine est verrouillé : déverrouille-le pour continuer.", locked=True)
            if session.must_change and path not in MUST_CHANGE_ALLOWED:
                return await refuse(403, "Choisis d'abord un nouveau code PIN.", locked="changer")
            scope.setdefault("state", {})
            scope["state"]["session"] = session
            scope["state"]["token"] = token

        limit = PUBLIC_BODY if public else BODY_LIMITS.get(path, DEFAULT_BODY)
        length = headers.get("content-length")
        if length and (not length.isdigit() or int(length) > limit):
            return await refuse(413, f"Requête trop volumineuse ({limit // 1024} Ko au plus ici).")
        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:          # envoi « par morceaux » sans longueur annoncée
                    raise HTTPException(413, f"Requête trop volumineuse ({limit // 1024} Ko au plus ici).")
            return message

        await self.app(scope, limited_receive, send_secure)
