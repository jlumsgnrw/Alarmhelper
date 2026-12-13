"""Audio: alles, was abgespielt wird, liegt als 8 kHz / 16 Bit / Mono WAV im Medienordner.

Ein "Medium" ist eine Zeichenkette: "file:<name>.wav" (auf diesem PC) oder
"rec:<name>" (Aufnahme auf dem Asterisk-Server).
"""
import array
import asyncio
import hashlib
import logging
import os
import time
import uuid
import wave
from pathlib import Path

log = logging.getLogger("audio")
RATE = 8000


def _alaw_sample(a):
    a ^= 0x55
    value, segment = (a & 15) << 4, (a & 0x70) >> 4
    value = value + 8 if segment == 0 else (value + 0x108) << (segment - 1)
    return value if a & 0x80 else -value


ALAW = [_alaw_sample(i) for i in range(256)]


def write_wav(path: Path, pcm: bytes):
    tmp = path.with_name(f"{path.stem}.{uuid.uuid4().hex}.tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    os.replace(tmp, path)


class Audio:
    def __init__(self, cfg):
        self.dir: Path = cfg["data_dir"] / "media"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.voice = cfg["tts"]["voice"]
        self.timeout = cfg["tts"]["timeout"]
        self.prompts = cfg["prompts"]
        self.pending: dict[str, asyncio.Task] = {}  # je Text höchstens eine Erzeugung gleichzeitig
        self.failed: dict[str, float] = {}  # wann Edge für einen Text zuletzt versagt hat

    async def prompt(self, key: str) -> str:
        return await self.speak(self.prompts[key])

    async def prepare(self):
        """Alle festen Ansagen vorab erzeugen, damit im Alarmfall nichts wartet."""
        for key in self.prompts:
            try:
                await self.prompt(key)
            except Exception:
                log.exception("Ansage %s konnte nicht erzeugt werden", key)

    def tone(self) -> str:
        """Signalton als Notlösung, falls gar keine Sprachausgabe funktioniert."""
        path = self.dir / "ton-0.wav"
        if not path.exists():
            samples = array.array("h", (6000 if (i // 4) % 2 else -6000 for i in range(RATE * 2)))
            write_wav(path, samples.tobytes())
        return "file:" + path.name

    async def speak(self, text: str) -> str:
        digest = hashlib.sha256(f"{self.voice}\n{text}".encode()).hexdigest()[:24]
        target = self.dir / f"tts-{digest}.wav"
        if target.exists():
            os.utime(target)
            return "file:" + target.name
        fallback = self.dir / f"sapi-{digest}.wav"
        if fallback.exists():
            # Niemanden warten lassen: Ersatz sofort abspielen, Edge im Hintergrund erneut versuchen.
            os.utime(fallback)
            if time.monotonic() - self.failed.get(digest, -60) >= 60:
                self._generation(digest, text)
            return "file:" + fallback.name
        return await asyncio.shield(self._generation(digest, text))

    def _generation(self, digest: str, text: str) -> asyncio.Task:
        task = self.pending.get(digest)
        if not task:
            task = self.pending[digest] = asyncio.create_task(self._generate(digest, text))
            task.add_done_callback(lambda t: self._finished(digest, t))
        return task

    def _finished(self, digest, task):
        self.pending.pop(digest, None)
        if not task.cancelled() and task.exception():
            log.error("Ansage konnte nicht erzeugt werden: %r", task.exception())

    async def _generate(self, digest: str, text: str) -> str:
        target = self.dir / f"tts-{digest}.wav"
        try:
            pcm = await asyncio.wait_for(self._edge(text), self.timeout)
        except Exception as e:
            log.warning("Edge-Stimme nicht verfügbar (%r), nutze Windows-Stimme", e)
            self.failed[digest] = time.monotonic()
            # Anderer Dateiname, damit später wieder Edge versucht wird.
            fallback = self.dir / f"sapi-{digest}.wav"
            if not fallback.exists():
                await self._sapi(text, fallback)
            return "file:" + fallback.name
        write_wav(target, pcm)
        return "file:" + target.name

    async def _edge(self, text: str) -> bytes:
        import edge_tts
        import miniaudio
        mp3 = bytearray()
        async for chunk in edge_tts.Communicate(text, self.voice).stream():
            if chunk["type"] == "audio":
                mp3 += chunk["data"]
        decoded = miniaudio.decode(bytes(mp3), output_format=miniaudio.SampleFormat.SIGNED16,
                                   nchannels=1, sample_rate=RATE)
        return decoded.samples.tobytes()

    async def _sapi(self, text: str, target: Path):
        # Text und Zielpfad gehen über Umgebungsvariablen, nie in den Skripttext.
        script = (
            "Add-Type -AssemblyName System.Speech;"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            "try { $s.SelectVoiceByHints('NotSet','NotSet',0,[Globalization.CultureInfo]'de-DE') } catch {};"
            "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(8000,"
            "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,"
            "[System.Speech.AudioFormat.AudioChannel]::Mono);"
            "$s.SetOutputToWaveFile($env:AH_OUT, $f);"
            "$s.Speak($env:AH_TEXT); $s.Dispose()"
        )
        tmp = target.with_name(f"{target.stem}.{uuid.uuid4().hex}.part")
        proc = await asyncio.create_subprocess_exec(
            "powershell", "-NoProfile", "-NonInteractive", "-Command", script,
            env={**os.environ, "AH_TEXT": text, "AH_OUT": str(tmp)})
        if await asyncio.wait_for(proc.wait(), 30) != 0 or not tmp.exists():
            raise RuntimeError("Windows-Sprachausgabe fehlgeschlagen")
        os.replace(tmp, target)
