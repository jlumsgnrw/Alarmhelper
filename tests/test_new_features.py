"""Gruppenzuordnung, Löschen, öffentliche Anzeige, Einstellungen, Datenbank-Umstellung und SIP."""
import array
import asyncio
import re
import sqlite3
import struct
import unittest

from aiohttp.test_utils import TestClient, TestServer

from alarmhelper import config, settings
from alarmhelper.audio import write_wav
from alarmhelper.db import Database
from alarmhelper.divera import Divera
from alarmhelper.sip import Message, SipTelephony, build, digest, encode_alaw, tag_of, uri_of
from alarmhelper.telephony import CallFailed
from alarmhelper.web import Web
from test_alarmhelper import Base


class WebFeatureTest(Base):
    async def login(self, client):
        self.db.set_password("geheim-123")
        response = await client.post("/login", data={"password": "geheim-123"}, allow_redirects=False)
        client.session.cookie_jar.clear()
        headers = {"Cookie": f"session={response.cookies['session'].value}"}
        page = await (await client.get("/settings", headers=headers)).text()
        return headers, re.search(r"name=csrf value='([^']+)'", page)[1]

    async def test_public_status_without_numbers(self):
        self.person("Anna Beispiel", "01701234567")
        self.script = {"01701234567": [("ok", ["1"])]}
        await self.run_alarm()
        async with TestClient(TestServer(Web(self.engine).app())) as client:
            page = await client.get("/status")
            self.assertEqual(page.status, 200)
            data = await (await client.get("/status/data")).json()
            self.assertEqual(data["recipients"][0]["name"], "Anna Beispiel")
            self.assertNotIn("01701234567", str(data))
            for path in ("/", "/people", "/settings", "/alarm/1", "/alarm/1/data", "/groups/1"):
                response = await client.get(path, allow_redirects=False)
                self.assertEqual(response.headers.get("Location"), "/login", path)
            self.cfg["web"]["public_status"] = False
            response = await client.get("/status/data", allow_redirects=False)
            self.assertEqual(response.headers.get("Location"), "/login")

    async def test_group_members_and_delete_alarms_and_popup(self):
        self.person("A", "0170111")
        other = self.db.save_person("B", "0170222", [])
        self.script = {"0170111": [("ok", ["1"])]}
        await self.run_alarm()
        self.db.run("INSERT INTO divera_seen VALUES('id:1', 0)")
        async with TestClient(TestServer(Web(self.engine).app())) as client:
            headers, csrf = await self.login(client)
            base = f"/groups/{self.group}"
            await client.post(base + "/add", data={"csrf": csrf, "person": str(other)}, headers=headers,
                              allow_redirects=False)
            self.assertEqual(len(self.db.members([self.group])), 2)
            await client.post(base + "/remove", data={"csrf": csrf, "person": str(other)}, headers=headers,
                              allow_redirects=False)
            self.assertEqual(len(self.db.members([self.group])), 1)
            referer = {**headers, "Referer": f"http://{client.host}:{client.port}/people"}
            response = await client.post("/groups", data={"csrf": csrf, "number": "x", "name": ""},
                                         headers=referer, allow_redirects=False)
            self.assertEqual(response.headers["Location"], "/people")  # zurück, Meldung als Pop-up
            page = await (await client.get("/people", headers=headers)).text()
            self.assertIn("alert(", page)
            self.assertNotIn("alert(", await (await client.get("/people", headers=headers)).text())
            await client.post("/alarms/delete", data={"csrf": csrf}, headers=headers, allow_redirects=False)
        self.assertEqual(self.db.rows("SELECT * FROM alarm"), [])
        self.assertEqual(self.db.rows("SELECT * FROM recipient"), [])
        self.assertEqual(len(self.db.rows("SELECT * FROM divera_seen")), 1)

    async def test_running_alarm_is_not_deleted(self):
        self.person("A", "0170111")
        alarm_id = self.engine.trigger(["1"], "Test", text="x", delay=30)
        self.assertEqual(await self.engine.delete_finished(), 0)
        task = self.engine.tasks[alarm_id]
        await asyncio.sleep(0.1)
        self.engine.cancel(alarm_id)
        await asyncio.wait_for(task, 5)
        self.assertEqual(await self.engine.delete_finished(), 1)

    async def test_every_config_value_is_editable(self):
        covered = {(section, key) for _, section, fields in settings.SECTIONS.values() for key, *_ in fields}
        covered |= {("web", k) for k in ("host", "port", "public_url", "public_status")}
        covered |= {("ari", k) for k in ("url", "user", "password", "endpoint", "caller_id")}
        covered |= {("sip", k) for k in ("server", "port", "user", "password", "local_port", "rtp_start")}
        covered |= {("telephony", "mode"), ("telephony", "test_only")}
        defaults = config.tomllib.loads(config.DEFAULT_TOML)
        self.assertEqual({(s, k) for s, values in defaults.items() for k in values} - covered, set())

    async def test_settings_are_saved_and_secrets_stay_hidden(self):
        path = self.tmp / "config.toml"
        path.write_text(path.read_text(encoding="utf-8").replace(
            "recipients = []", 'recipients = [\n  "alt@example.org",\n  "zwei@example.org",\n]'), encoding="utf-8")
        async with TestClient(TestServer(Web(self.engine, Divera(self.engine)).app())) as client:
            headers, csrf = await self.login(client)
            form = {"csrf": csrf, "host": "smtp.example.org", "port": "587", "starttls": "on", "user": "u",
                    "password": "streng-geheim", "sender": "", "recipients": "a@example.org, b@example.org"}
            await client.post("/settings/email", data=form, headers=headers, allow_redirects=False)
            page = await (await client.get("/settings", headers=headers)).text()
            self.assertNotIn("streng-geheim", page)
            await client.post("/settings/email", data={**form, "password": ""}, headers=headers,
                              allow_redirects=False)
            await client.post("/settings/alarmierung", headers=headers, allow_redirects=False,
                              data={"csrf": csrf, "attempts": "5", "max_outbound": "7"})
            await client.post("/settings/ansagen", headers=headers, allow_redirects=False,
                              data={"csrf": csrf, "intro": ""})
        saved = config.load(self.tmp)
        self.assertEqual(saved["mail"]["password"], "streng-geheim")
        self.assertEqual(saved["mail"]["recipients"], ["a@example.org", "b@example.org"])
        self.assertEqual((saved["telephony"]["attempts"], self.engine.slots._value), (5, 7))
        self.assertEqual(saved["prompts"]["intro"], "Achtung, Alarmierung.")

    async def test_old_database_is_upgraded(self):
        path = self.tmp / "old.db"
        con = sqlite3.connect(path)
        con.executescript(
            "CREATE TABLE grp(id INTEGER PRIMARY KEY, number TEXT, name TEXT);"
            "CREATE TABLE recipient(id INTEGER PRIMARY KEY, alarm_id INTEGER, name TEXT, number TEXT, "
            "status TEXT, attempts INTEGER DEFAULT 0, updated REAL);"
            "INSERT INTO recipient(alarm_id,name,number,status,updated) VALUES(1,'A','1','zugesagt',0);")
        con.close()
        db = Database(path)
        db.set_recipient(1, "divera_antwort", note="Komme")
        self.assertEqual(db.row("SELECT note FROM recipient")["note"], "Komme")
        db.con.close()

    async def test_divera_status_name_is_stored(self):
        self.cfg["divera"].update(accesskey="k", default_groups=["1"], wait_minutes=0)
        self.person("Eva Stumm", "0170111")
        divera = Divera(self.engine)

        async def fetch(path):
            if path == "alarms":
                answered = {"5": {"11": {"ts": 1}}, "6": {"11": {"ts": 2}}}
                return {"data": {"items": [{"id": 7, "ucr_answered": answered}]}}
            return {"data": {"cluster": {"consumer": {"11": {"firstname": "Eva", "lastname": "Stumm"}},
                                         "status": {"5": {"name": "Komme"}, "6": {"name": "Komme nicht"}}}}}

        divera.fetch = fetch
        alarm_id = divera.handle({"id": 7, "title": "T"})
        await asyncio.wait_for(self.engine.tasks[alarm_id], 10)
        person = self.db.alarm_view(alarm_id)["recipients"][0]
        self.assertEqual((person["status"], person["note"]), ("divera_antwort", "Komme nicht"))


class FakePbx(asyncio.DatagramProtocol):
    """Gerade so viel Anlage, wie der SIP-Teil braucht. Prüft auch die Anmeldedaten."""

    def __init__(self):
        self.requests, self.responses, self.client = [], asyncio.Queue(), None
        self.audio = bytearray()
        self.rtp = None
        self.client_rtp = None
        self.password = "secret"
        self.sequence = 0

    def connection_made(self, transport):
        self.transport = transport

    async def start(self):
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: self, local_addr=("127.0.0.1", 0))
        self.port = self.transport.get_extra_info("sockname")[1]
        pbx = self

        class Media(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                pbx.client_rtp = addr
                pbx.audio += data[12:]

        self.rtp, _ = await loop.create_datagram_endpoint(Media, local_addr=("127.0.0.1", 0))

    def close(self):
        self.transport.close()
        self.rtp.close()

    def sdp(self):
        port = self.rtp.get_extra_info("sockname")[1]
        return (f"v=0\r\no=pbx 1 1 IN IP4 127.0.0.1\r\ns=x\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
                f"m=audio {port} RTP/AVP 8 101\r\na=rtpmap:8 PCMA/8000\r\n"
                "a=rtpmap:101 telephone-event/8000\r\n").encode()

    def reply(self, message, addr, status, body=b"", extra=()):
        to = message.get("to")
        if status > 100 and not tag_of(to):
            to += ";tag=pbx"
        headers = [("Via", v) for v in message.all("via")]
        headers += [("From", message.get("from")), ("To", to), ("Call-ID", message.get("call-id")),
                    ("CSeq", message.get("cseq")), ("Contact", f"<sip:pbx@127.0.0.1:{self.port}>"), *extra]
        self.transport.sendto(build(f"SIP/2.0 {status} X", headers, body), addr)

    def datagram_received(self, data, addr):
        message = Message(data)
        self.client = addr
        if message.status is not None:
            self.responses.put_nowait(message)
            return
        self.requests.append(message)
        if message.method in ("REGISTER", "INVITE"):
            given = message.get("authorization")
            if not given:
                challenge = 'Digest realm="asterisk", nonce="n1", qop="auth", algorithm=MD5'
                self.reply(message, addr, 401, extra=[("WWW-Authenticate", challenge)])
                return
            if not self.valid(given, message.method):
                self.reply(message, addr, 403)
                return
        if message.method in ("REGISTER", "BYE"):
            self.reply(message, addr, 200)
        elif message.method == "INVITE":
            number = message.uri.split(":")[1].split("@")[0]
            if number == "486":
                self.reply(message, addr, 486)
            elif number == "000":
                self.ringing = (message, addr)
                self.reply(message, addr, 180)
            else:
                self.reply(message, addr, 180)
                self.reply(message, addr, 200, self.sdp())
        elif message.method == "CANCEL":
            self.reply(message, addr, 200)
            self.reply(self.ringing[0], addr, 487)

    def valid(self, header, method):
        p = {k: v or w for k, v, w in re.findall(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', header)}
        md5 = lambda text: __import__("hashlib").md5(text.encode()).hexdigest()
        ha1 = md5(f"100:asterisk:{self.password}")
        expected = md5(f"{ha1}:n1:{p['nc']}:{p['cnonce']}:auth:{md5(method + ':' + p['uri'])}")
        return p["response"] == expected

    def send_rtp(self, payload_type, stamp, payload):
        self.sequence += 1
        header = struct.pack("!BBHII", 0x80, payload_type, self.sequence, stamp, 1)
        self.rtp.sendto(header + payload, self.client_rtp)

    def press(self, digit, stamp):
        for _ in range(3):  # Wiederholungen mit gleichem Zeitstempel = ein Tastendruck
            self.send_rtp(101, stamp, bytes(["0123456789*#".index(digit), 10, 0, 160]))


class SipTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        cfg = config.load(Path(self.tmp.name))
        (cfg["data_dir"] / "media").mkdir()
        self.pbx = FakePbx()
        await self.pbx.start()
        cfg["sip"].update(server="127.0.0.1", port=self.pbx.port, user="100", password="secret",
                          local_port=0, rtp_start=24000)
        self.sip = SipTelephony(cfg)

    async def asyncTearDown(self):
        await self.sip.close()
        self.pbx.close()
        self.tmp.cleanup()

    async def register(self):
        await self.sip.start()
        for _ in range(100):
            if self.sip.registered:
                return
            await asyncio.sleep(0.05)
        self.fail("nicht angemeldet: " + self.sip.error)

    async def test_wrong_password(self):
        self.pbx.password = "anders"
        await self.sip.start()
        await asyncio.sleep(0.5)
        self.assertFalse(self.sip.registered)
        self.assertIn("403", self.sip.error)

    async def test_call_play_dtmf_hangup(self):
        await self.register()
        call = await self.sip.originate("01701234567", 5)
        tone = array.array("h", [8000, -8000] * 8000).tobytes()
        write_wav(self.sip.media_dir / "tts-ab.wav", tone)
        playing = asyncio.create_task(call.play("file:tts-ab.wav"))
        await asyncio.sleep(0.4)
        self.pbx.press("1", 1000)
        await asyncio.wait_for(playing, 2)  # Taste bricht die 2 s lange Ansage ab
        self.assertEqual(await call.read_digit(1), "1")
        self.assertIsNone(await call.read_digit(0.3))
        self.assertIn(encode_alaw(tone[:320]), bytes(self.pbx.audio))
        await call.hangup()
        methods = [r.method for r in self.pbx.requests]
        self.assertEqual(methods.count("INVITE"), 2)  # ohne und mit Anmeldung
        self.assertIn("ACK", methods)
        self.assertEqual(methods[-1], "BYE")

    async def test_busy_and_no_answer(self):
        await self.register()
        with self.assertRaises(CallFailed) as ctx:
            await self.sip.originate("486", 5)
        self.assertEqual(ctx.exception.reason, "besetzt")
        with self.assertRaises(CallFailed) as ctx:
            await self.sip.originate("000", 1)
        self.assertEqual(ctx.exception.reason, "keine_antwort")
        self.assertIn("CANCEL", [r.method for r in self.pbx.requests])
        self.assertEqual(self.sip.calls, {})

    async def test_incoming_call_is_recorded(self):
        await self.register()
        result = asyncio.get_running_loop().create_future()

        async def handler(call):
            result.set_result(await call.record(10))

        self.sip.on_incoming = handler
        aor = "<sip:200@127.0.0.1>;tag=caller"
        headers = [("Via", "SIP/2.0/UDP 127.0.0.1;branch=z9hG4bKin"), ("From", aor), ("To", "<sip:100@127.0.0.1>"),
                   ("Call-ID", "in-1"), ("CSeq", "1 INVITE"), ("Contact", f"<sip:pbx@127.0.0.1:{self.pbx.port}>"),
                   ("Content-Type", "application/sdp")]
        target = ("127.0.0.1", self.sip.local_port)
        self.pbx.transport.sendto(build("INVITE sip:100@127.0.0.1 SIP/2.0", headers, self.pbx.sdp()), target)
        answer = await asyncio.wait_for(self.pbx.responses.get(), 2)
        while answer.status != 200:
            answer = await asyncio.wait_for(self.pbx.responses.get(), 2)
        ack = [("Via", "SIP/2.0/UDP 127.0.0.1;branch=z9hG4bKack"), ("From", aor), ("To", answer.get("to")),
               ("Call-ID", "in-1"), ("CSeq", "1 ACK")]
        self.pbx.transport.sendto(build(f"ACK {uri_of(answer.get('contact'))} SIP/2.0", ack), target)
        await asyncio.sleep(0.8)  # Piepton
        voice = encode_alaw(array.array("h", [6000, -6000] * 80).tobytes())
        for i in range(30):
            self.pbx.send_rtp(8, i * 160, voice)
            await asyncio.sleep(0.02)  # wie echtes RTP im 20-ms-Takt
        await asyncio.sleep(0.2)
        self.pbx.press("#", 99999)
        media = await asyncio.wait_for(result, 3)
        self.assertTrue(media.startswith("file:rec-"))
        self.assertGreater((self.sip.media_dir / media[5:]).stat().st_size, 8000)
        await asyncio.sleep(0.3)
        self.assertEqual(self.pbx.requests[-1].method, "BYE")
        await self.sip.delete_recording(media)
        self.assertFalse((self.sip.media_dir / media[5:]).exists())

    async def test_packets_from_other_hosts_are_ignored(self):
        await self.register()
        self.sip.datagram_received(b"BYE sip:x SIP/2.0\r\nCall-ID: 1\r\n\r\n", ("10.9.9.9", 5060))
        self.assertIn("md5", digest('realm="r", nonce="n"', "u", "p", "REGISTER", "sip:x").lower())


if __name__ == "__main__":
    unittest.main()
