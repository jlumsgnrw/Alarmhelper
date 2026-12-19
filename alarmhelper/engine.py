"""Alarmierung: Warteschlange, Wiederholungen, Rückmeldung."""
import asyncio
import logging
import time

from . import report
from .telephony import CallFailed, Hangup

log = logging.getLogger("alarm")

FINAL = {"zugesagt", "abgesagt", "nicht_erreicht", "uebersprungen", "abgebrochen", "divera_antwort", "abgemeldet"}


class Pacer:
    """Begrenzt, wie viele Anrufe pro Sekunde gestartet werden."""

    def __init__(self, per_second):
        self.gap = 1 / per_second if per_second else 0
        self.next = 0.0

    async def wait(self):
        now = time.monotonic()
        slot = max(now, self.next)
        self.next = slot + self.gap
        await asyncio.sleep(slot - now)


class Engine:
    def __init__(self, cfg, db, audio, telephony, mailer=None):
        self.cfg, self.db, self.audio, self.telephony, self.mailer = cfg, db, audio, telephony, mailer
        t = cfg["telephony"]
        self.slots = asyncio.Semaphore(t["max_outbound"])
        self.pacer = Pacer(t["calls_per_second"])
        self.tasks: dict[int, asyncio.Task] = {}
        self.update_answers = None  # async Funktion(Alarm-ID): DIVERA-Antworten nachtragen
        db.run("UPDATE recipient SET status='abgebrochen' WHERE alarm_id IN "
               "(SELECT id FROM alarm WHERE status='laeuft') AND status NOT IN "
               "('zugesagt','abgesagt','nicht_erreicht','uebersprungen','divera_antwort','abgemeldet')")
        db.run("UPDATE alarm SET status='unterbrochen' WHERE status='laeuft'")

    @property
    def test_only(self):
        return self.cfg["telephony"]["mode"] != "sim" and self.cfg["telephony"]["test_only"]

    def trigger(self, group_keys, source, text=None, recording=None, delay=0, answered=None, divera_ref="") -> int:
        """Legt den Alarm an und startet ihn im Hintergrund.

        delay: Sekunden bis zum ersten Anruf. answered: async Funktion(Name) -> Text der Antwort, wenn
        die Person schon anderweitig geantwortet hat und nicht angerufen werden muss, sonst None.
        """
        groups = self.db.groups_by_key(group_keys)
        text = (text or "").strip()
        if not groups:
            raise ValueError("Keine Gruppe angegeben.")
        if not text and not recording:
            raise ValueError("Keine Nachricht angegeben.")
        if len(text) > 1000:
            raise ValueError("Die Nachricht ist länger als 1000 Zeichen.")
        people = self.db.members([g["id"] for g in groups])
        if not any(p["is_test"] or not self.test_only for p in people):
            hint = " mit Häkchen Testnummer (Testbetrieb ist an)" if self.test_only else ""
            raise ValueError("In diesen Gruppen ist keine aktive Person" + hint + ".")
        alarm_id = self.db.run(
            "INSERT INTO alarm(created,source,groups,text,recording,status,divera_ref) VALUES(?,?,?,?,?,'laeuft',?)",
            time.time(), source, ", ".join(g["name"] for g in groups), text or None, recording, str(divera_ref))
        todo = []
        for p in people:
            skip = self.test_only and not p["is_test"]
            rid = self.db.run("INSERT INTO recipient(alarm_id,name,number,status,updated) VALUES(?,?,?,?,?)",
                              alarm_id, p["name"], p["number"],
                              "uebersprungen" if skip else "wartet_divera" if delay else "wartet", time.time())
            if not skip:
                todo.append((rid, p["number"], p["name"]))
        self.tasks[alarm_id] = asyncio.create_task(self._run(alarm_id, todo, text, recording, delay, answered))
        log.info("Alarm %s ausgelöst (%s), %d Anrufe", alarm_id, source, len(todo))
        return alarm_id

    def apply_limits(self):
        """Nach einer Änderung der Einstellungen; laufende Alarme behalten ihre alten Grenzen."""
        t = self.cfg["telephony"]
        self.slots = asyncio.Semaphore(t["max_outbound"])
        self.pacer = Pacer(t["calls_per_second"])

    async def delete_recording(self, media):
        if media.startswith("file:"):
            (self.audio.dir / media[5:]).unlink(missing_ok=True)
        else:
            await self.telephony.delete_recording(media)

    async def sweep_recordings(self):
        """Löscht liegen gebliebene Aufnahmen auf der Anlage (z. B. nach einem Absturz mitten im Anruf)."""
        leftover = getattr(self.telephony, "leftover_recordings", None)
        if not leftover:
            return
        running = {r["recording"] for r in self.db.rows("SELECT recording FROM alarm WHERE status='laeuft'")}
        for media in await leftover():
            if media not in running:
                await self.telephony.delete_recording(media)
                log.info("Verwaiste Aufnahme gelöscht: %s", media)

    async def delete_finished(self, older_than=None) -> int:
        """Löscht alle nicht mehr laufenden Alarme (optional nur ältere als der Zeitpunkt)."""
        rows = self.db.rows("SELECT id, recording FROM alarm WHERE status!='laeuft' AND created<?",
                            older_than or time.time() + 60)
        for a in rows:
            if a["recording"]:
                await self.delete_recording(a["recording"])
            self.db.run("DELETE FROM alarm WHERE id=?", a["id"])
        return len(rows)

    def cancel(self, alarm_id):
        task = self.tasks.get(alarm_id)
        if task:
            task.cancel()
        return bool(task)

    async def _message(self, text, recording):
        if recording:
            return recording
        try:
            return await self.audio.speak(text)
        except Exception:
            # Lieber ohne Text alarmieren als gar nicht.
            log.exception("Nachricht konnte nicht erzeugt werden")
            return self.audio.tone()

    async def _run(self, alarm_id, todo, text, recording, delay, answered):
        status = "abgeschlossen"
        try:
            message = await self._message(text, recording)
            await asyncio.sleep(delay)
            async with asyncio.TaskGroup() as group:
                for rid, number, name in todo:
                    group.create_task(self._person(rid, number, name, message, answered))
        except asyncio.CancelledError:
            status = "abgebrochen"
            self.db.run("UPDATE recipient SET status='abgebrochen', updated=? WHERE alarm_id=? AND status NOT IN "
                        "('zugesagt','abgesagt','nicht_erreicht','uebersprungen','divera_antwort','abgemeldet')", time.time(), alarm_id)
        except Exception:
            status = "fehler"
            log.exception("Alarm %s ist fehlgeschlagen", alarm_id)
        self.db.run("UPDATE alarm SET status=?, finished=? WHERE id=?", status, time.time(), alarm_id)
        if recording:
            # Die Aufnahme wird nur für die Anrufe gebraucht, danach sofort von der Anlage löschen.
            try:
                await self.delete_recording(recording)
                self.db.run("UPDATE alarm SET recording=NULL WHERE id=?", alarm_id)
            except Exception:
                log.exception("Aufnahme von Alarm %s konnte nicht gelöscht werden", alarm_id)
        self.tasks.pop(alarm_id, None)
        row = self.db.row("SELECT divera_ref FROM alarm WHERE id=?", alarm_id)
        wait = self.cfg["divera"]["report_wait_minutes"]
        # Warten lohnt nur, wenn sich die Antworten auch abfragen lassen.
        if row and row["divera_ref"] and wait and self.update_answers and self.cfg["divera"]["accesskey"]:
            # Manche antworten erst jetzt in DIVERA: E-Mail später. Übersteht auch einen Neustart.
            self.db.run("UPDATE alarm SET report_due=? WHERE id=?", str(time.time() + wait * 60), alarm_id)
        else:
            await self.send_report(alarm_id)

    async def send_report(self, alarm_id):
        row = self.db.row("SELECT divera_ref FROM alarm WHERE id=?", alarm_id)
        if not row:
            return
        if row["divera_ref"] and self.update_answers:
            try:
                await self.update_answers(alarm_id)
            except Exception:
                log.exception("DIVERA-Antworten zu Alarm %s konnten nicht nachgetragen werden", alarm_id)
        if self.mailer:
            await self.mailer.summary(report.view(self.db, self.cfg, alarm_id))

    async def send_due_reports(self, last_refresh=0.0):
        """Verschickt fällige Berichte; bis dahin wird die Anzeige jede Minute aufgefrischt."""
        refresh = time.time() - last_refresh >= 60
        for row in self.db.rows("SELECT id, report_due FROM alarm WHERE report_due!=''"):
            if float(row["report_due"]) <= time.time():
                self.db.run("UPDATE alarm SET report_due='' WHERE id=?", row["id"])
                await self.send_report(row["id"])
            elif refresh and self.update_answers:
                try:
                    await self.update_answers(row["id"])
                except Exception:
                    log.exception("DIVERA-Antworten konnten nicht nachgetragen werden")
        return time.time() if refresh else last_refresh

    async def report_loop(self):
        refreshed = 0.0
        while True:
            try:
                refreshed = await self.send_due_reports(refreshed)
            except Exception:
                log.exception("Bericht konnte nicht erstellt werden")
            await asyncio.sleep(10)

    async def _person(self, rid, number, name, message, answered):
        t, stored = self.cfg["telephony"], number
        dial = t["plus_prefix"] + number[1:] if number.startswith("+") else number
        for attempt in range(1, t["attempts"] + 1):
            # Vielleicht hat sich die Person inzwischen in einem anderen Anruf abgemeldet.
            if self.db.is_opted_out(stored):
                self.db.set_recipient(rid, "abgemeldet")
                return
            result = await self._attempt(rid, dial, attempt, message, name, answered, stored)
            if result in FINAL:
                self.db.set_recipient(rid, result)
                return
            self.db.set_recipient(rid, result if attempt < t["attempts"] else "nicht_erreicht")
            if attempt < t["attempts"]:
                await asyncio.sleep(t["retry_delay"])

    async def _attempt(self, rid, dial, attempt, message, name, answered, number):
        call = None
        try:
            async with self.slots:
                # Unmittelbar vor jedem Anruf nachfragen.
                note = await answered(name) if answered else None
                if note:
                    self.db.set_recipient(rid, "divera_antwort", note=note)
                    return "divera_antwort"
                await self.pacer.wait()
                self.db.set_recipient(rid, "ruft_an", attempt)
                call = await self.telephony.originate(dial, self.cfg["telephony"]["ring_timeout"])
                try:
                    self.db.set_recipient(rid, "im_gespraech")
                    return await self._dialog(call, rid, message, number)
                finally:
                    await call.hangup()
        except CallFailed as e:
            return e.reason
        except Hangup:
            return "ohne_antwort"
        except Exception:
            log.exception("Anruf fehlgeschlagen")
            return "fehler"

    async def _dialog(self, call, rid, message, number):
        prompt = self.audio.prompt
        intro, menu = await prompt("intro"), await prompt("response_menu")
        # Der Hinweis zum Abmelden kommt nur beim ersten Mal.
        items = [intro, message, menu, await prompt("optout_hint")]
        silent = 0
        for _ in range(5):
            await call.play(*items)
            digit = await call.read_digit(8)
            if digit == "9":
                follow = await call.read_digit(5)
                if follow == "9":
                    return await self._opt_out(call, rid, number)
                digit = follow or "9"  # einzelne 9: die nächste Taste zählt
            if digit in ("1", "2"):
                answer = "zugesagt" if digit == "1" else "abgesagt"
                # Sofort speichern: wer jetzt auflegt, hat trotzdem geantwortet.
                self.db.set_recipient(rid, answer)
                try:
                    call.flush()
                    await call.play(await prompt("coming_ok" if digit == "1" else "not_coming_ok"))
                except Exception:  # die Antwort ist gespeichert und darf nicht mehr verloren gehen
                    log.info("Bestätigungsansage nicht mehr abgespielt", exc_info=True)
                return answer
            if digit is None:
                # Eine Mailbox drückt nie eine Taste: nicht lange mit ihr reden.
                silent += 1
                if silent >= max(2, self.cfg["telephony"]["silent_rounds"]):
                    break
            if digit == "0":
                items = [message, menu]
            elif digit is None:
                # Alarmtext wiederholen: so steht er auch auf einer Mailbox, die erst später aufzeichnet.
                items = [await prompt("dtmf_timeout"), message, menu]
            else:
                items = [await prompt("dtmf_error"), menu]
        await call.play(await prompt("goodbye"))
        return "ohne_antwort"

    async def _opt_out(self, call, rid, number):
        """Taste 99: keine weiteren Alarmanrufe, rückgängig in der Weboberfläche."""
        self.db.opt_out(number)
        self.db.set_recipient(rid, "abgemeldet")
        log.info("Abmeldung per Telefon: %s", number)
        try:
            call.flush()
            await call.play(await self.audio.prompt("optout_ok"))
        except Exception:  # die Abmeldung ist gespeichert
            log.info("Bestätigung der Abmeldung nicht mehr abgespielt", exc_info=True)
        return "abgemeldet"
