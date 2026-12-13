"""Alternative zu ARI: Anmeldung als SIP-Nebenstelle (UDP, G.711, DTMF nach RFC 4733).

Bewusst klein gehalten und nur für eine Anlage im eigenen Netz gedacht: kein TCP/TLS,
kein SRTP, kein NAT-Traversal. Angenommen werden nur Pakete vom eingestellten Server.
"""
import array
import asyncio
import hashlib
import logging
import random
import re
import socket
import struct
import time
import uuid
import wave

from .audio import ALAW, write_wav
from .telephony import Call, CallFailed, Hangup, Telephony

log = logging.getLogger("sip")

FRAME = 160  # Abtastwerte je RTP-Paket (20 ms bei 8 kHz)
EVENTS = "0123456789*#ABCD"
SILENCE_LEVEL = 500  # mittlerer Pegel, darunter gilt ein Paket als Stille


def _alaw_encode_table():
    """Für jeden 16-Bit-Wert das A-law-Byte mit dem nächstliegenden Wert."""
    values = sorted((ALAW[code], code) for code in range(256))
    table, i = bytearray(65536), 0
    for sample in range(-32768, 32768):
        while i + 1 < len(values) and abs(values[i + 1][0] - sample) <= abs(values[i][0] - sample):
            i += 1
        table[sample & 0xFFFF] = values[i][1]
    return bytes(table)


def _ulaw_sample(u):
    u = ~u & 0xFF
    value = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4)
    return 0x84 - value if u & 0x80 else value - 0x84


ULAW = [_ulaw_sample(i) for i in range(256)]
ENCODE = None


def encode_alaw(pcm: bytes) -> bytes:
    global ENCODE
    if ENCODE is None:
        ENCODE = _alaw_encode_table()
    return bytes(ENCODE[s & 0xFFFF] for s in array.array("h", pcm))


class Message:
    """Eine SIP-Anfrage oder -Antwort."""

    COMPACT = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact", "l": "content-length",
               "c": "content-type"}

    def __init__(self, data: bytes):
        head, _, self.body = data.partition(b"\r\n\r\n")
        lines = head.decode("utf-8", "replace").split("\r\n")
        self.first = lines[0]
        self.headers = []
        for line in lines[1:]:
            if line[:1] in (" ", "\t") and self.headers:
                self.headers[-1] = (self.headers[-1][0], self.headers[-1][1] + " " + line.strip())
                continue
            name, _, value = line.partition(":")
            name = name.strip().lower()
            self.headers.append((self.COMPACT.get(name, name), value.strip()))
        parts = self.first.split(" ", 2)
        if parts[0] == "SIP/2.0":
            self.status, self.method = int(parts[1]), None
        else:
            self.status, self.method, self.uri = None, parts[0], parts[1]

    def all(self, name):
        return [v for k, v in self.headers if k == name]

    def get(self, name, default=""):
        return next((v for k, v in self.headers if k == name), default)

    @property
    def cseq(self):
        number, _, method = self.get("cseq").partition(" ")
        return int(number), method.strip()


def build(first, headers, body=b""):
    lines = [first] + [f"{k}: {v}" for k, v in headers] + [f"Content-Length: {len(body)}"]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def uri_of(value: str) -> str:
    match = re.search(r"<([^>]*)>", value)
    return match[1] if match else value.split(";")[0].strip()


def tag_of(value: str) -> str:
    match = re.search(r";\s*tag=([^;>\s]+)", value.split(">")[-1])
    return match[1] if match else ""


def digest(challenge: str, user: str, password: str, method: str, uri: str) -> str:
    """Antwort auf WWW-/Proxy-Authenticate (MD5, mit oder ohne qop=auth)."""
    params = {k.lower(): v or w for k, v, w in re.findall(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', challenge)}
    md5 = lambda text: hashlib.md5(text.encode()).hexdigest()
    ha1 = md5(f"{user}:{params.get('realm', '')}:{password}")
    ha2 = md5(f"{method}:{uri}")
    nonce = params.get("nonce", "")
    parts = [f'username="{user}"', f'realm="{params.get("realm", "")}"', f'nonce="{nonce}"', f'uri="{uri}"']
    if "auth" in params.get("qop", "").split(","):
        cnonce, nc = uuid.uuid4().hex[:16], "00000001"
        response = md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        parts += ["qop=auth", f'cnonce="{cnonce}"', f"nc={nc}"]
    else:
        response = md5(f"{ha1}:{nonce}:{ha2}")
    parts += [f'response="{response}"', "algorithm=MD5"]
    if "opaque" in params:
        parts.append(f'opaque="{params["opaque"]}"')
    return "Digest " + ", ".join(parts)


def parse_sdp(body: bytes):
    """Liefert (Adresse, Port, Audio-Codec 8 oder 0, DTMF-Nutzlasttyp) der Gegenseite."""
    address, port, formats, dtmf = None, 0, [], 101
    for line in body.decode("utf-8", "replace").splitlines():
        if line.startswith("c=IN IP4 "):
            address = line.split()[-1]
        elif line.startswith("m=audio "):
            fields = line.split()
            port, formats = int(fields[1]), [int(f) for f in fields[3:] if f.isdigit()]
        elif line.startswith("a=rtpmap:") and "telephone-event/8000" in line:
            dtmf = int(line[9:].split()[0])
    codec = next((f for f in formats if f in (8, 0)), None)
    if not address or not port or codec is None:
        raise ValueError("Die Gegenseite bietet kein G.711 an")
    return address, port, codec, dtmf


class Rtp(asyncio.DatagramProtocol):
    """Sprache eines Gesprächs: sendet alle 20 ms, empfängt Ton und DTMF."""

    def __init__(self):
        self.transport = self.remote = self.call = None
        self.codec, self.dtmf = 8, 101
        self.out = b""
        self.done = None
        self.recording = None
        self.voice_frames, self.quiet_frames = 0, 0
        self.last_event = None
        self.sender = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if len(data) < 12 or not self.remote or addr[0] != self.remote[0]:
            return
        first, second = data[0], data[1]
        if first >> 6 != 2:
            return
        offset = 12 + 4 * (first & 0x0F)
        if first & 0x10 and len(data) >= offset + 4:
            offset += 4 + 4 * struct.unpack("!H", data[offset + 2:offset + 4])[0]
        payload, kind = data[offset:], second & 0x7F
        if kind == self.dtmf and len(payload) >= 4:
            stamp = data[4:8]
            # Alle Pakete eines Tastendrucks haben denselben Zeitstempel: nur einmal melden.
            if stamp != self.last_event and payload[0] < len(EVENTS):
                self.last_event = stamp
                self.call.push_digit(EVENTS[payload[0]])
        elif kind in (0, 8) and self.recording is not None:
            table = ALAW if kind == 8 else ULAW
            samples = array.array("h", (table[b] for b in payload))
            self.recording += samples.tobytes()
            level = sum(map(abs, samples)) / max(len(samples), 1)
            if level > SILENCE_LEVEL:
                self.voice_frames, self.quiet_frames = self.voice_frames + 1, 0
            else:
                self.quiet_frames += 1

    def start(self, remote, codec, dtmf):
        self.remote, self.codec, self.dtmf = remote, codec, dtmf
        if not self.sender:
            self.sender = asyncio.create_task(self._send())

    async def _send(self):
        ssrc, sequence, stamp = random.getrandbits(32), random.getrandbits(16), random.getrandbits(32)
        silence = {8: b"\xd5", 0: b"\xff"}
        next_time, marker = time.monotonic(), 0x80
        while True:
            chunk, self.out = self.out[:FRAME], self.out[FRAME:]
            if chunk and not self.out and self.done and not self.done.done():
                self.done.set_result(None)
            chunk = chunk.ljust(FRAME, silence[8])
            if self.codec == 0:
                chunk = bytes(self._to_ulaw(ALAW[b]) for b in chunk)
            header = struct.pack("!BBHII", 0x80, marker | self.codec, sequence & 0xFFFF, stamp & 0xFFFFFFFF, ssrc)
            self.transport.sendto(header + chunk, self.remote)
            marker, sequence, stamp = 0, sequence + 1, stamp + FRAME
            # Am Sollzeitpunkt ausrichten, damit sich Verzögerungen nicht aufsummieren.
            next_time += 0.02
            delay = next_time - time.monotonic()
            if delay < -1:
                next_time = time.monotonic()
            await asyncio.sleep(max(delay, 0))

    @staticmethod
    def _to_ulaw(sample):
        sign = 0x80 if sample < 0 else 0
        magnitude = min(abs(sample), 32635) + 0x84
        exponent = magnitude.bit_length() - 8
        return ~(sign | exponent << 4 | (magnitude >> (exponent + 3)) & 0x0F) & 0xFF

    def close(self):
        if self.sender:
            self.sender.cancel()
        if self.done and not self.done.done():
            self.done.set_result(None)
        if self.transport:
            self.transport.close()


class SipCall(Call):
    def __init__(self, ua, rtp):
        super().__init__()
        self.ua, self.rtp = ua, rtp
        rtp.call = self
        self.call_id = uuid.uuid4().hex
        self.local = self.remote = self.target = ""  # From/To-Kopfzeilen und Ziel-URI
        self.routes = []
        self.cseq = 1
        self.confirmed = False

    def mark_hung(self):
        super().mark_hung()
        self.rtp.close()
        self.ua.calls.pop(self.call_id, None)

    async def _play(self, media):
        kind, _, name = media.partition(":")
        if kind != "file":
            log.error("Diese Aufnahme kann über SIP nicht abgespielt werden: %s", media)
            return
        data = self.ua.encoded.get(name)
        if data is None:
            with wave.open(str(self.ua.media_dir / name), "rb") as w:
                data = encode_alaw(w.readframes(w.getnframes()))
            if len(self.ua.encoded) > 100:
                self.ua.encoded.clear()
            self.ua.encoded[name] = data
        if not data:
            return
        self.rtp.done = asyncio.get_running_loop().create_future()
        self.rtp.out = data
        await self.rtp.done

    async def _stop(self):
        self.rtp.out = b""

    async def record(self, max_seconds):
        self.flush()
        beep = array.array("h", (int(8000 * (1 if (i // 4) % 2 else -1)) for i in range(2400))).tobytes()
        self.rtp.out = encode_alaw(beep)
        await asyncio.sleep(0.35)
        self.rtp.voice_frames, self.rtp.quiet_frames = 0, 0
        self.rtp.recording = bytearray()
        try:
            end = time.monotonic() + max_seconds
            while time.monotonic() < end and self.rtp.quiet_frames < 400:  # 8 s Stille
                if self.hung.is_set():
                    raise Hangup()
                digit = await self.read_digit(0.2)
                if digit == "#":
                    break
            if self.hung.is_set():
                raise Hangup()
            if self.rtp.voice_frames < 10:  # weniger als 0,2 s gesprochen
                return None
            name = f"rec-{uuid.uuid4().hex}.wav"
            write_wav(self.ua.media_dir / name, bytes(self.rtp.recording))
            return "file:" + name
        finally:
            self.rtp.recording = None

    async def hangup(self):
        if not self.hung.is_set() and self.confirmed:
            self.cseq += 1
            try:
                await self.ua.request_in_dialog(self, "BYE", self.cseq)
            except Exception:
                log.warning("Auflegen wurde nicht bestätigt", exc_info=True)
        self.mark_hung()


class SipTelephony(Telephony, asyncio.DatagramProtocol):
    def __init__(self, cfg):
        self.cfg = cfg["sip"]
        self.media_dir = cfg["data_dir"] / "media"
        self.transport = None
        self.server = None  # (IP, Port)
        self.local_ip = "127.0.0.1"
        self.local_port = 0
        self.registered = False
        self.error = ""
        self.calls: dict[str, SipCall] = {}
        self.pending: dict[tuple, asyncio.Queue] = {}  # (Call-ID, CSeq, Methode) -> Antworten
        self.invites: dict[str, bytes] = {}  # eingehend: Call-ID -> unsere 200-Antwort
        self.tasks = set()
        self.next_rtp = 0
        self.encoded: dict[str, bytes] = {}  # Dateiname -> A-law, gemeinsam für alle Gespräche

    def status(self):
        state = f"angemeldet als {self.cfg['user']}" if self.registered else "NICHT angemeldet"
        return "Echtbetrieb (SIP) - " + state

    # --- Verbindung ---
    async def start(self):
        try:
            loop = asyncio.get_running_loop()
            info = await loop.getaddrinfo(self.cfg["server"], self.cfg["port"], family=socket.AF_INET,
                                          type=socket.SOCK_DGRAM)
            self.server = info[0][4][:2]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(self.server)
                self.local_ip = probe.getsockname()[0]
            await loop.create_datagram_endpoint(lambda: self, local_addr=("0.0.0.0", self.cfg["local_port"]))
            self.local_port = self.transport.get_extra_info("sockname")[1]
        except OSError as e:
            self.error = f"SIP kann nicht starten: {e}"
            log.error(self.error)
            return
        self._spawn(self._register_loop())

    def connection_made(self, transport):
        self.transport = transport

    async def close(self):
        for call in list(self.calls.values()):
            await call.hangup()
        if self.registered:
            try:
                await asyncio.wait_for(self._register(0), 3)
            except Exception:
                log.debug("Abmelden ohne Antwort", exc_info=True)
        for task in list(self.tasks):
            task.cancel()
        if self.transport:
            self.transport.close()
        self.registered = False

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def send(self, data, addr=None):
        if self.transport and not self.transport.is_closing():
            self.transport.sendto(data, addr or self.server)

    # --- Anfragen senden ---
    def _via(self, branch=None):
        return f"SIP/2.0/UDP {self.local_ip}:{self.local_port};rport;branch={branch or 'z9hG4bK' + uuid.uuid4().hex}"

    def _aor(self):
        return f"sip:{self.cfg['user']}@{self.cfg['server']}"

    def _contact(self):
        return f"<sip:{self.cfg['user']}@{self.local_ip}:{self.local_port}>"

    async def transaction(self, data, call_id, cseq, method, on_provisional=None, timeout=32):
        """Sendet mit Wiederholungen (UDP) und liefert die endgültige Antwort."""
        key = (call_id, cseq, method)
        queue = self.pending[key] = asyncio.Queue()
        try:
            interval, deadline, provisional = 0.5, time.monotonic() + timeout, False
            self.send(data)
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"Keine Antwort auf {method}")
                try:
                    wait = left if provisional and method == "INVITE" else min(interval, left)
                    response = await asyncio.wait_for(queue.get(), wait)
                except TimeoutError:
                    if not (provisional and method == "INVITE"):
                        self.send(data)
                        interval = min(interval * 2, 4)
                    continue
                if response.status < 200:
                    provisional = True
                    if on_provisional:
                        on_provisional(response)
                    continue
                return response
        finally:
            self.pending.pop(key, None)

    async def _register(self, expires):
        call_id = self.register_id
        uri = f"sip:{self.cfg['server']}"
        auth = []
        for _ in range(3):
            self.register_cseq += 1
            headers = [("Via", self._via()), ("Max-Forwards", 70),
                       ("From", f"<{self._aor()}>;tag={self.register_tag}"), ("To", f"<{self._aor()}>"),
                       ("Call-ID", call_id), ("CSeq", f"{self.register_cseq} REGISTER"),
                       ("Contact", self._contact()), ("Expires", expires), ("User-Agent", "Alarmhelper"), *auth]
            response = await self.transaction(build(f"REGISTER {uri} SIP/2.0", headers), call_id,
                                              self.register_cseq, "REGISTER", timeout=10)
            if response.status in (401, 407) and not auth:
                auth = [self._authorization(response, "REGISTER", uri)]
                continue
            return response
        return response

    def _authorization(self, response, method, uri):
        proxy = response.status == 407
        challenge = response.get("proxy-authenticate" if proxy else "www-authenticate")
        return ("Proxy-Authorization" if proxy else "Authorization",
                digest(challenge, self.cfg["user"], self.cfg["password"], method, uri))

    async def _register_loop(self):
        self.register_id, self.register_tag, self.register_cseq = uuid.uuid4().hex, uuid.uuid4().hex[:8], 0
        while True:
            delay = 30
            try:
                response = await self._register(300)
                self.registered = response.status == 200
                if self.registered:
                    self.error, delay = "", 120
                    log.info("Als Nebenstelle %s angemeldet", self.cfg["user"])
                else:
                    self.error = f"Anmeldung abgelehnt: {response.first}"
                    log.error(self.error)
            except Exception as e:
                self.registered, self.error = False, f"Anmeldung fehlgeschlagen: {e}"
                log.error(self.error)
            await asyncio.sleep(delay)

    async def _rtp(self):
        """Öffnet den nächsten freien geraden UDP-Port."""
        loop = asyncio.get_running_loop()
        for _ in range(600):
            port = self.cfg["rtp_start"] + self.next_rtp % 1200
            port += port % 2
            self.next_rtp += 2
            try:
                _, rtp = await loop.create_datagram_endpoint(Rtp, local_addr=("0.0.0.0", port))
                return rtp, port
            except OSError:
                continue
        raise CallFailed("fehler")

    def _sdp(self, port, codecs=(8, 0), dtmf=101):
        session = int(time.time())
        names = {8: "PCMA/8000", 0: "PCMU/8000"}
        lines = ["v=0", f"o=alarmhelper {session} {session} IN IP4 {self.local_ip}", "s=Alarmhelper",
                 f"c=IN IP4 {self.local_ip}", "t=0 0",
                 f"m=audio {port} RTP/AVP {' '.join(map(str, codecs))} {dtmf}"]
        lines += [f"a=rtpmap:{c} {names[c]}" for c in codecs]
        lines += [f"a=rtpmap:{dtmf} telephone-event/8000", f"a=fmtp:{dtmf} 0-15", "a=ptime:20", "a=sendrecv"]
        return ("\r\n".join(lines) + "\r\n").encode()

    async def originate(self, number, ring_timeout):
        if not self.registered:
            raise CallFailed("fehler")
        rtp, port = await self._rtp()
        call = SipCall(self, rtp)
        uri = f"sip:{number}@{self.cfg['server']}"
        tag = uuid.uuid4().hex[:10]
        call.local = f"<{self._aor()}>;tag={tag}"
        sdp = self._sdp(port)
        auth = []
        try:
            for _ in range(2):
                branch = "z9hG4bK" + uuid.uuid4().hex
                base = [("Via", self._via(branch)), ("Max-Forwards", 70), ("From", call.local),
                        ("Call-ID", call.call_id)]
                headers = base + [("To", f"<{uri}>"), ("CSeq", f"{call.cseq} INVITE"), ("Contact", self._contact()),
                                  ("Content-Type", "application/sdp"), ("User-Agent", "Alarmhelper"), *auth]
                ringing = asyncio.Event()
                invite = asyncio.ensure_future(self.transaction(
                    build(f"INVITE {uri} SIP/2.0", headers, sdp), call.call_id, call.cseq, "INVITE",
                    on_provisional=lambda _: ringing.set(), timeout=ring_timeout + 40))
                cancel = base + [("To", f"<{uri}>"), ("CSeq", f"{call.cseq} CANCEL")]
                try:
                    done, _ = await asyncio.wait({invite}, timeout=ring_timeout)
                    if not done:
                        response = await self._cancel(invite, uri, cancel, call, ringing)
                    else:
                        response = invite.result()
                except asyncio.CancelledError:
                    await self._cancel(invite, uri, cancel, call, ringing)  # Alarm abgebrochen
                    raise
                if response.status >= 300:
                    ack = base + [("To", response.get("to")), ("CSeq", f"{call.cseq} ACK")]
                    self.send(build(f"ACK {uri} SIP/2.0", ack))
                    if response.status in (401, 407) and not auth:
                        auth = [self._authorization(response, "INVITE", uri)]
                        call.cseq += 1
                        continue
                    raise CallFailed("besetzt" if response.status in (486, 600) else
                                     "keine_antwort" if response.status in (408, 480, 487, 603) else "fehler")
                return self._answered(call, response, uri)
            raise CallFailed("fehler")
        except TimeoutError:
            rtp.close()
            raise CallFailed("keine_antwort") from None
        except BaseException:
            if not call.confirmed:
                rtp.close()
            raise

    async def _cancel(self, invite, uri, headers, call, ringing):
        """Bricht das Klingeln ab; nimmt die Gegenseite gleichzeitig ab, wird sofort aufgelegt."""
        if not ringing.is_set():
            try:
                await asyncio.wait_for(ringing.wait(), 2)
            except TimeoutError:
                pass
        if not invite.done():
            self._spawn(self.transaction(build(f"CANCEL {uri} SIP/2.0", headers), call.call_id, call.cseq,
                                         "CANCEL", timeout=5))
        try:
            response = await asyncio.wait_for(invite, 5)
        except TimeoutError:
            raise CallFailed("keine_antwort") from None
        if response.status < 300:
            self._answered(call, response, uri)
            await call.hangup()
            raise CallFailed("keine_antwort")
        return response

    def _answered(self, call, response, uri):
        call.remote = response.get("to")
        call.target = uri_of(response.get("contact")) or uri
        call.routes = [r.strip() for value in response.all("record-route") for r in value.split(",")][::-1]
        call.confirmed = True
        self.calls[call.call_id] = call
        self._ack(call, call.cseq)
        try:
            address, port, codec, dtmf = parse_sdp(response.body)
        except ValueError:
            self._spawn(call.hangup())
            raise CallFailed("fehler") from None
        call.rtp.start((address, port), codec, dtmf)
        return call

    def _dialog_headers(self, call, method, cseq):
        return [("Via", self._via()), ("Max-Forwards", 70), *[("Route", r) for r in call.routes],
                ("From", call.local), ("To", call.remote), ("Call-ID", call.call_id), ("CSeq", f"{cseq} {method}")]

    def _ack(self, call, cseq):
        self.send(build(f"ACK {call.target} SIP/2.0", self._dialog_headers(call, "ACK", cseq)))

    async def request_in_dialog(self, call, method, cseq):
        data = build(f"{method} {call.target} SIP/2.0", self._dialog_headers(call, method, cseq))
        response = await self.transaction(data, call.call_id, cseq, method, timeout=5)
        if response.status in (401, 407):
            headers = self._dialog_headers(call, method, cseq + 1)
            headers.append(self._authorization(response, method, call.target))
            await self.transaction(build(f"{method} {call.target} SIP/2.0", headers), call.call_id, cseq + 1,
                                   method, timeout=5)

    # --- Empfang ---
    def datagram_received(self, data, addr):
        if not self.server or addr[0] != self.server[0] or len(data) < 12:
            return
        try:
            message = Message(data)
            if message.status is not None:
                self._response(message)
            else:
                self._request(message, addr)
        except Exception:
            log.exception("SIP-Nachricht konnte nicht verarbeitet werden")

    def _response(self, message):
        cseq, method = message.cseq
        call_id = message.get("call-id")
        queue = self.pending.get((call_id, cseq, method))
        if queue:
            queue.put_nowait(message)
        elif method == "INVITE" and 200 <= message.status < 300 and call_id in self.calls:
            self._ack(self.calls[call_id], cseq)  # unsere Bestätigung ging verloren

    def _reply(self, request, addr, status, reason, body=b"", to_tag="", extra=()):
        headers = [("Via", v) for v in request.all("via")]
        headers += [("Record-Route", v) for v in request.all("record-route")]
        to = request.get("to")
        if to_tag and not tag_of(to):
            to += f";tag={to_tag}"
        headers += [("From", request.get("from")), ("To", to), ("Call-ID", request.get("call-id")),
                    ("CSeq", request.get("cseq")), ("User-Agent", "Alarmhelper"), *extra]
        if body:
            headers.append(("Content-Type", "application/sdp"))
        data = build(f"SIP/2.0 {status} {reason}", headers, body)
        self.send(data, addr)
        return data

    def _request(self, message, addr):
        method, call_id = message.method, message.get("call-id")
        call = self.calls.get(call_id)
        if method == "OPTIONS":
            self._reply(message, addr, 200, "OK", to_tag="ah")
        elif method == "ACK":
            if call and call_id in self.invites:
                call.confirmed = True
        elif method == "BYE":
            self._reply(message, addr, 200, "OK")
            if call:
                call.mark_hung()
        elif method == "CANCEL":
            self._reply(message, addr, 200, "OK")
        elif method == "INFO":
            self._reply(message, addr, 200, "OK")
            match = re.search(rb"Signal\s*=\s*([0-9*#A-D])", message.body)
            if call and match:
                call.push_digit(match[1].decode())
        elif method == "INVITE":
            if call_id in self.invites:
                if call and message.cseq[0] != call.invite_cseq:  # Umschalten im Gespräch (re-INVITE)
                    self._reinvite(call, message, addr)
                else:
                    self.send(self.invites[call_id], addr)  # Wiederholung
            elif call:
                self._reinvite(call, message, addr)
            else:
                self.invites[call_id] = self._reply(message, addr, 100, "Trying")
                self._spawn(self._incoming(message, addr))
        elif method in ("UPDATE", "NOTIFY", "MESSAGE"):
            self._reply(message, addr, 200, "OK")
        else:
            self._reply(message, addr, 501, "Not Implemented")

    def _reinvite(self, call, message, addr):
        try:
            address, port, codec, dtmf = parse_sdp(message.body)
            call.rtp.start((address, port), codec, dtmf)
        except ValueError:
            pass
        local_port = call.rtp.transport.get_extra_info("sockname")[1]
        self._reply(message, addr, 200, "OK", self._sdp(local_port, (call.rtp.codec,), call.rtp.dtmf),
                    extra=[("Contact", self._contact())])

    async def _incoming(self, message, addr):
        call_id = message.get("call-id")
        try:
            address, port, codec, dtmf = parse_sdp(message.body)
            rtp, local_port = await self._rtp()
        except (ValueError, CallFailed):
            self.invites[call_id] = self._reply(message, addr, 488, "Not Acceptable Here", to_tag=uuid.uuid4().hex[:8])
            return
        call = SipCall(self, rtp)
        call.call_id, call.invite_cseq = call_id, message.cseq[0]
        tag = uuid.uuid4().hex[:10]
        call.local, call.remote = f"{message.get('to')};tag={tag}", message.get("from")
        call.target = uri_of(message.get("contact")) or uri_of(call.remote)
        call.routes = [r.strip() for value in message.all("record-route") for r in value.split(",")]
        self.calls[call_id] = call
        answer = self._reply(message, addr, 200, "OK", self._sdp(local_port, (codec,), dtmf), to_tag=tag,
                             extra=[("Contact", self._contact())])
        self.invites[call_id] = answer
        for delay in (0.5, 1, 2, 4, 4):  # bis die Anlage mit ACK bestätigt
            await asyncio.sleep(delay)
            if call.confirmed or call.hung.is_set():
                break
            self.send(answer, addr)
        if not call.confirmed:
            call.mark_hung()
            return
        rtp.start((address, port), codec, dtmf)
        try:
            await self.on_incoming(call)
        finally:
            await call.hangup()

    async def delete_recording(self, media):
        if media.startswith("file:rec-"):
            (self.media_dir / media[5:]).unlink(missing_ok=True)
