"""Schnittstelle zur Telefonie und die Simulation."""
import asyncio
import logging
import random
import uuid

log = logging.getLogger("telefonie")


class Hangup(Exception):
    """Die Gegenseite hat aufgelegt."""


class CallFailed(Exception):
    """Anruf kam nicht zustande: 'besetzt', 'keine_antwort' oder 'fehler'."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Call:
    """Ein angenommenes Gespräch. Unterklassen liefern _play, _stop, record und hangup."""

    def __init__(self):
        self.digits = asyncio.Queue()
        self.hung = asyncio.Event()
        self._key = asyncio.Event()

    def push_digit(self, digit):
        self.digits.put_nowait(digit)
        self._key.set()

    def mark_hung(self):
        self.hung.set()

    def flush(self):
        while not self.digits.empty():
            self.digits.get_nowait()
        self._key.clear()

    async def _first(self, *awaitables, timeout=None):
        """Wartet, bis eines fertig ist; bricht den Rest ab."""
        tasks = [asyncio.ensure_future(a) for a in awaitables]
        try:
            done, _ = await asyncio.wait(tasks, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            return done
        finally:
            for task in tasks:
                task.cancel()

    async def play(self, *media):
        """Spielt nacheinander ab; ein Tastendruck bricht die Ansage ab."""
        for item in media:
            if self.hung.is_set():
                raise Hangup()
            if not self.digits.empty():
                return
            self._key.clear()
            await self._first(self._play(item), self._key.wait(), self.hung.wait())
            if self.hung.is_set():
                raise Hangup()
            if not self.digits.empty():
                await self._stop()
                return

    async def read_digit(self, timeout):
        """Nächste Taste oder None bei Zeitablauf."""
        if self.digits.empty():
            if self.hung.is_set():
                raise Hangup()
            self._key.clear()
            await self._first(self._key.wait(), self.hung.wait(), timeout=timeout)
        if not self.digits.empty():
            return self.digits.get_nowait()
        if self.hung.is_set():
            raise Hangup()
        return None

    async def _play(self, media):
        raise NotImplementedError

    async def _stop(self):
        pass

    async def record(self, max_seconds):
        """Nimmt bis '#' auf; liefert ein Medium oder None."""
        raise NotImplementedError

    async def hangup(self):
        raise NotImplementedError


class Telephony:
    on_incoming = None  # async def handler(call)

    async def start(self):
        pass

    async def close(self):
        pass

    def status(self) -> str:
        raise NotImplementedError

    async def originate(self, number: str, ring_timeout: int) -> Call:
        raise NotImplementedError

    async def delete_recording(self, media: str):
        pass


def create(cfg) -> Telephony:
    mode = cfg["telephony"]["mode"]
    if mode == "sim":
        return SimTelephony()
    if mode == "ari":
        from .ari import AriTelephony
        return AriTelephony(cfg)
    if mode == "sip":
        from .sip import SipTelephony
        return SipTelephony(cfg)
    raise SystemExit('config.toml: telephony.mode muss "sim", "ari" oder "sip" sein.')


class SimCall(Call):
    def __init__(self, speed, script=()):
        super().__init__()
        self.speed = speed
        self.script = list(script)  # Tasten, die der "Angerufene" drückt
        self.played = []

    async def _play(self, media):
        self.played.append(media)
        await asyncio.sleep(2 * self.speed)
        if self.script:
            digit = self.script.pop(0)
            if digit == "hangup":
                self.mark_hung()
            elif digit is not None:
                self.push_digit(digit)

    async def record(self, max_seconds):
        await asyncio.sleep(2 * self.speed)
        return "rec:sim-" + uuid.uuid4().hex

    async def hangup(self):
        self.mark_hung()


class SimTelephony(Telephony):
    """Erfundene Reaktionen, damit alles ohne Telefonanlage ausprobiert werden kann."""

    def __init__(self, speed=1.0, outcome=None):
        self.speed = speed
        self.outcome = outcome  # Funktion(number) -> (Ergebnis, Tasten) für Tests

    def status(self):
        return "Simulation - es wird niemand angerufen"

    def _random(self, number):
        return random.choices(
            [("ok", [None, "1"]), ("ok", [None, "2"]), ("ok", [None, None, "hangup"]),
             ("besetzt", []), ("keine_antwort", [])],
            weights=[50, 20, 10, 10, 10])[0]

    async def originate(self, number, ring_timeout):
        result, script = (self.outcome or self._random)(number)
        await asyncio.sleep(random.uniform(1, 4) * self.speed)
        if result != "ok":
            raise CallFailed(result)
        return SimCall(self.speed, script)
