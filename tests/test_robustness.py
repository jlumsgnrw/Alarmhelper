"""Regressionstests zu den Funden des Audits."""
import asyncio
import time
import unittest

from alarmhelper import config
from alarmhelper.__main__ import cleanup_once
from alarmhelper.ari import AriError, AriTelephony
from alarmhelper.audio import Audio
from alarmhelper.divera import Divera
from alarmhelper.engine import Engine
from alarmhelper.ivr import Menu
from alarmhelper.telephony import Hangup, SimCall
from test_alarmhelper import Base, FakeAudio


class LineGone(SimCall):
    """Spielt normal ab, bis eine Ansage mit dem Stichwort kommt: dann gibt es den Kanal nicht mehr."""

    def __init__(self, keys, word):
        super().__init__(0.001, keys)
        self.word = word

    async def _play(self, media):
        if self.word in media:
            raise RuntimeError("ARI: 404 Channel not found")
        await super()._play(media)


class CallTest(Base):
    async def test_confirmation_survives_a_vanished_line(self):
        self.person("A", "0170111")

        async def originate(number, ring):
            self.dialed.append(number)
            return LineGone(["1"], "Zusage")

        self.telephony.originate = originate
        _, people = await self.run_alarm()
        self.assertEqual((people["A"]["status"], people["A"]["attempts"]), ("zugesagt", 1))
        self.assertEqual(len(self.dialed), 1)

    async def test_recording_stays_when_caller_hangs_up_after_confirming(self):
        self.person("A", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        running_while_deleted = []

        async def delete(media):
            running = self.db.row("SELECT COUNT(*) c FROM alarm WHERE status='laeuft'")["c"]
            running_while_deleted.append(running)

        self.telephony.delete_recording = delete
        call = LineGone([None, "1", "1", "#", None, "#", "1"], "ausgeführt")
        await asyncio.wait_for(Menu(self.engine).handle(call), 20)
        for task in list(self.engine.tasks.values()):
            await task
        self.assertEqual(running_while_deleted, [0])  # genau einmal, erst nach dem Alarm


class AudioTest(Base):
    async def test_parallel_calls_generate_each_text_once(self):
        edge = sapi = 0

        class Offline(Audio):
            async def _edge(self, text):
                nonlocal edge
                edge += 1
                await asyncio.sleep(0.05)
                raise OSError("kein Internet")

            async def _sapi(self, text, target):
                nonlocal sapi
                sapi += 1
                await asyncio.sleep(0.05)
                target.write_bytes(b"x")

        audio = Offline(self.cfg)
        results = await asyncio.gather(*(audio.speak("neu") for _ in range(100)))
        self.assertEqual((edge, sapi, len(set(results))), (1, 1, 1))
        started = time.monotonic()
        self.assertEqual(await audio.speak("neu"), results[0])  # Ersatz ohne Warten
        self.assertLess(time.monotonic() - started, 0.04)

    async def test_edge_is_used_again_once_it_works(self):
        online = False

        class Flaky(Audio):
            async def _edge(self, text):
                if not online:
                    raise OSError("kein Internet")
                return b"\0\0" * 100

            async def _sapi(self, text, target):
                target.write_bytes(b"x")

        audio = Flaky(self.cfg)
        self.assertIn("sapi-", await audio.speak("a"))
        online = True
        audio.failed.clear()
        self.assertIn("sapi-", await audio.speak("a"))  # noch der Ersatz, Erzeugung läuft nebenher
        await asyncio.gather(*audio.pending.values())
        self.assertIn("tts-", await audio.speak("a"))


class CleanupTest(Base):
    async def test_unreachable_pbx_does_not_stop_other_steps(self):
        prepared = []

        class Prepared(FakeAudio):
            async def prepare(self):
                prepared.append(True)

        async def unreachable():
            raise OSError("Anlage nicht erreichbar")

        self.telephony.leftover_recordings = unreachable
        engine = Engine(self.cfg, self.db, Prepared(self.cfg), self.telephony)
        self.db.run("INSERT INTO divera_seen VALUES('id:1', 0)")
        with self.assertLogs("alarmhelper", "ERROR"):
            await cleanup_once(engine)
        self.assertTrue(prepared)
        self.assertEqual(self.db.rows("SELECT * FROM divera_seen"), [])


class DiveraClockTest(Base):
    async def test_wrong_pc_clock(self):
        self.cfg["divera"]["default_groups"] = ["1"]
        self.person("A", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        divera = Divera(self.engine)
        old = {"id": 1, "title": "Einsatz", "ts_create": time.time() - 900}
        self.assertIsNone(divera.handle(old))
        self.assertIn("Uhrzeit", divera.notice)
        # DIVERA sagt, es ist 15 Minuten früher als auf diesem PC: der Alarm ist also frisch.
        divera.server_time(time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(time.time() - 900)))
        alarm_id = divera.handle({**old, "id": 2})
        self.assertIsNotNone(alarm_id)
        self.assertEqual(divera.notice, "")
        await self.engine.tasks[alarm_id]


class AriRobustnessTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ari = AriTelephony(config.tomllib.loads(config.DEFAULT_TOML))
        self.ari.connected = True
        self.requests, self.fail = [], None

        async def request(method, path, ignore=(), **params):
            self.requests.append((method, path))
            if self.fail:
                raise self.fail
            if (method, path) == ("POST", "/channels"):
                event = {"type": "StasisStart", "args": ["out"], "channel": {"id": params["channelId"]}}
                asyncio.get_running_loop().call_soon(self.ari.handle, event)

        self.ari.request = request

    async def test_missing_channel_counts_as_hangup(self):
        call = await self.ari.originate("0170111", 5)
        self.fail = AriError("Channel not found", 404)
        with self.assertRaises(Hangup):
            await call.play("file:tts-ab.wav")

    async def test_channel_is_hung_up_after_a_lost_connection(self):
        call = await self.ari.originate("0170111", 5)
        self.ari.orphans.add(call.id)
        self.ari._ended(call, "fehler")
        self.fail = OSError("getrennt")
        with self.assertLogs("ari", "WARNING"):
            await call.hangup()
        self.fail = None
        await self.ari._hang_up_orphans()
        self.assertEqual(self.requests[-1], ("DELETE", f"/channels/{call.id}"))
        self.assertEqual(self.ari.orphans, set())


if __name__ == "__main__":
    unittest.main()
