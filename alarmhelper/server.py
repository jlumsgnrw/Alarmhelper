"""Webserver, der im laufenden Betrieb auf eine andere Adresse umziehen kann."""
import asyncio
import logging
import socket

from aiohttp import web

log = logging.getLogger("webserver")


class WebServer:
    def __init__(self):
        self.runner = self.site = None
        self.host, self.port = "", 0

    async def start(self, app, host, port):
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await self._listen(host, port)

    async def _listen(self, host, port):
        site = web.TCPSite(self.runner, host, port)
        try:
            await site.start()
        except OSError:
            await site.stop()
            raise
        self.site, self.host, self.port = site, host, port

    def check_free(self, host, port):
        """Probiert den neuen Port aus, bevor etwas gespeichert wird."""
        if port == self.port:
            return
        with socket.socket() as s:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                s.bind((host, port))
            except OSError:
                raise ValueError(f"Port {port} ist belegt oder nicht erlaubt.") from None

    async def move(self, host, port, delay=1.0):
        # Erst die laufende Antwort ausliefern, dann umziehen.
        await asyncio.sleep(delay)
        old = self.host, self.port
        await self.site.stop()
        try:
            await self._listen(host, port)
            log.info("Webserver läuft jetzt auf %s:%s", host, port)
        except OSError as e:
            log.error("%s:%s nicht möglich (%s), bleibe bei %s:%s", host, port, e, *old)
            await self._listen(*old)

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()
