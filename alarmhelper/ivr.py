"""Menü für Anrufer: Nachricht aufsprechen, Gruppen wählen, bestätigen."""
import logging

from .telephony import Hangup

log = logging.getLogger("anrufmenue")


class Menu:
    def __init__(self, engine):
        self.engine = engine
        self.active = 0

    async def handle(self, call):
        if self.active >= self.engine.cfg["telephony"]["max_inbound"]:
            await call.hangup()
            return
        self.active += 1
        recording, used = None, False
        try:
            recording = await self._record(call)
            if recording:
                used = await self._choose_and_start(call, recording)
        except Hangup:
            log.info("Anrufer hat aufgelegt")
        except Exception:
            log.exception("Fehler im Anrufmenü")
        finally:
            self.active -= 1
            await call.hangup()
            if recording and not used:
                await self.engine.telephony.delete_recording(recording)

    async def _say(self, call, key):
        await call.play(await self.engine.audio.prompt(key))

    async def _record(self, call):
        recording = None
        try:
            for _ in range(3):
                call.flush()
                await self._say(call, "record_start")
                call.flush()
                recording = await call.record(120)
                if call.hung.is_set():
                    raise Hangup()
                if not recording:
                    await self._say(call, "record_empty")
                    continue
                call.flush()
                for _ in range(4):
                    await self._say(call, "record_menu")
                    digit = await call.read_digit(10)
                    if digit == "1":
                        result, recording = recording, None
                        return result
                    if digit == "2":
                        call.flush()
                        await call.play(recording)
                    elif digit == "9":
                        break
                    else:
                        await self._say(call, "dtmf_timeout" if digit is None else "dtmf_error")
                await self.engine.telephony.delete_recording(recording)
                recording = None
            await self._say(call, "alarm_cancelled")
            return None
        finally:
            if recording:
                await self.engine.telephony.delete_recording(recording)

    async def _number(self, call):
        """Ziffern bis '#'. None bei Zeitablauf. "*" ohne Ziffern bedeutet: Gruppen vorlesen."""
        number = ""
        while True:
            digit = await call.read_digit(10)
            if digit is None:
                return number or None
            if digit == "#":
                return number
            if digit == "*" and not number:
                return digit
            number = "" if digit == "*" else number + digit  # * nach Ziffern: neu eingeben

    async def _read_groups(self, call):
        groups = self.engine.db.rows("SELECT number, name FROM grp ORDER BY CAST(number AS INTEGER)")
        text = " ".join(f"Gruppe {g['number']}: {g['name']}." for g in groups) or "Es sind keine Gruppen angelegt."
        await call.play(await self.engine.audio.speak(text))  # ein Tastendruck bricht ab

    async def _choose_and_start(self, call, recording) -> bool:
        db, chosen, errors, listed = self.engine.db, {}, 0, 0
        call.flush()
        while errors < 4:
            await self._say(call, "group_next" if chosen else "group_first")
            number = await self._number(call)
            if number == "" and chosen:
                break
            row = db.row("SELECT * FROM grp WHERE number=?", number) if number else None
            if number == "*" and listed < 5:
                listed += 1
                await self._read_groups(call)
            elif row:
                chosen[row["number"]] = row["name"]
                await call.play(await self.engine.audio.speak(row["name"]))
            else:
                errors += 1
                await self._say(call, "group_unknown" if number else "dtmf_timeout")
        else:
            await self._say(call, "alarm_cancelled")
            return False

        audio = self.engine.audio
        names = await audio.speak(", ".join(chosen.values()))
        call.flush()
        for _ in range(3):
            await call.play(await audio.prompt("confirm_intro"), names, await audio.prompt("confirm_menu"))
            digit = await call.read_digit(10)
            if digit == "1":
                try:
                    self.engine.trigger(list(chosen), "Anruf", recording=recording)
                except ValueError as e:
                    log.warning("Alarm per Anruf abgelehnt: %s", e)
                    call.flush()
                    await self._say(call, "alarm_failed")
                    return False
                # Ab hier läuft der Alarm: nichts darf mehr dazu führen, dass die Aufnahme gelöscht wird.
                try:
                    call.flush()
                    await self._say(call, "alarm_started")
                except Exception:
                    log.info("Bestätigungsansage nicht mehr abgespielt", exc_info=True)
                return True
            if digit == "9":
                break
            call.flush()
        await self._say(call, "alarm_cancelled")
        return False
