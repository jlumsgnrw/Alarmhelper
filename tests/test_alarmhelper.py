"""Tests ohne Telefonanlage und ohne Internet:  python -m unittest discover tests"""
import asyncio
import logging
import os
import subprocess
import re
import socket
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aiohttp
from aiohttp.test_utils import TestClient, TestServer

from alarmhelper import config
from alarmhelper.ari import AriTelephony
from alarmhelper.audio import Audio
from alarmhelper.db import Database
from alarmhelper.divera import Divera
from alarmhelper.engine import Engine
from alarmhelper.ivr import Menu
from alarmhelper.mail import Mailer
from alarmhelper.server import WebServer
from alarmhelper.telephony import CallFailed, SimCall, SimTelephony
from alarmhelper.web import Web, is_local


class FakeAudio(Audio):
    async def speak(self, text):
        return "say:" + text


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = config.load(self.tmp)
        self.cfg["telephony"].update(retry_delay=0, calls_per_second=0)
        self.db = Database(self.tmp / "t.db")
        self.group = self.db.save_group("1", "Zug 1")
        self.script = {}  # Nummer -> Liste von (Ergebnis, Tasten)
        self.dialed = []
        self.telephony = SimTelephony(speed=0.001, outcome=self.outcome)
        self.engine = Engine(self.cfg, self.db, FakeAudio(self.cfg), self.telephony)

    async def asyncTearDown(self):
        self.db.con.close()
        shutil.rmtree(self.tmp)

    def outcome(self, number):
        self.dialed.append(number)
        queue = self.script.get(number, [])
        return queue.pop(0) if queue else ("keine_antwort", [])

    def person(self, name, number, **kw):
        return self.db.save_person(name, number, [self.group], **kw)

    async def run_alarm(self, **kw):
        alarm_id = self.engine.trigger(["1"], "Test", text="Feuer", **kw)
        await asyncio.wait_for(self.engine.tasks[alarm_id], 20)
        view = self.db.alarm_view(alarm_id)
        return view, {r["name"]: r for r in view["recipients"]}


class EngineTest(Base):
    async def test_answers_retries_and_voicemail(self):
        self.person("Ja", "0170 111")
        self.person("Nein", "0170 222")
        self.person("Mailbox", "0170 333")
        self.person("Spaet", "+49170444")
        self.person("Inaktiv", "0170 555", active=False)
        self.script = {
            "0170111": [("ok", ["1"])],
            "0170222": [("ok", ["2"])],
            "0170333": [("ok", [None, None, "hangup"])] * 3,
            "0049170444": [("besetzt", []), ("ok", [None, None, None, "1"])],
        }
        view, r = await self.run_alarm()
        self.assertEqual(view["status"], "abgeschlossen")
        self.assertEqual((r["Ja"]["status"], r["Ja"]["attempts"]), ("zugesagt", 1))
        self.assertEqual(r["Nein"]["status"], "abgesagt")
        self.assertEqual((r["Mailbox"]["status"], r["Mailbox"]["attempts"]), ("nicht_erreicht", 3))
        self.assertEqual((r["Spaet"]["status"], r["Spaet"]["attempts"]), ("zugesagt", 2))
        self.assertNotIn("Inaktiv", r)

    async def test_voicemail_is_hung_up_after_two_rounds(self):
        self.cfg["telephony"]["attempts"] = 1
        self.person("Mailbox", "0170333")
        calls = []
        original = self.telephony.originate

        async def remember(number, ring):
            calls.append(await original(number, ring))
            return calls[-1]

        self.telephony.originate = remember
        self.script = {"0170333": [("ok", [])]}
        _, r = await self.run_alarm()
        self.assertEqual(r["Mailbox"]["status"], "nicht_erreicht")
        # Ansage, Text, Menü, Abmelde-Hinweis; Zeitüberschreitung, Text, Menü; Verabschiedung.
        played = calls[0].played
        self.assertEqual(len(played), 8)
        self.assertEqual(played.count("say:Feuer"), 2)
        self.assertEqual(sum("zweimal die 9" in p for p in played), 1)

    async def test_live_test_mode_only_dials_test_numbers(self):
        self.cfg["telephony"]["mode"] = "ari"
        self.person("Echt", "0170111")
        self.person("Test", "0170222", is_test=True)
        self.script = {"0170222": [("ok", ["1"])]}
        _, r = await self.run_alarm()
        self.assertEqual(self.dialed, ["0170222"])
        self.assertEqual(r["Echt"]["status"], "uebersprungen")

    async def test_live_test_mode_without_test_number_refuses(self):
        self.cfg["telephony"]["mode"] = "ari"
        self.person("Echt", "0170111")
        with self.assertRaises(ValueError):
            self.engine.trigger(["1"], "Test", text="x")
        self.assertEqual(self.dialed, [])

    async def test_outbound_limit(self):
        self.engine.slots = asyncio.Semaphore(2)
        running = peak = 0
        original = self.telephony.originate

        async def counting(number, ring):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            try:
                return await original(number, ring)
            finally:
                running -= 1

        self.telephony.originate = counting
        for i in range(6):
            self.person(f"P{i}", f"0170{i}00")
        await self.run_alarm()
        self.assertEqual(peak, 2)

    async def test_cancel(self):
        self.cfg["telephony"]["retry_delay"] = 60
        self.person("A", "0170111")
        alarm_id = self.engine.trigger(["Zug 1"], "Test", text="x")
        task = self.engine.tasks[alarm_id]
        await asyncio.sleep(0.05)
        self.assertTrue(self.engine.cancel(alarm_id))
        await asyncio.wait_for(task, 5)
        view = self.db.alarm_view(alarm_id)
        self.assertEqual((view["status"], view["recipients"][0]["status"]), ("abgebrochen", "abgebrochen"))

    async def test_mail_summary(self):
        self.person("Ja", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        view, _ = await self.run_alarm()
        self.cfg["mail"].update(sender="a@example.org", recipients=["b@example.org"])
        msg = Mailer(self.cfg).build(view)
        self.assertIn("1 von 1", msg["Subject"])
        self.assertIn("Ja: kommt", msg.get_content())


class MenuTest(Base):
    async def call_in(self, keys):
        deleted = []

        async def delete(media):
            deleted.append(media)

        self.telephony.delete_recording = delete
        call = SimCall(0.001, keys)
        await asyncio.wait_for(Menu(self.engine).handle(call), 20)
        for task in list(self.engine.tasks.values()):
            await task
        return call, deleted, self.db.rows("SELECT * FROM alarm")

    async def test_record_choose_confirm(self):
        self.person("A", "0170111")
        # record_start, record_menu=1, group_first=1 #, Gruppenname, group_next=#, Bestätigung=1
        _, deleted, alarms = await self.call_in([None, "1", "1", "#", None, "#", "1"])
        self.assertEqual(len(alarms), 1)
        # Nach dem Alarm wird die Aufnahme gelöscht.
        self.assertEqual(len(deleted), 1)
        self.assertTrue(deleted[0].startswith("rec:"))
        self.assertIsNone(self.db.row("SELECT recording FROM alarm")["recording"])

    async def test_hangup_triggers_nothing_and_deletes_recording(self):
        self.person("A", "0170111")
        _, deleted, alarms = await self.call_in([None, "1", "1", "#", "hangup"])
        self.assertEqual(len(alarms), 0)
        self.assertEqual(len(deleted), 1)

    async def test_abort_with_9(self):
        self.person("A", "0170111")
        _, deleted, alarms = await self.call_in([None, "1", "1", "#", None, "#", "9"])
        self.assertEqual(len(alarms), 0)
        self.assertEqual(len(deleted), 1)


    async def test_star_reads_the_groups_and_3_is_a_normal_group(self):
        self.person("A", "0170111")
        self.db.save_person("B", "0170333", [self.db.save_group("3", "Drei")])
        # Aufnahme übernehmen, * = vorlesen, dann Gruppe 3, abschließen, bestätigen
        call, _, alarms = await self.call_in([None, "1", "*", None, "3", "#", None, "#", "1"])
        self.assertIn("say:Gruppe 1: Zug 1. Gruppe 3: Drei.", call.played)
        self.assertEqual([a["groups"] for a in alarms], ["Drei"])


class Presses(SimCall):
    """Drückt während der ersten Ansage alle angegebenen Tasten hintereinander."""

    def __init__(self, keys):
        super().__init__(0.001)
        self.keys = keys

    async def _play(self, media):
        self.played.append(media)
        await asyncio.sleep(0.001)
        keys, self.keys = self.keys, []
        for key in keys:
            self.push_digit(key)


class OptOutTest(Base):
    def phones(self, **keys):
        async def originate(number, ring):
            self.dialed.append(number)
            return Presses(list(keys["n" + number]))

        self.telephony.originate = originate

    async def test_99_deactivates_and_can_be_undone(self):
        pid = self.person("A", "0170111")
        self.person("B", "0170222")
        self.phones(n0170111="99", n0170222="1")
        view, people = await self.run_alarm()
        self.assertEqual((people["A"]["status"], people["A"]["attempts"]), ("abgemeldet", 1))
        row = self.db.row("SELECT * FROM person WHERE id=?", pid)
        self.assertEqual(row["active"], 0)
        self.assertTrue(row["opted_out"])
        _, people = await self.run_alarm()
        self.assertNotIn("A", people)  # wird nicht mehr alarmiert
        self.db.import_csv("name;nummer;gruppen;test\nA;0170111;;\n")
        self.assertEqual(len(self.db.members([self.group])), 1)  # Import meldet niemanden wieder an
        self.db.set_password("geheim-123")
        async with TestClient(TestServer(Web(self.engine).app())) as client:
            response = await client.post("/login", data={"password": "geheim-123"}, allow_redirects=False)
            client.session.cookie_jar.clear()
            headers = {"Cookie": f"session={response.cookies['session'].value}"}
            page = await (await client.get("/people", headers=headers)).text()
            self.assertIn("Per Telefon abgemeldet (1)", page)
            csrf = re.search(r"name=csrf value='([^']+)'", page)[1]
            await client.post("/people/reactivate", data={"csrf": csrf, "id": str(pid)}, headers=headers,
                              allow_redirects=False)
        self.assertEqual(len(self.db.members([self.group])), 2)
        self.assertFalse(self.db.is_opted_out("0170111"))

    async def test_single_9_is_not_an_opt_out(self):
        self.person("A", "0170111")
        self.phones(n0170111="91")  # einmal 9 und dann 1: kein Abmelden
        _, people = await self.run_alarm()
        self.assertEqual(people["A"]["status"], "zugesagt")
        self.assertEqual(len(self.db.members([self.group])), 1)


class DataAndWebTest(Base):
    async def test_numbers_and_csv(self):
        with self.assertRaises(ValueError):
            self.db.save_person("X", "0170;Dial(1)", [])
        self.assertEqual(self.db.import_csv("name;nummer;gruppen;test\nA;0170 1;1;ja\n")[:2], (1, 0))
        with self.assertRaises(ValueError):
            self.db.import_csv("name;nummer;gruppen;test\nB;01702;1;\nC;01703;99;\n")
        self.assertEqual([p["name"] for p in self.db.rows("SELECT name FROM person")], ["A"])

    async def test_drk_export_upload_keeps_groups_and_test_flag(self):
        self.db.save_person("Alt", "01701111111", [self.group], is_test=True)
        content = ('"Nachname";"Vorname";"Einrichtung";"Mobilfunk privat";"Mobilfunk dienstlich (DRK)"\n'
                   '"Mustermann";"J\u00f6rg";"KV";"+49 170 1111111";""\n'
                   '"Beispiel";"Eva";"KV";"+49 171 2222222, +49 171 3333333";""\n'
                   '"Leer";"Lea";"KV";"";""\n')
        self.db.set_password("geheim-123")
        async with TestClient(TestServer(Web(self.engine).app())) as client:
            response = await client.post("/login", data={"password": "geheim-123"}, allow_redirects=False)
            client.session.cookie_jar.clear()
            headers = {"Cookie": f"session={response.cookies['session'].value}"}
            page = await (await client.get("/people", headers=headers)).text()
            form = aiohttp.FormData()
            form.add_field("csrf", re.search(r"name=csrf value='([^']+)'", page)[1])
            form.add_field("file", content.encode("cp1252"), filename="export.csv")
            form.add_field("group", "")
            result = await (await client.post("/people/import", data=form, headers=headers)).text()
        self.assertIn("1 neu, 1 aktualisiert", result)
        old = self.db.find_number("+491701111111")
        self.assertEqual((old["name"], old["is_test"]), ("J\u00f6rg Mustermann", 1))
        self.assertEqual(len(self.db.members([self.group])), 1)
        self.assertEqual(self.db.find_number("01712222222")["number"], "01712222222")

    async def test_old_prompt_settings_are_migrated(self):
        path = self.tmp / "config.toml"
        text = path.read_text(encoding="utf-8")
        text = re.sub(r'(?m)^intro = .*$', 'intro = "tta:tta-intro.wav"', text)
        text = re.sub(r'(?m)^goodbye = .*$', 'goodbye = "text:Tschuess."', text)
        text = re.sub(r'(?m)^group_first = .*$', 'group_first = "text:' + config.OUTDATED_PROMPTS["group_first"][1] + '"', text)
        path.write_text(text, encoding="utf-8")
        prompts = config.load(self.tmp)["prompts"]
        self.assertEqual((prompts["intro"], prompts["goodbye"]), ("Achtung, Alarmierung.", "Tschuess."))
        self.assertIn("Stern-Taste", prompts["group_first"])

    async def test_web_and_api(self):
        self.assertTrue(is_local("192.168.1.5"))
        self.assertFalse(is_local("8.8.8.8"))
        self.person("A", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        async with TestClient(TestServer(Web(self.engine, Divera(self.engine)).app())) as client:
            body = {"groups": ["1"], "text": "Feuer"}
            self.assertEqual((await client.post("/api/alarm", json=body)).status, 401)
            auth = {"Authorization": f"Bearer {self.db.api_token()}"}
            self.assertEqual((await client.post("/api/alarm", json={"text": "x"}, headers=auth)).status, 400)
            self.assertEqual((await client.post("/api/alarm", data="{", headers=auth)).status, 400)
            response = await client.post("/api/alarm", json=body, headers=auth)
            self.assertEqual(response.status, 201)
            alarm_id = (await response.json())["id"]
            await self.engine.tasks[alarm_id]
            status = await (await client.get(f"/api/alarm/{alarm_id}", headers=auth)).json()
            self.assertEqual(status["recipients"][0]["status"], "zugesagt")

            response = await client.get("/people", allow_redirects=False)
            self.assertEqual(response.headers["Location"], "/login")
            self.db.set_password("geheim-123")
            response = await client.post("/login", data={"password": "geheim-123"}, allow_redirects=False)
            # IP-Adressen speichert der Test-Client nicht als Cookie, daher von Hand.
            client.session.cookie_jar.clear()
            headers = {"Cookie": f"session={response.cookies['session'].value}"}
            for page in ("/", "/people", "/groups", "/settings", f"/alarm/{alarm_id}"):
                self.assertEqual((await client.get(page, headers=headers)).status, 200, page)
            response = await client.post("/groups", data={"number": "2", "name": "B"}, headers=headers)
            self.assertEqual(response.status, 403)  # ohne CSRF-Token
            self.assertEqual((await client.get("/media/..%2Ft.db")).status, 404)


class DiveraTest(Base):
    def alarm(self, aid, **kw):
        return {"id": aid, "title": "FEUER3", "text": "Rauch.", "address": "Hafen 1",
                "group": [4711], "ts_create": time.time(), **kw}

    async def test_poll_triggers_each_new_alarm_once(self):
        self.db.save_group("1", "Zug 1", self.group, "4711")
        self.person("A", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        divera = Divera(self.engine)
        answer = lambda *a: {"success": True, "data": {"items": {str(x["id"]): x for x in a}}}
        divera.process_poll(answer(self.alarm(1)))  # Bestand beim ersten Start
        self.assertEqual(self.engine.tasks, {})
        divera.process_poll(answer(self.alarm(1), self.alarm(2), self.alarm(3, closed=True),
                                   self.alarm(4, ts_create=time.time() - 3600)))
        divera.process_poll(answer(self.alarm(2)))
        for task in list(self.engine.tasks.values()):
            await task
        alarms = self.db.rows("SELECT * FROM alarm")
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["text"], "FEUER3. Rauch. Hafen 1.")

    async def test_unmapped_group_without_default_does_not_call(self):
        self.person("A", "0170111")
        self.assertIsNone(Divera(self.engine).handle(self.alarm(5, group=[1])))
        self.assertEqual(self.dialed, [])

    def fake_api(self, divera, answered, people):
        async def fetch(path):
            if path == "alarms":
                return {"success": True, "data": {"items": {"7": {"id": 7, "ucr_answered": answered}}}}
            return {"data": {"cluster": {"consumer": people}}}

        divera.fetch = fetch

    async def test_only_unanswered_people_are_called(self):
        self.cfg["divera"].update(accesskey="k", default_groups=["1"], wait_minutes=0)
        for name, number in (("J\u00f6rg M\u00fcller", "0170111"), ("Eva Stumm", "0170222"),
                             ("Nicht Drin", "0170333"), ("Max Doppelt", "0170444")):
            self.person(name, number)
        self.script = {n: [("ok", ["1"])] for n in ("0170222", "0170333", "0170444")}
        divera = Divera(self.engine)
        self.fake_api(divera, {"5": {"11": {}, "33": {}}}, {
            "11": {"firstname": "Joerg", "lastname": "Mueller"},
            "22": {"firstname": "Eva", "lastname": "Stumm"},
            "33": {"firstname": "Max", "lastname": "Doppelt"},
            "44": {"firstname": "Max", "lastname": "Doppelt"}})
        alarm_id = divera.handle(self.alarm(7))
        await asyncio.wait_for(self.engine.tasks[alarm_id], 20)
        status = {r["name"]: r["status"] for r in self.db.alarm_view(alarm_id)["recipients"]}
        self.assertEqual(status["J\u00f6rg M\u00fcller"], "divera_antwort")
        self.assertNotIn("0170111", self.dialed)
        self.assertEqual(sorted(self.dialed), ["0170222", "0170333", "0170444"])
        self.assertEqual(self.db.get("divera_unmatched"), "Nicht Drin")

    async def test_everyone_is_called_when_divera_fails(self):
        self.cfg["divera"].update(accesskey="geheimer-key", default_groups=["1"], wait_minutes=0)
        self.person("A B", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        divera = Divera(self.engine)

        async def fetch(path):
            raise ValueError("Fehler bei ?accesskey=geheimer-key")

        divera.fetch = fetch
        alarm_id = divera.handle(self.alarm(7))
        await asyncio.wait_for(self.engine.tasks[alarm_id], 20)
        self.assertEqual(self.dialed, ["0170111"])
        self.assertNotIn("geheimer-key", divera.error)

    async def test_waits_before_calling_and_can_be_switched_off(self):
        self.cfg["divera"].update(accesskey="k", default_groups=["1"])
        self.person("A B", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        divera = Divera(self.engine)
        alarm_id = divera.handle(self.alarm(7))
        await asyncio.sleep(0.2)
        self.assertEqual(self.dialed, [])
        self.assertEqual(self.db.alarm_view(alarm_id)["recipients"][0]["status"], "wartet_divera")
        task = self.engine.tasks[alarm_id]
        self.engine.cancel(alarm_id)
        await asyncio.wait_for(task, 5)
        self.cfg["divera"]["only_unanswered"] = False
        alarm_id = divera.handle(self.alarm(8))
        # Ohne die Funktion wird sofort angerufen, nicht erst nach 3 Minuten.
        await asyncio.wait_for(self.engine.tasks[alarm_id], 20)
        self.assertEqual(self.dialed, ["0170111"])

    async def test_setting_in_web_ui(self):
        self.db.set_password("geheim-123")
        async with TestClient(TestServer(Web(self.engine, Divera(self.engine)).app())) as client:
            response = await client.post("/login", data={"password": "geheim-123"}, allow_redirects=False)
            client.session.cookie_jar.clear()
            headers = {"Cookie": f"session={response.cookies['session'].value}"}
            page = await (await client.get("/settings", headers=headers)).text()
            self.assertIn("type=number name=wait_minutes min=0 max=60 required value='3'", page)
            csrf = re.search(r"name=csrf value='([^']+)'", page)[1]
            await client.post("/settings/divera", data={"csrf": csrf, "wait_minutes": "5"}, headers=headers)
        saved = config.load(self.tmp)["divera"]
        self.assertEqual((saved["only_unanswered"], saved["wait_minutes"]), (False, 5))

    async def test_bad_answer_is_an_error(self):
        with self.assertRaises(ValueError):
            Divera(self.engine).process_poll({"success": False})

    async def test_webhook_needs_secret(self):
        self.cfg["divera"]["default_groups"] = ["1"]
        self.person("A", "0170111")
        self.script = {"0170111": [("ok", ["1"])]}
        divera = Divera(self.engine)
        async with TestClient(TestServer(divera.webhook_app())) as client:
            self.assertEqual((await client.post("/divera/falsch", json=self.alarm(9))).status, 404)
            self.assertEqual((await client.get("/")).status, 404)
            url = "/divera/" + divera.secret()
            self.assertEqual((await client.post(url, data="x")).status, 400)
            first = await (await client.post(url, json=self.alarm(9))).json()
            again = await (await client.post(url, json=self.alarm(9))).json()
            self.assertIsNotNone(first["alarm"])
            self.assertIsNone(again["alarm"])
            for task in list(self.engine.tasks.values()):
                await task


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class WebServerTest(Base):
    async def test_change_port_in_settings(self):
        old, new = free_port(), free_port()
        self.cfg["web"].update(port=old, public_url=f"http://127.0.0.1:{old}")
        server = WebServer()
        await server.start(Web(self.engine, None, server).app(), "127.0.0.1", old)
        self.db.set_password("geheim-123")
        jar = aiohttp.CookieJar(unsafe=True)
        try:
            async with aiohttp.ClientSession(cookie_jar=jar) as client:
                base = f"http://127.0.0.1:{old}"
                await client.post(base + "/login", data={"password": "geheim-123"})
                page = await (await client.get(base + "/settings")).text()
                csrf = re.search(r"name=csrf value='([^']+)'", page)[1]
                form = {"csrf": csrf, "host": "127.0.0.1", "port": str(new), "public_url": base}
                self.assertEqual((await client.post(base + "/settings/web", data=form)).status, 200)
                await asyncio.sleep(1.5)
                self.assertEqual((await client.get(f"http://127.0.0.1:{new}/settings")).status, 200)
            saved = config.load(self.tmp)["web"]
            self.assertEqual((saved["port"], saved["public_url"]), (new, f"http://127.0.0.1:{new}"))
        finally:
            await server.stop()

    async def test_pbx_settings_saved_and_applied(self):
        from alarmhelper.ari import AriTelephony
        self.db.set_password("geheim-123")
        web_ui = Web(self.engine)
        async with TestClient(TestServer(web_ui.app())) as client:
            response = await client.post("/login", data={"password": "geheim-123"}, allow_redirects=False)
            client.session.cookie_jar.clear()
            headers = {"Cookie": f"session={response.cookies['session'].value}"}
            page = await (await client.get("/settings", headers=headers)).text()
            csrf = re.search(r"name=csrf value='([^']+)'", page)[1]
            form = {"csrf": csrf, "mode": "ari", "test_only": "on", "url": "http://127.0.0.1:1",
                    "user": "alarmhelper", "password": 'ge"heim\\ü', "caller_id": "",
                    "endpoint": "Local/{number}@from-internal"}
            # Mit 127.0.0.1 könnte die FreePBX keine Ansagen holen: Echtbetrieb wird abgelehnt.
            response = await client.post("/settings/pbx", data=form, headers=headers)
            self.assertIn("stumm", await response.text())
            self.assertIsInstance(self.engine.telephony, SimTelephony)
            self.cfg["web"].update(host="0.0.0.0", public_url="http://192.168.1.20:8080")
            response = await client.post("/settings/pbx", data=form, headers=headers, allow_redirects=False)
            self.assertEqual(response.status, 302)
            self.assertIsInstance(self.engine.telephony, AriTelephony)
            page = await (await client.get("/settings", headers=headers)).text()
            self.assertIn("KEINE VERBINDUNG", page)
            self.assertNotIn("ge&quot;heim", page)
            await client.post("/settings/pbx", data={**form, "password": "", "mode": "sim"}, headers=headers)
        saved = config.load(self.tmp)
        self.assertEqual(saved["ari"]["password"], 'ge"heim\\ü')
        self.assertEqual(saved["telephony"]["mode"], "sim")

    async def test_bad_values_are_rejected(self):
        for values in (("x", "80", "http://a"), ("0.0.0.0", "70000", "http://a"), ("0.0.0.0", "80", "http://a'\n")):
            with self.assertRaises(ValueError, msg=values):
                config.check_web(*values[:2], values[2] if "\n" not in values[2] else 'http://a"b')


class PortCommandTest(unittest.TestCase):
    def test_port_option_and_busy_port_message(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen()
            env = {**os.environ, "ALARMHELPER_DATA": tmp}

            def run(*args):
                return subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "alarmhelper", *args], env=env,
                                      cwd=config.PROJECT_DIR, capture_output=True, text=True, encoding="utf-8", timeout=60)

            port = busy.getsockname()[1]
            self.assertEqual(run("--port", str(port)).returncode, 0)
            web_cfg = config.load(Path(tmp))["web"]
            self.assertEqual((web_cfg["port"], web_cfg["public_url"]), (port, f"http://127.0.0.1:{port}"))
            result = run()
            self.assertEqual(result.returncode, 1)
            self.assertIn("belegt oder von Windows gesperrt", result.stderr)
            logging.shutdown()


class AriTest(unittest.IsolatedAsyncioTestCase):
    """Prüft die Ereignisverarbeitung gegen nachgebildete ARI-Antworten."""

    async def asyncSetUp(self):
        cfg = config.tomllib.loads(config.DEFAULT_TOML)
        self.ari = AriTelephony(cfg)
        self.ari.connected = True
        self.requests = []
        self.cause = None

        async def request(method, path, ignore=(), **params):
            self.requests.append((method, path, params))
            loop = asyncio.get_running_loop()
            if (method, path) == ("POST", "/channels"):
                channel = {"id": params["channelId"]}
                event = ({"type": "StasisStart", "args": ["out"], "channel": channel} if self.cause is None
                         else {"type": "ChannelDestroyed", "cause": self.cause, "channel": channel})
                loop.call_soon(self.ari.handle, event)

        self.ari.request = request

    async def test_answer_dtmf_interrupts_playback(self):
        call = await self.ari.originate("0170111", 5)
        self.assertEqual(self.requests[0][2]["endpoint"], "Local/0170111@from-internal")
        asyncio.get_running_loop().call_later(
            0.01, self.ari.handle, {"type": "ChannelDtmfReceived", "digit": "1", "channel": {"id": call.id}})
        await asyncio.wait_for(call.play("file:tts-ab.wav"), 2)
        self.assertEqual(await call.read_digit(1), "1")
        self.assertEqual(self.requests[1][2]["media"], "sound:http://127.0.0.1:8080/media/tts-ab.wav")
        self.assertEqual(self.requests[-1][0], "DELETE")

    async def test_silent_recording_is_deleted(self):
        call = await self.ari.originate("0170111", 5)

        def finish():
            name = self.requests[-1][2]["name"]
            self.ari.handle({"type": "RecordingFinished",
                             "recording": {"name": name, "state": "done", "talking_duration": 0}})

        asyncio.get_running_loop().call_later(0.05, finish)
        self.assertIsNone(await call.record(10))
        self.assertEqual(self.requests[-1][0], "DELETE")
        self.assertIn("/recordings/stored/ah-", self.requests[-1][1])

    async def test_sweep_keeps_running_and_foreign_recordings(self):
        stored = [{"name": "ah-" + "a" * 32}, {"name": "ah-" + "b" * 32}, {"name": "fremd"}]

        class Response:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            def raise_for_status(self):
                pass

            async def json(self):
                return stored

        self.ari.session = type("S", (), {"get": lambda _, url: Response()})()
        self.ari.created.add("ah-" + "b" * 32)
        self.assertEqual(await self.ari.leftover_recordings(), ["rec:ah-" + "a" * 32])

    async def test_busy(self):
        self.cause = 17
        with self.assertRaises(CallFailed) as ctx:
            await self.ari.originate("0170111", 5)
        self.assertEqual(ctx.exception.reason, "besetzt")
        self.assertEqual(self.ari.calls, {})


if __name__ == "__main__":
    unittest.main()
