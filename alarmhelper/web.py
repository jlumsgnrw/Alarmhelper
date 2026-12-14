"""Weboberfläche, WebAPI und Auslieferung der Audiodateien an Asterisk."""
import asyncio
import hmac
import ipaddress
import json
import logging
import re
import secrets
import time
from html import escape as e
from urllib.parse import urlsplit

from aiohttp import web

from . import config, settings, telephony
from .mail import LABELS

SESSION_SECONDS = 8 * 3600
STATUS_ALARM = {"laeuft": "läuft", "abgeschlossen": "abgeschlossen", "abgebrochen": "abgebrochen",
                "unterbrochen": "unterbrochen", "fehler": "Fehler"}

CSS = """
body{font:16px system-ui,sans-serif;margin:0;background:#f4f4f5;color:#18181b}
nav{background:#991b1b;padding:.6rem 1rem;display:flex;gap:1rem;align-items:center;flex-wrap:wrap}
nav a,nav button{color:#fff;text-decoration:none;font-weight:600;background:none;border:0;padding:0;cursor:pointer;font:inherit}
nav form{margin-left:auto}
main{max-width:60rem;margin:1rem auto;padding:0 1rem}
section{background:#fff;border-radius:.5rem;padding:1rem;margin-bottom:1rem;box-shadow:0 1px 3px #0002}
table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:.35rem;border-bottom:1px solid #e4e4e7;vertical-align:top}
input,textarea,button,select{font:inherit;padding:.4rem;margin:.15rem 0;box-sizing:border-box}
textarea{width:100%}button{cursor:pointer}input.wide{width:100%}
.big{background:#b91c1c;color:#fff;border:0;border-radius:.4rem;padding:.6rem 1.4rem;font-weight:700}
.banner{background:#fef08a;padding:.5rem 1rem}.error{background:#fecaca;padding:.5rem 1rem;border-radius:.4rem}
.zugesagt{background:#dcfce7}.divera_antwort{background:#dbeafe}.abgesagt,.nicht_erreicht,.abgemeldet{background:#fee2e2}
tr.optout td{background:#fecaca}
label{display:inline-block;margin-right:.8rem}
.pick{columns:16rem;max-height:24rem;overflow:auto}.pick label{display:block}
.badge{display:inline-block;padding:.2rem .8rem;border-radius:1rem;font-weight:700;background:#e4e4e7}
.badge.laeuft{background:#fde68a}.badge.abgeschlossen{background:#bbf7d0}.badge.abgebrochen,.badge.unterbrochen,.badge.fehler{background:#fecaca}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(8.5rem,1fr));gap:.6rem;margin:.8rem 0}
.tile{border-radius:.5rem;padding:.6rem .8rem;background:#f4f4f5;border-left:.35rem solid #a1a1aa}
.tile b{display:block;font-size:2.2rem;line-height:1.1}.tile.zero b{color:#a1a1aa}
.tile.yes{border-color:#16a34a;background:#f0fdf4}.tile.no{border-color:#dc2626;background:#fef2f2}
.tile.divera{border-color:#2563eb;background:#eff6ff}.tile.open{border-color:#d97706;background:#fffbeb}
.tile.lost{border-color:#7f1d1d;background:#fef2f2}
"""

# Gilt für alle Seiten: Rückfragen als Pop-up und nach dem Absenden an derselben Stelle bleiben.
SCRIPT = """<script>
const saved=JSON.parse(sessionStorage.getItem('scroll')||'null'); sessionStorage.removeItem('scroll');
if(saved&&saved.p===location.pathname){history.scrollRestoration='manual'; scrollTo(0,saved.y);}
document.addEventListener('submit',ev=>{
 const q=ev.target.dataset.confirm;
 if(q&&!confirm(q)){ev.preventDefault();return;}
 sessionStorage.setItem('scroll',JSON.stringify({p:location.pathname,y:scrollY}));
});
</script>"""

ALARM_SCRIPT = """<script>
const L=%s, S=%s;
const answer=x=>x.status==='divera_antwort'?'DIVERA: '+(x.note||'geantwortet'):(L[x.status]||x.status);
async function load(){
 const r=await fetch('%s'); if(!r.ok||r.redirected)return;
 const a=await r.json(), p=a.recipients||[], n=s=>p.filter(x=>x.status===s).length;
 const sum=document.getElementById('sum');
 if(!a.id){sum.textContent='Noch kein Alarm.';return;}
 document.getElementById('head').textContent=new Date(a.created*1000).toLocaleString('de-DE')+' · '+a.source+' · '+a.groups;
 document.getElementById('text').textContent=a.text||'Sprachaufnahme vom Anrufer';
 const make=(tag,cls,content)=>{const el=document.createElement(tag); el.className=cls; if(content!==undefined)el.textContent=content; return el;};
 const done=['zugesagt','abgesagt','divera_antwort','nicht_erreicht','uebersprungen','abgebrochen','abgemeldet'];
 const tiles=make('div','tiles');
 for(const [cls,label,value,optional] of [
   ['yes','kommen',n('zugesagt')], ['no','kommen nicht',n('abgesagt')],
   ['open','noch offen',a.status==='laeuft'?p.filter(x=>!done.includes(x.status)).length:0,a.status!=='laeuft'],
   ['divera','in DIVERA geantwortet',n('divera_antwort')], ['lost','nicht erreicht',n('nicht_erreicht')],
   ['lost','abgemeldet',n('abgemeldet'),true], ['','abgebrochen',n('abgebrochen'),true], ['','übersprungen (Testbetrieb)',n('uebersprungen'),true],
   ['','gesamt',p.length]]){
  if(optional&&!value)continue;
  const t=make('div','tile '+cls+(value?'':' zero')); t.append(make('b','',value),make('span','',label)); tiles.append(t);}
 sum.replaceChildren(make('span','badge '+a.status,S[a.status]||a.status),tiles);
 const b=document.getElementById('rows'); b.replaceChildren();
 for(const x of p){const tr=b.insertRow(); tr.className=x.status;
  const cells=[x.name]; if(x.number!==undefined)cells.push(x.number);
  cells.push(answer(x),x.attempts,new Date(x.updated*1000).toLocaleTimeString('de-DE'));
  for(const v of cells) tr.insertCell().textContent=v;}
 const c=document.getElementById('cancel'); if(c)c.hidden=a.status!=='laeuft';
}
setInterval(load,2000); load();
</script>"""


def when(ts):
    return time.strftime("%d.%m. %H:%M:%S", time.localtime(ts)) if ts else ""


def script_json(value) -> str:
    """JSON, das gefahrlos in <script> stehen kann."""
    return json.dumps(value).replace("<", "\\u003c")


def is_local(remote) -> bool:
    try:
        ip = ipaddress.ip_address(remote)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


class Web:
    def __init__(self, engine, divera=None, server=None, menu=None):
        self.engine, self.db, self.cfg = engine, engine.db, engine.cfg
        self.divera = divera
        self.server = server
        self.menu = menu
        self.tasks = set()
        self.sessions = {}  # Cookie -> {"expires", "csrf", "flash"}
        self.failed_logins = 0
        self.hashing = asyncio.Semaphore(2)

    def app(self):
        app = web.Application(middlewares=[self.guard], client_max_size=1024 * 1024)
        r = app.router
        r.add_get("/media/{name}", self.media)
        r.add_post("/api/alarm", self.api_trigger)
        r.add_get("/api/alarm/{id:\\d+}", self.api_status)
        r.add_post("/api/alarm/{id:\\d+}/cancel", self.api_cancel)
        r.add_get("/status", self.public_page)
        r.add_get("/status/data", self.public_data)
        r.add_get("/login", self.login_page)
        r.add_post("/login", self.login)
        r.add_post("/logout", self.logout)
        r.add_get("/", self.home)
        r.add_post("/trigger", self.trigger)
        r.add_post("/alarms/delete", self.delete_alarms)
        r.add_get("/alarm/{id:\\d+}", self.alarm_page)
        r.add_get("/alarm/{id:\\d+}/data", self.api_status)
        r.add_post("/alarm/{id:\\d+}/cancel", self.cancel)
        r.add_get("/people", self.people)
        r.add_get("/people/{id:\\d+}", self.people)
        r.add_post("/people", self.save_person)
        r.add_post("/people/delete", self.delete_person)
        r.add_post("/people/reactivate", self.reactivate_person)
        r.add_post("/people/import", self.import_people)
        r.add_get("/groups", self.groups)
        r.add_post("/groups", self.save_group)
        r.add_post("/groups/delete", self.delete_group)
        r.add_get("/groups/{id:\\d+}", self.group_page)
        r.add_post("/groups/{id:\\d+}/add", self.group_add)
        r.add_post("/groups/{id:\\d+}/remove", self.group_remove)
        r.add_get("/settings", self.settings_page)
        r.add_post("/settings/password", self.change_password)
        r.add_post("/settings/web", self.save_web)
        r.add_post("/settings/pbx", self.save_pbx)
        r.add_post("/settings/token", self.new_token)
        r.add_post("/settings/{section}", self.save_settings)
        return app

    # --- Zugriffsschutz und Seitengerüst ---
    @web.middleware
    async def guard(self, request, handler):
        if not is_local(request.remote):
            raise web.HTTPForbidden(text="Nur aus dem lokalen Netz erreichbar.")
        path = request.path
        if path.startswith("/media/"):
            return await handler(request)
        if path.startswith("/api/"):
            given = request.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {self.db.api_token()}".encode()):
                return web.json_response({"error": "Token fehlt oder ist falsch"}, status=401)
            return await handler(request)
        session = self.sessions.get(request.cookies.get("session", ""))
        if session and session["expires"] < time.time():
            session = None
        request["session"] = session
        request["csrf"] = session["csrf"] if session else ""
        if path == "/login":
            return await handler(request)
        public = path in ("/status", "/status/data") and request.method == "GET" and self.cfg["web"]["public_status"]
        if not session and not public:
            raise web.HTTPFound("/login")
        if request.method == "POST":
            form = await request.post()
            if not hmac.compare_digest(str(form.get("csrf", "")).encode(), session["csrf"].encode()):
                raise web.HTTPForbidden(text="Seite bitte neu laden.")
        try:
            response = await handler(request)
        except ValueError as err:
            if request.method != "POST":
                raise web.HTTPBadRequest(text=str(err)) from None
            response = self.back(request, "Nicht gespeichert: " + str(err))
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    def back(self, request, message="", target=None):
        """Zurück zur vorherigen Seite; die Meldung erscheint dort als Pop-up."""
        if message and request.get("session"):
            request["session"]["flash"] = message
        if not target:
            referer = urlsplit(request.headers.get("Referer", ""))
            target = referer.path if referer.netloc == request.host and referer.path.startswith("/") else "/"
        return web.Response(status=302, headers={"Location": target})

    def page(self, request, title, body, status=200, popup=""):
        session = request.get("session")
        nav = ""
        if session:
            nav = ("<nav><a href=/>Alarme</a><a href=/people>Personen</a><a href=/groups>Gruppen</a>"
                   "<a href=/status>Letzter Alarm</a><a href=/settings>Einstellungen</a>"
                   f"{self.form(request, '/logout', '<button>Abmelden</button>')}</nav>")
            popup = popup or session.pop("flash", "")
        banner = f"<div class=banner>{e(self.engine.telephony.status())}"
        if self.engine.test_only:
            banner += " &middot; TESTBETRIEB: nur Testnummern werden angerufen"
        if session and self.divera and self.divera.notice:
            banner += f"<br><b>DIVERA {e(self.divera.notice)}</b>"
        alert = f"<script>setTimeout(()=>alert({script_json(popup)}),50)</script>" if popup else ""
        html = (f"<!doctype html><html lang=de><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                f"<title>{e(title)} - Alarmhelper</title><style>{CSS}</style>{nav}{banner}</div>"
                f"<main><h1>{e(title)}</h1>{body}</main>{SCRIPT}{alert}</html>")
        return web.Response(text=html, content_type="text/html", status=status)

    def form(self, request, action, inner, confirm="", extra=""):
        ask = f"data-confirm='{e(confirm)}'" if confirm else ""
        return (f"<form method=post action='{action}' {ask} {extra}>"
                f"<input type=hidden name=csrf value='{request.get('csrf', '')}'>{inner}</form>")

    # --- Anmeldung ---
    def _login_form(self, request, message=""):
        setup = not self.db.get("password")
        if setup and request.remote not in ("127.0.0.1", "::1"):
            return self.page(request, "Einrichtung", "<p>Das Passwort bitte direkt am Alarmhelper-PC festlegen.</p>", 403)
        hint = "<p>Erster Start: Lege das Admin-Passwort fest (mindestens 8 Zeichen).</p>" if setup else ""
        link = "<p><a href=/status>Letzten Alarm ohne Anmeldung ansehen</a></p>" if self.cfg["web"]["public_status"] else ""
        return self.page(request, "Passwort festlegen" if setup else "Anmelden", (
            f"<section>{hint}<form method=post><input type=password name=password required autofocus "
            f"placeholder=Passwort> <button>Weiter</button></form>{link}</section>"), popup=message)

    async def login_page(self, request):
        return self._login_form(request)

    async def login(self, request):
        origin = request.headers.get("Origin")
        if origin and origin.split("//")[-1] != request.host:
            raise web.HTTPForbidden()
        password = str((await request.post()).get("password", ""))
        if not self.db.get("password"):
            if request.remote not in ("127.0.0.1", "::1"):
                raise web.HTTPForbidden()
            try:
                self.db.set_password(password)
            except ValueError as err:
                return self._login_form(request, str(err))
        elif not await self._password_ok(password):
            self.failed_logins += 1
            await asyncio.sleep(min(self.failed_logins, 10))  # bremst Durchprobieren
            return self._login_form(request, "Falsches Passwort.")
        self.failed_logins = 0
        cookie = secrets.token_urlsafe(32)
        self.sessions = {k: v for k, v in self.sessions.items() if v["expires"] > time.time()}
        self.sessions[cookie] = {"expires": time.time() + SESSION_SECONDS, "csrf": secrets.token_urlsafe(16)}
        response = web.Response(status=302, headers={"Location": "/"})
        response.set_cookie("session", cookie, httponly=True, samesite="Strict", max_age=SESSION_SECONDS)
        return response

    async def _password_ok(self, password):
        stored = self.db.get("password")
        async with self.hashing:  # viele gleichzeitige Versuche dürfen die Alarmierung nicht bremsen
            return await asyncio.to_thread(self.db.verify_password, stored, password)

    async def logout(self, request):
        self.sessions.pop(request.cookies.get("session", ""), None)
        raise web.HTTPFound("/login")

    # --- Alarme ---
    async def home(self, request):
        groups = self.db.rows("SELECT * FROM grp ORDER BY CAST(number AS INTEGER)")
        boxes = "".join(f"<label><input type=checkbox name=group value='{g['number']}'> "
                        f"{e(g['number'])} {e(g['name'])}</label>" for g in groups)
        boxes = boxes or "<p>Lege zuerst unter Gruppen und Personen Einträge an.</p>"
        trigger = self.form(request, "/trigger", (
            f"<div>{boxes}</div><textarea name=text rows=3 maxlength=1000 required "
            "placeholder='Alarmtext, wird vorgelesen'></textarea><button class=big>Alarm auslösen</button>"),
            "Alarm jetzt auslösen?")
        rows = "".join(
            f"<tr><td><a href=/alarm/{a['id']}>Alarm {a['id']}</a><td>{when(a['created'])}<td>{e(a['source'])}"
            f"<td>{e(a['groups'])}<td>{STATUS_ALARM.get(a['status'], a['status'])}<td>{a['yes']} / {a['total']}"
            for a in self.db.rows(
                "SELECT a.*, COUNT(r.id) total, COALESCE(SUM(r.status='zugesagt'),0) yes FROM alarm a "
                "LEFT JOIN recipient r ON r.alarm_id=a.id GROUP BY a.id ORDER BY a.id DESC LIMIT 50"))
        delete = self.form(request, "/alarms/delete", "<button>Abgeschlossene und abgebrochene Alarme löschen</button>",
                           "Alle nicht mehr laufenden Alarme endgültig löschen?")
        return self.page(request, "Alarme", f"<section>{trigger}</section><section><table>"
                         f"<tr><th>Alarm<th>Zeit<th>Auslöser<th>Gruppen<th>Status<th>Zusagen{rows}</table>{delete}</section>")

    async def trigger(self, request):
        form = await request.post()
        alarm_id = self.engine.trigger(form.getall("group", []), "Weboberfläche", text=str(form.get("text", "")))
        raise web.HTTPFound(f"/alarm/{alarm_id}")

    async def delete_alarms(self, request):
        count = await self.engine.delete_finished()
        return self.back(request, f"{count} Alarme gelöscht.", "/")

    def _alarm_view(self, request, title, url, numbers, extra=""):
        head = "<th>Nummer" if numbers else ""
        body = (f"<section><p id=head></p><p id=text></p><div id=sum></div>{extra}</section>"
                f"<section><table><thead><tr><th>Name{head}<th>Rückmeldung<th>Versuche<th>Stand</thead>"
                "<tbody id=rows></tbody></table></section>"
                + ALARM_SCRIPT % (script_json(LABELS), script_json(STATUS_ALARM), url))
        return self.page(request, title, body)

    async def alarm_page(self, request):
        alarm_id = int(request.match_info["id"])
        if not self.db.row("SELECT 1 FROM alarm WHERE id=?", alarm_id):
            raise web.HTTPNotFound()
        cancel = self.form(request, f"/alarm/{alarm_id}/cancel", "<button>Alarmierung abbrechen</button>",
                           "Wirklich abbrechen?", "id=cancel hidden")
        return self._alarm_view(request, f"Alarm {alarm_id}", f"/alarm/{alarm_id}/data", True, cancel)

    async def public_page(self, request):
        login = "" if request.get("session") else "<p><a href=/login>Anmelden</a></p>"
        return self._alarm_view(request, "Letzter Alarm", "/status/data", False, login)

    async def public_data(self, request):
        """Letzter Alarm ohne Anmeldung: bewusst ohne Rufnummern und ohne Aufnahme."""
        row = self.db.row("SELECT id FROM alarm ORDER BY id DESC LIMIT 1")
        if not row:
            return web.json_response({})
        view = self.db.alarm_view(row["id"])
        public = {k: view[k] for k in ("id", "created", "source", "groups", "text", "status")}
        public["recipients"] = [{k: r[k] for k in ("name", "status", "attempts", "updated", "note")}
                                for r in view["recipients"]]
        return web.json_response(public)

    async def cancel(self, request):
        self.engine.cancel(int(request.match_info["id"]))
        raise web.HTTPFound(f"/alarm/{request.match_info['id']}")

    # --- Personen und Gruppen ---
    async def people(self, request):
        pid = request.match_info.get("id")
        person = self.db.row("SELECT * FROM person WHERE id=?", pid) if pid else None
        mine = {m["group_id"] for m in self.db.rows("SELECT group_id FROM member WHERE person_id=?", pid)} if person else set()
        boxes = "".join(
            f"<label><input type=checkbox name=group value={g['id']} {'checked' if g['id'] in mine else ''}> "
            f"{e(g['name'])}</label>" for g in self.db.rows("SELECT * FROM grp ORDER BY name"))
        active = "checked" if not person or person["active"] else ""
        test = "checked" if person and person["is_test"] else ""
        edit = self.form(request, "/people", (
            f"<input type=hidden name=id value='{person['id'] if person else ''}'>"
            f"<input name=name placeholder=Name required value='{e(person['name']) if person else ''}'> "
            f"<input name=number placeholder=Rufnummer required value='{e(person['number']) if person else ''}'>"
            f"<div>{boxes}</div><label><input type=checkbox name=active {active}> aktiv</label>"
            f"<label><input type=checkbox name=test {test}> Testnummer</label><button>Speichern</button>"))
        rows = ""
        for p in self.db.rows("SELECT p.*, group_concat(g.name, ', ') gs FROM person p LEFT JOIN member m ON "
                              "m.person_id=p.id LEFT JOIN grp g ON g.id=m.group_id GROUP BY p.id ORDER BY p.name"):
            delete = self.form(request, "/people/delete", f"<input type=hidden name=id value={p['id']}>"
                               "<button>Löschen</button>", f"{p['name']} löschen?")
            flags = ("" if p["active"] else " (inaktiv)") + (" (Test)" if p["is_test"] else "")
            mark = ""
            if p["opted_out"] and not p["active"]:
                mark, flags = " class=optout", f" (abgemeldet am {e(p['opted_out'])})"
                delete = self._reactivate_form(request, p["id"]) + delete
            rows += (f"<tr{mark}><td><a href=/people/{p['id']}>{e(p['name'])}</a>{flags}<td>{e(p['number'])}"
                     f"<td>{e(p['gs'] or '')}<td>{delete}")
        choice = "".join(f"<option value={g['id']}>{e(g['number'])} {e(g['name'])}</option>"
                         for g in self.db.rows("SELECT * FROM grp ORDER BY CAST(number AS INTEGER)"))
        csv_form = self.form(request, "/people/import", (
            "<p>Export des DRK-Servers oder eigene Datei mit Kopfzeile <code>name;nummer;gruppen;test</code>.</p>"
            "<p><label>CSV-Datei <input type=file name=file accept='.csv,.txt'></label></p>"
            "<textarea name=csv rows=4 placeholder='oder Inhalt hier einfügen'></textarea>"
            f"<p><label>Alle zusätzlich in Gruppe <select name=group><option value=''>keine</option>{choice}</select>"
            "</label></p><p>Vorhandene Personen werden aktualisiert, Gruppen und Testhäkchen bleiben erhalten.</p>"
            "<button>Importieren</button>"), extra="enctype=multipart/form-data")
        gone = self.db.rows("SELECT * FROM person WHERE active=0 AND opted_out!='' ORDER BY name")
        opted = "".join(f"<tr class=optout><td>{e(p['name'])}<td>{e(p['number'])}<td>{e(p['opted_out'])}"
                        f"<td>{self._reactivate_form(request, p['id'])}" for p in gone)
        if opted:
            opted = (f"<section><h2>Per Telefon abgemeldet ({len(gone)})</h2><table>"
                     f"<tr><th>Name<th>Nummer<th>Abgemeldet am<th>{opted}</table></section>")
        return self.page(request, "Personen", f"{opted}<section><h2>{'Bearbeiten' if person else 'Neue Person'}</h2>{edit}"
                         f"</section><section><table><tr><th>Name<th>Nummer<th>Gruppen<th>{rows}</table></section>"
                         f"<section><h2>Import</h2>{csv_form}</section>")

    def _reactivate_form(self, request, person_id):
        return self.form(request, "/people/reactivate",
                         f"<input type=hidden name=id value={person_id}><button>Wieder aktivieren</button>")

    async def reactivate_person(self, request):
        self.db.reactivate(int((await request.post())["id"]))
        return self.back(request, "Wieder aktiviert.", "/people")

    async def save_person(self, request):
        f = await request.post()
        self.db.save_person(str(f.get("name", "")), str(f.get("number", "")),
                            [int(g) for g in f.getall("group", [])], "active" in f, "test" in f,
                            int(f["id"]) if f.get("id") else None)
        return self.back(request, "Gespeichert.", "/people")

    async def delete_person(self, request):
        self.db.run("DELETE FROM person WHERE id=?", int((await request.post())["id"]))
        return self.back(request, target="/people")

    async def import_people(self, request):
        f = await request.post()
        upload = f.get("file")
        if hasattr(upload, "file"):
            data = upload.file.read()
            try:
                content = data.decode("utf-8-sig")
            except UnicodeDecodeError:  # Excel und der DRK-Server liefern Windows-1252
                content = data.decode("cp1252", errors="replace")
        else:
            content = str(f.get("csv", ""))
        group = str(f.get("group", ""))
        new, updated, notes = self.db.import_csv(content, [int(group)] if group else [])
        more = f"\n... und {len(notes) - 15} weitere Hinweise" if len(notes) > 15 else ""
        return self.back(request, "\n".join([f"{new} neu, {updated} aktualisiert.", *notes[:15]]) + more, "/people")

    async def groups(self, request):
        def fields(g=None):
            return (f"<input type=hidden name=id value='{g['id'] if g else ''}'>"
                    f"<input name=number size=5 placeholder=Nr required pattern='\\d{{1,4}}' value='{e(g['number']) if g else ''}'> "
                    f"<input name=name placeholder=Gruppenname required value='{e(g['name']) if g else ''}'> "
                    f"<input name=divera size=12 placeholder='DIVERA-ID' pattern='\\d*' value='{e(g['divera_id']) if g else ''}'> "
                    "<button>Speichern</button>")
        rows = ""
        for g in self.db.rows("SELECT g.*, COUNT(m.person_id) n FROM grp g LEFT JOIN member m ON m.group_id=g.id "
                              "GROUP BY g.id ORDER BY CAST(g.number AS INTEGER)"):
            delete = self.form(request, "/groups/delete", f"<input type=hidden name=id value={g['id']}>"
                               "<button>Löschen</button>", f"Gruppe {g['name']} löschen? Die Personen bleiben erhalten.")
            rows += (f"<tr><td>{self.form(request, '/groups', fields(g))}"
                     f"<td><a href=/groups/{g['id']}>Mitglieder ({g['n']})</a><td>{delete}")
        return self.page(request, "Gruppen", f"<section><h2>Neue Gruppe</h2>{self.form(request, '/groups', fields())}"
                         "<p>Die Nummer tippt ein Anrufer am Telefon ein. Mit der Stern-Taste liest das Telefon alle Gruppen vor.</p></section>"
                         f"<section><table>{rows}</table></section>")

    async def save_group(self, request):
        f = await request.post()
        self.db.save_group(str(f.get("number", "")), str(f.get("name", "")), int(f["id"]) if f.get("id") else None,
                           str(f.get("divera", "")))
        return self.back(request, "Gespeichert.", "/groups")

    async def delete_group(self, request):
        self.db.run("DELETE FROM grp WHERE id=?", int((await request.post())["id"]))
        return self.back(request, target="/groups")

    def _group(self, request):
        group = self.db.row("SELECT * FROM grp WHERE id=?", int(request.match_info["id"]))
        if not group:
            raise web.HTTPNotFound()
        return group

    async def group_page(self, request):
        g = self._group(request)
        inside, outside = [], []
        for p in self.db.rows("SELECT p.*, m.group_id IS NOT NULL member FROM person p LEFT JOIN member m "
                              "ON m.person_id=p.id AND m.group_id=? ORDER BY p.name", g["id"]):
            (inside if p["member"] else outside).append(p)
        rows = "".join(
            f"<tr{' class=optout' if p['opted_out'] and not p['active'] else ''}>"
            f"<td>{e(p['name'])}{' (abgemeldet)' if p['opted_out'] and not p['active'] else ''}<td>{e(p['number'])}<td>"
            + self.form(request, f"/groups/{g['id']}/remove",
                        f"<input type=hidden name=person value={p['id']}><button>Entfernen</button>")
            for p in inside)
        boxes = "".join(f"<label data-name='{e(p['name'].casefold())}'><input type=checkbox name=person "
                        f"value={p['id']}> {e(p['name'])}</label>" for p in outside)
        add = self.form(request, f"/groups/{g['id']}/add", (
            "<input class=wide id=filter placeholder='Name suchen' autocomplete=off>"
            f"<div class=pick>{boxes}</div><button>Ausgewählte hinzufügen</button>"))
        script = """<script>
const filter=document.getElementById('filter');
filter.addEventListener('input',()=>{for(const l of document.querySelectorAll('.pick label'))
 l.style.display=l.dataset.name.includes(filter.value.toLowerCase())?'':'none';});
filter.addEventListener('keydown',ev=>{if(ev.key==='Enter')ev.preventDefault();});
</script>"""
        return self.page(request, f"Gruppe {g['number']} {g['name']}", (
            f"<p><a href=/groups>Alle Gruppen</a></p><section><h2>Mitglieder ({len(inside)})</h2>"
            f"<table>{rows}</table></section><section><h2>Hinzufügen</h2>{add}</section>{script}"))

    async def group_add(self, request):
        g = self._group(request)
        for pid in (await request.post()).getall("person", []):
            if self.db.row("SELECT 1 FROM person WHERE id=?", int(pid)):
                self.db.run("INSERT OR IGNORE INTO member VALUES(?,?)", int(pid), g["id"])
        return self.back(request, target=f"/groups/{g['id']}")

    async def group_remove(self, request):
        g = self._group(request)
        self.db.run("DELETE FROM member WHERE group_id=? AND person_id=?", g["id"],
                    int((await request.post())["person"]))
        return self.back(request, target=f"/groups/{g['id']}")

    # --- Einstellungen ---
    async def settings_page(self, request):
        password = self.form(request, "/settings/password", (
            "<input type=password name=old placeholder='Altes Passwort' required> "
            "<input type=password name=new placeholder='Neues Passwort' required minlength=8> <button>Ändern</button>"))
        token = self.form(request, "/settings/token", "<button>Neuen Token erzeugen</button>",
                          "Scripts mit dem alten Token funktionieren dann nicht mehr. Fortfahren?")
        sections = "".join(self._section_form(request, name) for name in settings.SECTIONS)
        return self.page(request, "Einstellungen", (
            f"{self._pbx_form(request)}{self._web_form(request)}{sections}"
            f"<section><h2>API-Token</h2><p><code>{e(self.db.api_token())}</code></p>{token}</section>"
            f"<section><h2>Passwort</h2>{password}</section>"
            f"<section><p>Gespeichert wird alles in <code>{e(str(self.cfg['data_dir'] / 'config.toml'))}</code>.</p></section>"))

    def _section_form(self, request, name):
        title, section, fields = settings.SECTIONS[name]
        cfg, inner = self.cfg[section], ""
        for key, label, kind, low, high in fields:
            value = cfg[key]
            if kind == "bool":
                inner += f"<p><label><input type=checkbox name={key} {'checked' if value else ''}> {e(label)}</label></p>"
            elif kind == "secret":
                hint = "gespeichert, leer lassen = unverändert" if value else "noch keines"
                clear = f" <label><input type=checkbox name={key}__clear> Gespeichertes löschen</label>" if value else ""
                inner += (f"<p><label>{e(label)}<br><input type=password name={key} size=40 autocomplete=new-password "
                          f"placeholder='{hint}'></label>{clear}</p>")
            elif kind == "int":
                inner += (f"<p><label>{e(label)}<br><input type=number name={key} min={low} max={high} required "
                          f"value='{int(value)}'></label></p>")
            else:
                text = ", ".join(str(v) for v in value) if isinstance(value, list) else str(value)
                inner += f"<p><label style=display:block>{e(label)}<br><input class=wide name={key} value='{e(text)}'></label></p>"
        info = self._divera_info() if name == "divera" else ""
        form = self.form(request, f"/settings/{name}", inner + "<button>Speichern</button>")
        return f"<section id={name}><h2>{e(title)}</h2>{info}{form}</section>"

    async def save_settings(self, request):
        name = request.match_info["section"]
        if name not in settings.SECTIONS:
            raise web.HTTPNotFound()
        _, section, _ = settings.SECTIONS[name]
        values = settings.parse(name, await request.post(), self.db)
        config.save_section(self.cfg["data_dir"], section, values)
        self.cfg[section].update(values)  # dasselbe Objekt, das alle Teile des Programms benutzen
        await self._apply(section)
        return self.back(request, "Gespeichert.", "/settings")

    async def _apply(self, section):
        if section == "telephony":
            self.engine.apply_limits()
        elif section == "tts":
            self.engine.audio.voice, self.engine.audio.timeout = self.cfg["tts"]["voice"], self.cfg["tts"]["timeout"]
        if section in ("tts", "prompts"):
            self._background(self.engine.audio.prepare())
        if section == "divera" and self.divera:
            await self.divera.start()
        if section == "retention":
            for handler in logging.getLogger().handlers:
                if hasattr(handler, "backupCount"):
                    handler.backupCount = self.cfg["retention"]["days"]

    def _background(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _pbx_form(self, request):
        ari, sip, tel = self.cfg["ari"], self.cfg["sip"], self.cfg["telephony"]

        def field(label, name, value, extra=""):
            return f"<p><label>{label}<br><input name={name} size=40 value='{e(str(value))}' {extra}></label></p>"

        def secret(label, name, value):
            hint = "gespeichert, leer lassen = unverändert" if value else "noch keines"
            return (f"<p><label>{label}<br><input type=password name={name} size=40 autocomplete=new-password "
                    f"placeholder='{hint}'></label></p>")

        options = "".join(f"<option value={v} {'selected' if tel['mode'] == v else ''}>{t}</option>" for v, t in
                          (("sim", "Simulation (keine Anrufe)"), ("ari", "Echtbetrieb über ARI (REST API)"),
                           ("sip", "Echtbetrieb über SIP-Nebenstelle (noch nicht mit echter Anlage erprobt)")))
        error = getattr(self.engine.telephony, "error", "")
        form = self.form(request, "/settings/pbx", (
            f"<p><label>Betriebsart<br><select name=mode id=mode>{options}</select></label></p>"
            f"<p><label><input type=checkbox name=test_only {'checked' if tel['test_only'] else ''}> "
            "Testbetrieb: nur Personen mit Häkchen Testnummer anrufen</label></p>"
            "<div id=ari>"
            + field("ARI-Adresse der FreePBX", "url", ari["url"])
            + field("ARI-Benutzer", "user", ari["user"])
            + secret("ARI-Passwort", "password", ari["password"])
            + field("Absenderkennung (optional)", "caller_id", ari["caller_id"])
            + field("Wählweg", "endpoint", ari["endpoint"])
            + "</div><div id=sip>"
            + field("SIP-Server (IP der FreePBX)", "sip_server", sip["server"])
            + field("SIP-Port", "sip_port", sip["port"])
            + field("Nebenstelle", "sip_user", sip["user"])
            + secret("Kennwort der Nebenstelle (Secret)", "sip_password", sip["password"])
            + field("Lokaler SIP-Port (UDP)", "sip_local_port", sip["local_port"])
            + field("Erster RTP-Port (UDP)", "sip_rtp_start", sip["rtp_start"])
            + "</div><button>Speichern und verbinden</button>"), "Einstellungen der Telefonanlage übernehmen?")
        script = """<script>
const mode=document.getElementById('mode');
const show=()=>{for(const id of ['ari','sip'])document.getElementById(id).hidden=
 id==='sip'?mode.value!=='sip':mode.value==='sip';};
mode.addEventListener('change',show); show();
</script>"""
        hint = f"<p class=error>Verbindungsfehler: {e(error)}</p>" if error else ""
        return (f"<section><h2>Telefonanlage</h2><p>{e(self.engine.telephony.status())}</p>{hint}{form}</section>"
                + script)

    async def save_pbx(self, request):
        f = await request.post()
        if self.engine.tasks or (self.menu and self.menu.active):
            raise ValueError("Gerade läuft ein Alarm oder ein Anruf. Bitte danach ändern.")
        mode = str(f.get("mode", ""))
        tel = {"mode": mode, "test_only": "test_only" in f}
        changes = {"telephony": tel}
        if mode == "sip":
            sip = config.check_sip(*(str(f.get("sip_" + k, "")) for k in
                                     ("server", "port", "user", "local_port", "rtp_start")))
            if f.get("sip_password"):
                sip["password"] = str(f["sip_password"])
            if not sip.get("password") and not self.cfg["sip"]["password"]:
                raise ValueError("Das Kennwort der Nebenstelle fehlt.")
            changes["sip"] = sip
        else:
            mode, url, user, endpoint, caller_id = config.check_pbx(
                *(str(f.get(k, "")) for k in ("mode", "url", "user", "endpoint", "caller_id")))
            config.check_reachable(mode, self.cfg["web"]["host"], self.cfg["web"]["public_url"])
            ari = {"url": url, "user": user, "endpoint": endpoint, "caller_id": caller_id}
            if f.get("password"):
                ari["password"] = str(f["password"])
            changes["ari"] = ari
        for section, values in changes.items():
            config.save_section(self.cfg["data_dir"], section, values)
            self.cfg[section].update(values)
        old, new = self.engine.telephony, telephony.create(self.cfg)
        new.on_incoming = self.menu.handle if self.menu else None
        self.engine.telephony = new
        await old.close()  # zuerst, damit SIP-Ports wieder frei sind
        await new.start()
        await asyncio.sleep(1.5)  # damit die Seite gleich den Verbindungsstatus zeigt
        return self.back(request, "Gespeichert. " + new.status(), "/settings")

    def _web_form(self, request):
        cfg = self.cfg["web"]
        hosts = {"127.0.0.1": "Nur dieser PC", "0.0.0.0": "Ganzes lokales Netz"}
        hosts.setdefault(cfg["host"], cfg["host"])
        options = "".join(f"<option value='{e(h)}' {'selected' if h == cfg['host'] else ''}>{e(label)}</option>"
                          for h, label in hosts.items())
        form = self.form(request, "/settings/web", (
            f"<p><label>Erreichbar für <select name=host>{options}</select></label>"
            f"<label>Port <input name=port type=number min=1 max=65535 required value='{int(cfg['port'])}'></label></p>"
            "<p><label>Adresse, unter der die FreePBX diesen PC erreicht<br>"
            f"<input name=public_url size=40 required value='{e(cfg['public_url'])}'></label></p>"
            "<input type=hidden name=public_status_shown value=1>"
            f"<p><label><input type=checkbox name=public_status {'checked' if cfg['public_status'] else ''}> "
            "Letzten Alarm ohne Anmeldung anzeigen (Alarmtext samt Adresse, Namen und Rückmeldungen, keine Nummern)</label></p>"
            "<button>Speichern und übernehmen</button>"),
            "Webserver jetzt umstellen? Bei \"Nur dieser PC\" ist die Seite von anderen Geräten nicht mehr erreichbar.")
        return f"<section><h2>Webserver</h2>{form}</section>"

    async def save_web(self, request):
        f = await request.post()
        old = dict(self.cfg["web"])
        host, port, url = config.check_web(str(f.get("host", "")), str(f.get("port", "")), str(f.get("public_url", "")))
        # Nur der Port geändert: in der FreePBX-Adresse mitziehen.
        if url == old["public_url"] and port != old["port"] and url.endswith(f":{old['port']}"):
            url = url.rsplit(":", 1)[0] + f":{port}"
        config.check_reachable(self.cfg["telephony"]["mode"], host, url)
        if self.server:
            self.server.check_free(host, port)
        values = {"host": host, "port": port, "public_url": url}
        if "public_status_shown" in f:
            values["public_status"] = "public_status" in f
        config.save_section(self.cfg["data_dir"], "web", values)
        self.cfg["web"].update(values)
        if hasattr(self.engine.telephony, "media_url"):
            self.engine.telephony.media_url = url
        if not self.server or (host, port) == (self.server.host, self.server.port):
            return self.back(request, "Gespeichert.", "/settings")
        name = "127.0.0.1" if host == "127.0.0.1" else request.host.rsplit(":", 1)[0]
        link = f"http://{name}:{port}/settings"
        self._background(self.server.move(host, port))
        go = f"<script>setTimeout(()=>{{location.href={script_json(link)}}},1500)</script>"
        return self.page(request, "Gespeichert", f"<section><p>Weiter unter <a href='{e(link)}'>{e(link)}</a></p></section>{go}",
                         popup=f"Gespeichert. Die Seite ist jetzt unter {link} erreichbar.")

    def _divera_info(self):
        if not self.divera:
            return ""
        cfg = self.cfg["divera"]
        lines = []
        if cfg["poll"]:
            lines.append(f"Letzte erfolgreiche Abfrage: {when(self.divera.last_poll) or 'noch keine'}")
        if cfg["webhook_port"]:
            lines.append(f"Webhook-Adresse: http://&lt;dein-PC&gt;:{int(cfg['webhook_port'])}/divera/{e(self.divera.secret())}")
        last = self.db.get("divera_last_groups")
        if last:
            lines.append(f"Gruppen-IDs des letzten DIVERA-Alarms: {e(last)}")
        if self.divera.notice:
            lines.append(f"<span class=error>{e(self.divera.notice)}</span>")
        if self.divera.error:
            lines.append(f"<span class=error>{e(self.divera.error)}</span>")
        info = "".join(f"<p>{x}</p>" for x in lines)
        missing = [n for n in (self.db.get("divera_unmatched") or "").split("\n") if n]
        if missing:
            info += (f"<details><summary>{len(missing)} Personen ohne passenden Namen in DIVERA "
                     "(werden immer angerufen)</summary><ul>" + "".join(f"<li>{e(n)}</li>" for n in missing)
                     + "</ul></details>")
        return info

    async def change_password(self, request):
        f = await request.post()
        if not await self._password_ok(str(f.get("old", ""))):
            raise ValueError("Das alte Passwort stimmt nicht.")
        self.db.set_password(str(f.get("new", "")))
        self.sessions.clear()
        raise web.HTTPFound("/login")

    async def new_token(self, request):
        self.db.set("api_token", secrets.token_urlsafe(32))
        return self.back(request, "Neuer Token erzeugt.", "/settings")

    # --- API und Medien ---
    async def api_trigger(self, request):
        try:
            data = await request.json()
            if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                raise ValueError("Erwartet: {\"groups\": [...], \"text\": \"...\"}")
            groups = data.get("groups")
            groups = groups if isinstance(groups, list) else [groups] if groups else []
            alarm_id = self.engine.trigger(groups, "API", text=data["text"])
        except ValueError as err:  # auch ungültiges JSON
            return web.json_response({"error": str(err)}, status=400)
        return web.json_response({"id": alarm_id}, status=201)

    async def api_status(self, request):
        view = self.db.alarm_view(int(request.match_info["id"]))
        if not view:
            return web.json_response({"error": "unbekannt"}, status=404)
        view.pop("recording")
        return web.json_response(view)

    async def api_cancel(self, request):
        return web.json_response({"cancelled": self.engine.cancel(int(request.match_info["id"]))})

    async def media(self, request):
        name = request.match_info["name"]
        if not re.fullmatch(r"(tts|sapi|ton)-[0-9a-f]+\.wav", name):
            raise web.HTTPNotFound()
        path = self.engine.audio.dir / name
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Type": "audio/wav"})
