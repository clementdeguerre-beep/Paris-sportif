"""Un seul port pour http et https : le premier octet de chaque connexion décide (protocole donné à uvicorn).

Sans certificat (cas par défaut), rien ne change : la connexion passe directement au protocole HTTP d'uvicorn.
Avec un certificat (cadenas.py), le serveur regarde sans le consommer le premier octet envoyé par le navigateur :
0x16 ouvre une négociation TLS (https), tout le reste est une requête http ordinaire. Ainsi http://localhost:8502
(lanceur, favoris, adresse de retour déclarée chez la banque) et https://localhost:8502 marchent tous les deux.

Le schéma vu par l'application (« http » ou « https ») vient de la connexion elle-même, jamais d'un en-tête : la
biométrie s'en sert pour l'origine attendue (verrou_api.origin).
"""
from __future__ import annotations

import asyncio
import socket
import ssl

from uvicorn.protocols.http.h11_impl import H11Protocol

from patrimoine import cadenas

TLS_RECORD = 0x16              # premier octet d'un « ClientHello » TLS
FIRST_BYTE_TIMEOUT = 60.0      # connexion ouverte d'avance par le navigateur, sans requête : fermée au bout d'une minute
HANDSHAKE_TIMEOUT = 30.0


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

    # ------------------------------------------------------------------ choix du protocole
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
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
        else:
            self._pending.append(("data", data))

    def eof_received(self) -> bool | None:
        if self._attached:
            return self._http.eof_received()
        self._pending.append(("eof", None))
        return True                                # la fermeture se décide au branchement

    def connection_lost(self, exc: Exception | None) -> None:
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
