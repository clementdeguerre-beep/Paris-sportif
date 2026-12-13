"""Un seul port pour http et https : le premier octet de chaque connexion décide (protocole donné à uvicorn).

Sans certificat (cas par défaut), rien ne change : la connexion passe directement au protocole HTTP d'uvicorn.
Avec un certificat (cadenas.py), le serveur regarde sans le consommer le premier octet envoyé par le navigateur :
0x16 ouvre une négociation TLS (https), tout le reste est une requête http ordinaire. Ainsi http://localhost:8502
(lanceur, favoris, adresse de retour déclarée chez la banque) et https://localhost:8502 marchent tous les deux.

Le schéma vu par l'application (« http » ou « https ») vient de la connexion elle-même, jamais d'un en-tête : la
biométrie s'en sert pour l'origine attendue (verrou_api.origin).

uvicorn n'a aucun délai pour une connexion neuve qui n'envoie rien, des en-têtes qui arrivent octet par octet ou un
corps de requête qui n'en finit pas (« slowloris ») : quelques centaines de connexions lentes suffisaient à bloquer
l'application et à remplir le disque de messages d'erreur. Chaque connexion est donc surveillée ici : délai pour
chaque étape d'une requête, nombre de connexions borné (la plus ancienne connexion inactive cède sa place), et
message d'asyncio sur les descripteurs épuisés écrit une fois par minute au plus.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import ssl
import time

import h11
from uvicorn.protocols.http.h11_impl import H11Protocol

from patrimoine import cadenas

TLS_RECORD = 0x16              # premier octet d'un « ClientHello » TLS
FIRST_BYTE_TIMEOUT = 60.0      # connexion ouverte d'avance par le navigateur, sans requête : fermée au bout d'une minute
HANDSHAKE_TIMEOUT = 30.0
MAX_CONNECTIONS = 64           # un navigateur en ouvre 6 par adresse : large marge pour plusieurs onglets
WATCH_EVERY = 1.0              # secondes entre deux vérifications d'une connexion
# Durée maximale de chaque étape d'une requête. « busy » (l'application prépare la réponse : synchronisation
# bancaire…) n'a pas de limite ici.
LIMITS = {
    "choice": FIRST_BYTE_TIMEOUT + HANDSHAKE_TIMEOUT,   # premier octet puis négociation TLS (délais propres, plus courts)
    "idle": FIRST_BYTE_TIMEOUT,    # aucune requête en cours (après une réponse, uvicorn ferme déjà au bout de 5 s)
    "head": 20.0,                  # en-têtes commencés : reçus en entier en 20 s au plus
    "body": 120.0,                 # corps de la requête (relevé de 15 Mo au plus, envoyé en local)
    "write": 120.0,                # réponse que le client ne lit pas
}
ACCEPT_FLOOD = "socket.accept() out of system resource"
_open: dict[Aiguillage, None] = {}         # connexions en cours, de la plus ancienne à la plus récente


class _OncePerMinute(logging.Filter):
    """Descripteurs épuisés : asyncio écrit le même message à chaque essai d'acceptation (des centaines de milliers
    de lignes par minute, 350 Mo en 75 s pendant les essais). Un message par minute suffit à le savoir."""

    def __init__(self, every: float = 60.0) -> None:
        super().__init__()
        self.every, self.last, self.dropped = every, -every, 0

    def filter(self, record: logging.LogRecord) -> bool:
        if ACCEPT_FLOOD not in str(record.msg):
            return True
        now = time.monotonic()
        if now - self.last < self.every:
            self.dropped += 1
            return False
        self.last = now
        return True


ACCEPT_FILTER = _OncePerMinute()
logging.getLogger("asyncio").addFilter(ACCEPT_FILTER)


async def _first_byte(transport: asyncio.BaseTransport) -> int | None:
    """Premier octet en attente sur la connexion, laissé dans le tampon du système (MSG_PEEK) ; None si fermée."""
    loop = asyncio.get_running_loop()
    sock = transport.get_extra_info("socket")
    if sock is None:
        return None
    peek = sock.dup()                 # même connexion, autre descripteur : la lecture du transport reste en pause
    try:
        peek.setblocking(False)
        ready = loop.create_future()
        loop.add_reader(peek.fileno(), lambda: ready.done() or ready.set_result(None))
        try:
            await asyncio.wait_for(ready, FIRST_BYTE_TIMEOUT)
        finally:
            loop.remove_reader(peek.fileno())
        data = peek.recv(1, socket.MSG_PEEK)
        return data[0] if data else None
    finally:
        peek.close()


class Aiguillage(asyncio.Protocol):
    """Protocole donné à uvicorn (paramètre « http ») : envoie chaque connexion, en clair ou chiffrée, au protocole
    HTTP/1.1 d'uvicorn. Les événements arrivés avant le branchement (pendant la négociation TLS) sont rejoués dans
    l'ordre."""

    def __init__(self, config, server_state, app_state, _loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = _loop or asyncio.get_running_loop()
        self._http = H11Protocol(config=config, server_state=server_state, app_state=app_state, _loop=self._loop)
        self._attached = False
        self._pending: list[tuple[str, object]] = []
        self._task: asyncio.Task | None = None
        self._transport: asyncio.BaseTransport | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._phase, self._since = "choice", self._loop.time()

    # ------------------------------------------------------------------ surveillance (slowloris)
    def phase(self) -> str:
        """Étape de la connexion : choice (premier octet, TLS), idle, head, body, write ou busy."""
        if not self._attached:
            return "choice"
        conn = self._http.conn
        state = conn.their_state
        if state is h11.IDLE:
            return "head" if conn.trailing_data[0] else "idle"
        if state is h11.SEND_BODY:
            return "body"
        transport = self._http.transport
        if transport is not None and transport.get_write_buffer_size():
            return "write"
        return "busy"

    def _note(self) -> str:
        phase = self.phase()
        if phase != self._phase:
            self._phase, self._since = phase, self._loop.time()
        return phase

    def _watch(self) -> None:
        self._timer = None
        if self not in _open:
            return
        phase = self._note()
        limit = LIMITS.get(phase)
        if limit is not None and self._loop.time() - self._since > limit:
            self._close()
            return
        self._timer = self._loop.call_later(WATCH_EVERY, self._watch)

    def _close(self) -> None:
        """Ferme tout de suite, sans attendre que le client lise ce qui reste à envoyer."""
        _open.pop(self, None)
        transport = self._http.transport if self._attached else self._transport
        if transport is not None:
            transport.abort()
        if self._transport is not None and self._transport is not transport:
            self._transport.abort()

    @staticmethod
    def _make_room() -> bool:
        """Plafond atteint : la connexion la plus anciennement inactive (ou lente) cède sa place, jamais une
        requête que l'application est en train de traiter."""
        waiting = [c for c in _open if c._note() != "busy"]
        if not waiting:
            return False
        min(waiting, key=lambda c: c._since)._close()
        return True

    # ------------------------------------------------------------------ choix du protocole
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport
        if len(_open) >= MAX_CONNECTIONS and not self._make_room():
            transport.abort()                     # tout est occupé par des requêtes en cours
            return
        _open[self] = None
        self._timer = self._loop.call_later(WATCH_EVERY, self._watch)
        context = cadenas.context()
        if context is None:                       # pas de certificat : http seulement, comme avant
            self._attach(transport)
            return
        transport.pause_reading()                 # rien n'est lu tant que le choix n'est pas fait
        self._task = self._loop.create_task(self._choose(transport, context))

    async def _choose(self, transport: asyncio.BaseTransport, context: ssl.SSLContext) -> None:
        try:
            first = await _first_byte(transport)
        except (OSError, asyncio.TimeoutError):
            first = None
        except asyncio.CancelledError:
            transport.close()
            raise
        if first is None:                          # fermée, ou rien reçu à temps
            transport.close()
            return
        if first != TLS_RECORD:
            self._attach(transport)
            transport.resume_reading()
            return
        try:
            secure = await self._loop.start_tls(transport, self, context, server_side=True,
                                                ssl_handshake_timeout=HANDSHAKE_TIMEOUT)
        except (OSError, ssl.SSLError, asyncio.TimeoutError, ConnectionError):
            return                                 # négociation ratée (certificat refusé…) : start_tls a fermé
        if secure is not None:
            self._attach(secure)

    def _attach(self, transport: asyncio.BaseTransport) -> None:
        self._attached = True
        self._http.connection_made(transport)
        self._note()
        pending, self._pending = self._pending, []
        for event, arg in pending:
            if event == "data":
                self._http.data_received(arg)
            elif event == "eof":
                if not self._http.eof_received():
                    transport.close()
            elif event == "lost":
                self._http.connection_lost(arg)

    # ------------------------------------------------------------------ événements, transmis au protocole HTTP
    def data_received(self, data: bytes) -> None:
        if self._attached:
            self._http.data_received(data)
            self._note()
        else:
            self._pending.append(("data", data))

    def eof_received(self) -> bool | None:
        if self._attached:
            return self._http.eof_received()
        self._pending.append(("eof", None))
        return True                                # la fermeture se décide au branchement

    def connection_lost(self, exc: Exception | None) -> None:
        _open.pop(self, None)
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._attached:
            self._http.connection_lost(exc)
        elif self._task is not None and not self._task.done() and not self._pending:
            self._task.cancel()                     # coupée pendant l'attente du premier octet
        else:
            self._pending.append(("lost", exc))

    def pause_writing(self) -> None:
        if self._attached:
            self._http.pause_writing()

    def resume_writing(self) -> None:
        if self._attached:
            self._http.resume_writing()
