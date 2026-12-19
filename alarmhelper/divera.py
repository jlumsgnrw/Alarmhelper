"""Alarme von DIVERA 24/7 übernehmen: per API-Abfrage und/oder Webhook.

Das Antwortformat von GET /api/v2/alarms ist in den Hilfeseiten nicht beschrieben,
deshalb wird es hier bewusst nachsichtig gelesen.
"""
import asyncio
import email.utils
import hashlib
import hmac
import json
import logging
import re
import time
import unicodedata

import aiohttp
from aiohttp import web

log = logging.getLogger("divera")


def alarm_list(payload) -> list:
    """Findet die Alarme in der API-Antwort (data.items als Objekt oder Liste)."""
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise ValueError("DIVERA meldet einen Fehler")
    data = payload.get("data", payload)
    items = data.get("items", data) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list) or not all(isinstance(a, dict) and "id" in a for a in items):
        raise ValueError("Unbekanntes Antwortformat")
    return items


def spoken_text(alarm: dict) -> str:
    parts = [str(alarm.get(k) or "").strip().rstrip(".") for k in ("title", "text", "address")]
    text = ". ".join(p for p in parts if p)
    return (text + "." if text else "Alarm von DIVERA.")[:1000]


def name_key(name: str) -> str:
    """Vergleichsform: Groß/klein, Umlaute, Akzente und Reihenfolge der Namensteile sind egal."""
    name = name.casefold()
    for umlaut, ersatz in (("ä", "ae"), ("ö", "oe"), ("ü", "ue")):
        name = name.replace(umlaut, ersatz)
    name = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return " ".join(sorted(re.findall(r"[a-z0-9]+", name)))


def answered_status(alarm: dict):
    """{Personen-ID: Status-ID} aller, die geantwortet haben. None, wenn DIVERA nichts dazu liefert."""
    data = alarm.get("ucr_answered")
    if data is None or (isinstance(data, list) and data):
        return None
    latest = {}
    for status_id, people in (data or {}).items():
        if isinstance(people, dict):
            for ucr, answer in people.items():
                ts = answer.get("ts", 0) if isinstance(answer, dict) else 0
                if str(ucr) not in latest or ts >= latest[str(ucr)][0]:
                    latest[str(ucr)] = (ts, str(status_id))
    return {ucr: status for ucr, (_, status) in latest.items()}


class Answers:
    """Fragt für einen Alarm nach, ob eine Person in DIVERA schon geantwortet hat.

    Liefert den Namen des DIVERA-Status oder None. Im Zweifel None, die Person wird dann angerufen.
    """

    def __init__(self, divera, alarm_id, max_age=5):
        self.divera, self.alarm_id, self.max_age = divera, str(alarm_id), max_age
        self.names, self.loaded = {}, 0.0
        self.lock = asyncio.Lock()

    async def __call__(self, name: str):
        async with self.lock:  # viele gleichzeitige Anrufe, nur eine Abfrage
            if time.monotonic() - self.loaded >= self.max_age:
                self.names = await self._load()
                self.loaded = time.monotonic()
        key = name_key(name)
        # Zwei gleiche Namen im Alarmhelper: nicht zuordenbar, also anrufen.
        same = sum(name_key(p["name"]) == key for p in self.divera.db.rows("SELECT name FROM person"))
        return self.names.get(key) if same == 1 else None

    async def _load(self) -> dict:
        try:
            alarms = alarm_list(await self.divera.fetch("alarms"))
            alarm = next((a for a in alarms if str(a["id"]) == self.alarm_id), None)
            done = answered_status(alarm) if alarm else None
            if done is None:
                raise ValueError("DIVERA liefert für diesen Alarm keine Rückmeldungen")
            cluster = (await self.divera.fetch("pull/all"))["data"]["cluster"]
            statuses = cluster.get("status") or {}
            self.divera.remember_statuses(statuses)
            by_name = self.divera.compare_names(cluster["consumer"])
            # Bei Namensvettern in DIVERA müssen alle geantwortet haben.
            return {key: (statuses.get(done[min(ids)]) or {}).get("name") or "geantwortet"
                    for key, ids in by_name.items() if key and ids <= done.keys()}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.divera.error = "Rückmeldungen aus DIVERA nicht abrufbar: " + self.divera.redact(e)
            log.error(self.divera.error)
            return {}


class Divera:
    def __init__(self, engine):
        self.engine, self.db = engine, engine.db
        self.cfg = engine.cfg["divera"]
        self.last_poll = None
        self.error = ""
        self.notice = ""  # nicht ausgelöster Alarm; bleibt stehen, bis wieder einer ausgelöst wird
        self.clock_offset = 0.0  # DIVERA-Zeit minus PC-Zeit
        self.poller = self.hook = None

    async def start(self):
        """Startet Abfrage und Webhook entsprechend den Einstellungen; auch nach Änderungen."""
        await self.stop()
        self.error = ""
        if self.cfg["webhook_port"]:
            try:
                # Kein Zugriffsprotokoll: die URL enthält das Geheimnis.
                self.hook = web.AppRunner(self.webhook_app(), access_log=None)
                await self.hook.setup()
                await web.TCPSite(self.hook, self.cfg["webhook_host"], self.cfg["webhook_port"]).start()
            except OSError as e:
                self.error = f"Webhook-Port {self.cfg['webhook_port']} nicht nutzbar: {e}"
                log.error(self.error)
        if self.cfg["poll"]:
            if self.cfg["accesskey"]:
                self.poller = asyncio.create_task(self.poll())
            else:
                self.error = "API-Abfrage ist an, aber es fehlt der Accesskey."
                log.error(self.error)

    async def stop(self):
        if self.poller:
            self.poller.cancel()
        if self.hook:
            await self.hook.cleanup()
        self.poller = self.hook = None

    def compare_names(self, people: dict) -> dict:
        """Gleicht die DIVERA-Personen mit den eigenen ab und merkt sich, wer keinen Treffer hat."""
        by_name = {}
        for ucr, person in people.items():
            full = f"{person.get('firstname', '')} {person.get('lastname', '')}"
            by_name.setdefault(name_key(full), set()).add(str(ucr))
        missing = [p["name"] for p in self.db.rows("SELECT name FROM person WHERE active=1 ORDER BY name")
                   if name_key(p["name"]) not in by_name]
        self.db.set("divera_unmatched", "\n".join(missing))
        self.db.set("divera_checked", str(time.time()))
        return by_name

    async def refresh_names(self):
        """Abgleich ohne Alarm. Liefert (Personen in DIVERA, eigene ohne Treffer)."""
        if not self.cfg["accesskey"]:
            raise ValueError("Es ist kein DIVERA-Accesskey eingetragen.")
        try:
            cluster = (await self.fetch("pull/all"))["data"]["cluster"]
            people = cluster["consumer"]
            self.remember_statuses(cluster.get("status") or {})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            raise ValueError("DIVERA-Abgleich fehlgeschlagen: " + self.redact(e)) from None
        self.compare_names(people)
        return len(people), len([n for n in (self.db.get("divera_unmatched") or "").split("\n") if n])

    def remember_statuses(self, statuses: dict):
        """Merkt sich die bei Alarmen wählbaren Status für die Zuordnung in den Einstellungen."""
        chosen = [s for s in statuses.values() if isinstance(s, dict) and s.get("name") and s.get("show_on_alarm")]
        chosen = chosen or [s for s in statuses.values() if isinstance(s, dict) and s.get("name")]
        if chosen:
            chosen.sort(key=lambda s: s.get("sorting") or 0)
            self.db.set("divera_statuses", json.dumps([s["name"] for s in chosen], ensure_ascii=False))

    async def update_answers(self, alarm_id: int):
        """Trägt nach den Anrufen die aktuellen DIVERA-Antworten ein. Telefonantworten haben Vorrang."""
        row = self.db.row("SELECT divera_ref FROM alarm WHERE id=?", alarm_id)
        if not row or not row["divera_ref"] or not self.cfg["accesskey"]:
            return
        answers = Answers(self, row["divera_ref"], max_age=600)  # nur eine Abfrage für alle
        for person in self.db.rows("SELECT id, name, status, note FROM recipient WHERE alarm_id=? AND status NOT IN "
                                   "('zugesagt','abgesagt','abgemeldet','uebersprungen')", alarm_id):
            answer = await answers(person["name"])
            if answer and (person["status"], person["note"]) != ("divera_antwort", answer):
                self.db.set_recipient(person["id"], "divera_antwort", note=answer)

    def secret(self) -> str:
        if not self.db.get("divera_secret"):
            import secrets
            self.db.set("divera_secret", secrets.token_urlsafe(32))
        return self.db.get("divera_secret")

    def groups_for(self, alarm: dict) -> list:
        ids = [str(i) for i in alarm.get("group") or []]
        found = [r["number"] for i in ids
                 for r in self.db.rows("SELECT number FROM grp WHERE divera_id=?", i)]
        return found or [str(g) for g in self.cfg["default_groups"]]

    def server_time(self, date_header):
        """Zeit laut DIVERA, damit eine falsch gehende PC-Uhr keine Alarme verwirft."""
        try:
            offset = email.utils.parsedate_to_datetime(date_header).timestamp() - time.time()
        except (TypeError, ValueError):
            return
        if abs(offset) > 120 and abs(self.clock_offset) <= 120:
            log.warning("Die Uhr dieses PCs weicht um %d Sekunden von DIVERA ab", -offset)
        self.clock_offset = offset

    def handle(self, alarm: dict):
        """Löst für einen DIVERA-Alarm höchstens einmal aus. Liefert die Alarm-ID oder None."""
        if alarm.get("closed") or alarm.get("deleted"):
            return None
        now = time.time()
        if alarm.get("id"):
            key = f"id:{alarm['id']}"
        else:  # Webhook ohne ID: gleicher Inhalt innerhalb von 2 Minuten zählt nur einmal
            key = f"text:{int(now // 120)}:" + hashlib.sha256(spoken_text(alarm).encode()).hexdigest()
        if self.db.row("SELECT 1 FROM divera_seen WHERE key=?", key):
            return None
        self.db.run("INSERT INTO divera_seen VALUES(?,?)", key, now)
        self.db.set("divera_last_groups", ", ".join(str(i) for i in alarm.get("group") or []) or "keine")
        created = alarm.get("ts_create")
        if created and now + self.clock_offset - float(created) > self.cfg["max_age"]:
            self.notice = (f"{time.strftime('%d.%m. %H:%M')}: Alarm '{alarm.get('title', '')}' war zu alt und "
                           "wurde nicht ausgelöst. Uhrzeit dieses PCs prüfen.")
            log.warning(self.notice)
            return None
        delay, answered = 0, None
        if self.cfg["only_unanswered"] and self.cfg["accesskey"] and alarm.get("id"):
            delay, answered = self.cfg["wait_minutes"] * 60, Answers(self, alarm["id"])
        try:
            alarm_id = self.engine.trigger(self.groups_for(alarm), "DIVERA", text=spoken_text(alarm),
                                           delay=delay, answered=answered, divera_ref=alarm.get("id") or "")
        except ValueError as e:
            self.notice = (f"{time.strftime('%d.%m. %H:%M')}: Alarm '{alarm.get('title', '')}' nicht ausgelöst: {e}")
            log.error(self.notice)
            return None
        self.notice = ""
        return alarm_id

    def redact(self, error) -> str:
        """Fehlermeldungen können die URL samt Accesskey enthalten."""
        text = f"{type(error).__name__}: {error}"
        return text.replace(self.cfg["accesskey"], "***") if self.cfg["accesskey"] else text

    async def fetch(self, path: str):
        base = self.cfg["url"].rsplit("/", 1)[0]
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(f"{base}/{path}", params={"accesskey": self.cfg["accesskey"]}) as r:
                if r.status != 200:
                    raise ValueError(f"HTTP {r.status}")
                return await r.json(content_type=None)

    def process_poll(self, payload):
        alarms = alarm_list(payload)
        if not self.db.get("divera_initialised"):
            # Erste Abfrage: Bestand nur merken, nichts nachträglich alarmieren.
            for a in alarms:
                self.db.run("INSERT OR IGNORE INTO divera_seen VALUES(?,?)", f"id:{a['id']}", time.time())
            self.db.set("divera_initialised", "1")
            return
        for a in sorted(alarms, key=lambda a: a.get("ts_create") or 0):
            self.handle(a)

    async def poll(self):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            while True:
                delay = self.cfg["poll_seconds"]
                try:
                    async with session.get(self.cfg["url"], params={"accesskey": self.cfg["accesskey"]}) as r:
                        if r.status != 200:
                            raise ValueError(f"HTTP {r.status}")
                        self.server_time(r.headers.get("Date"))
                        self.process_poll(await r.json(content_type=None))
                    self.last_poll, self.error = time.time(), ""
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.error = self.redact(e)
                    log.error("Abfrage fehlgeschlagen: %s", self.error)
                    delay = max(delay, 30)
                await asyncio.sleep(delay)

    def webhook_app(self):
        """Eigene kleine Anwendung: nur sie darf aus dem Internet erreichbar gemacht werden."""
        app = web.Application(client_max_size=256 * 1024)
        app.router.add_post("/divera/{secret}", self.webhook)
        return app

    async def webhook(self, request):
        if not hmac.compare_digest(request.match_info["secret"].encode(), self.secret().encode()):
            raise web.HTTPNotFound()
        try:
            alarm = await request.json()
            if not isinstance(alarm, dict) or not (alarm.get("title") or alarm.get("text")):
                raise ValueError
        except ValueError:
            return web.json_response({"error": "Alarm-JSON mit title oder text erwartet"}, status=400)
        return web.json_response({"alarm": self.handle(alarm)})
