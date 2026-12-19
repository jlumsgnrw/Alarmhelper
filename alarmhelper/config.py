"""Konfiguration aus <Datenordner>/config.toml."""
import ipaddress
import json
import os
import re
import tomllib
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
# Bewusst außerhalb von OneDrive: Datenbank und Audio sollen nicht synchronisiert werden.
DATA_DIR = Path(os.environ.get("ALARMHELPER_DATA") or Path.home() / "Alarmhelper-Daten")

# Frühere Standardtexte, die noch in vorhandenen config.toml stehen und ersetzt werden sollen.
OUTDATED_PROMPTS = {
    "group_first": ("Geben Sie eine Gruppennummer ein und bestätigen Sie mit der Raute-Taste.",
                    "Geben Sie eine Gruppennummer ein und bestätigen Sie mit der Raute-Taste. "
                    "Um alle Gruppen zu hören, drücken Sie die 3."),
    "group_next": ("Nächste Gruppennummer und Raute, oder nur Raute zum Abschließen.",
                   "Nächste Gruppennummer und Raute, oder nur Raute zum Abschließen. Alle Gruppen hören Sie mit der 3."),
}

DEFAULT_TOML = '''# Alarmhelper-Konfiguration. Änderungen werden nach einem Neustart wirksam.

[web]
# Letzten Alarm ohne Anmeldung anzeigen (nur Namen und Rückmeldung, keine Nummern)
public_status = true
# 127.0.0.1 = nur dieser PC. Für den Echtbetrieb "0.0.0.0" (ganzes lokales Netz).
host = "127.0.0.1"
port = 8080
# Adresse, unter der die FreePBX diesen PC erreicht, z. B. "http://192.168.1.20:8080"
public_url = "http://127.0.0.1:8080"

[telephony]
# "sim" = Simulation ohne echte Anrufe, "ari" = echte Anrufe über FreePBX
mode = "sim"
# true = im Echtbetrieb werden NUR Personen mit Häkchen "Testnummer" angerufen
test_only = true
max_outbound = 100
max_inbound = 2
calls_per_second = 5
ring_timeout = 35
attempts = 3
# So oft wird ohne Tastendruck angesagt (mindestens 2, damit der Alarmtext wiederholt wird), dann wird aufgelegt.
silent_rounds = 2
retry_delay = 60
# Ersatz für ein führendes "+" in Rufnummern
plus_prefix = "00"

[ari]
url = "http://192.168.1.10:8088"
user = "alarmhelper"
password = ""
# {number} wird durch die Rufnummer ersetzt
endpoint = "Local/{number}@from-internal"
caller_id = ""

[sip]
# Alternative zu ARI: als Nebenstelle an der Anlage anmelden (telephony.mode = "sip")
server = ""
port = 5060
user = ""
password = ""
# Lokale UDP-Ports: SIP und Sprache (RTP, ein Port je Gespräch ab rtp_start)
local_port = 5062
rtp_start = 16000

[tts]
voice = "de-DE-KatjaNeural"
timeout = 8

[mail]
# Leerer Host = keine E-Mail
host = ""
port = 587
starttls = true
user = ""
password = ""
sender = ""
recipients = []

[divera]
# Abfrage der DIVERA-API: braucht nur ausgehendes Internet (empfohlen)
poll = false
accesskey = ""
url = "https://app.divera247.com/api/v2/alarms"
poll_seconds = 10
# Alarme, die älter sind (Sekunden), werden nicht mehr ausgelöst
max_age = 600
# Gruppennummern, wenn keine DIVERA-Gruppe zugeordnet ist, z. B. ["1"]
default_groups = []
# Nur anrufen, wer in DIVERA noch nicht geantwortet hat (auch in der Weboberfläche einstellbar)
only_unanswered = true
# So lange wird vorher auf Rückmeldungen gewartet (Minuten)
wait_minutes = 3
# DIVERA-Antworten bei "kommen" und "kommen nicht" mitzählen
count_answers = true
# Nach den Anrufen so lange auf DIVERA-Antworten warten, dann die E-Mail mit PDF senden (Minuten)
report_wait_minutes = 10
# Webhook: 0 = aus. Nur diesen Port darf man aus dem Internet erreichbar machen.
webhook_port = 0
webhook_host = "0.0.0.0"

[retention]
days = 90

[prompts]
# Alle Ansagen werden aus diesem Text erzeugt.
intro = "Achtung, Alarmierung."
response_menu = "Wenn Sie kommen, drücken Sie die 1. Wenn Sie nicht kommen, drücken Sie die 2. Zum Wiederholen die 0."
optout_hint = "Um sich von den Alarmanrufen abzumelden, drücken Sie zweimal die 9."
optout_ok = "Sie sind abgemeldet und erhalten keine weiteren Alarmanrufe. Auf Wiederhören."
coming_ok = "Ihre Zusage wurde gespeichert. Auf Wiederhören."
not_coming_ok = "Ihre Absage wurde gespeichert. Auf Wiederhören."
dtmf_error = "Falsche Eingabe."
dtmf_timeout = "Es wurde keine Taste gedrückt."
goodbye = "Auf Wiederhören."
record_start = "Hier ist der Alarmhelfer. Sprechen Sie nach dem Ton Ihre Nachricht und beenden Sie mit der Raute-Taste."
record_menu = "Zum Übernehmen die 1, zum Anhören die 2, zum neu Aufsprechen die 9."
record_empty = "Es wurde keine Nachricht aufgenommen."
group_first = "Geben Sie eine Gruppennummer ein und bestätigen Sie mit der Raute-Taste. Um alle Gruppen zu hören, drücken Sie die Stern-Taste."
group_next = "Nächste Gruppennummer und Raute, oder nur Raute zum Abschließen. Alle Gruppen hören Sie mit der Stern-Taste."
group_unknown = "Diese Gruppe gibt es nicht."
confirm_intro = "Alarmiert werden"
confirm_menu = "Zum Bestätigen die 1, zum Abbrechen die 9."
alarm_started = "Die Alarmierung wird ausgeführt. Auf Wiederhören."
alarm_cancelled = "Es wurde nichts ausgelöst. Auf Wiederhören."
alarm_failed = "Für diese Gruppen ist niemand erreichbar eingetragen. Es wurde nichts ausgelöst."
'''


def load(data_dir: Path = DATA_DIR) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "config.toml"
    if not path.exists():
        path.write_text(DEFAULT_TOML, encoding="utf-8")
    cfg = tomllib.loads(DEFAULT_TOML)
    # utf-8-sig: Windows-Editoren schreiben gern ein BOM
    for section, values in tomllib.loads(path.read_text(encoding="utf-8-sig")).items():
        cfg.setdefault(section, {}).update(values)
    # Ältere Einträge: "text:..." ohne Vorsatz, "tta:datei.wav" gibt es nicht mehr.
    defaults = tomllib.loads(DEFAULT_TOML)["prompts"]
    for key, value in cfg["prompts"].items():
        value = str(value).removeprefix("text:")
        if value.startswith("tta:") or not value or value in OUTDATED_PROMPTS.get(key, ()):
            value = defaults.get(key, "")
        cfg["prompts"][key] = value
    cfg["data_dir"] = data_dir
    return cfg


def check_web(host: str, port: str, public_url: str):
    """Prüft die Webserver-Angaben aus der Oberfläche."""
    host, public_url = host.strip(), public_url.strip().rstrip("/")
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        raise ValueError("Die Bind-Adresse muss eine IPv4-Adresse sein.") from None
    if not str(port).strip().isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError("Der Port muss zwischen 1 und 65535 liegen.")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?", public_url):
        raise ValueError("Die Adresse für die FreePBX sieht so aus: http://192.168.1.20:8080")
    return host, int(port), public_url


def check_pbx(mode, url, user, endpoint, caller_id):
    """Prüft die FreePBX-Angaben aus der Oberfläche."""
    url, user, endpoint, caller_id = url.strip().rstrip("/"), user.strip(), endpoint.strip(), caller_id.strip()
    if mode not in ("sim", "ari", "sip"):
        raise ValueError("Unbekannte Betriebsart.")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?", url):
        raise ValueError("Die ARI-Adresse sieht so aus: http://192.168.1.10:8088")
    if not user:
        raise ValueError("Der ARI-Benutzer fehlt.")
    if "{number}" not in endpoint or not re.fullmatch(r"(Local|PJSIP)/[A-Za-z0-9_@.{}\-]+", endpoint):
        raise ValueError("Der Wählweg muss {number} enthalten, z. B. Local/{number}@from-internal")
    if not re.fullmatch(r"[^\r\n]{0,80}", caller_id):
        raise ValueError("Die Absenderkennung ist zu lang.")
    return mode, url, user, endpoint, caller_id


def _complete(lines) -> bool:
    try:
        tomllib.loads("\n".join(lines))
        return True
    except tomllib.TOMLDecodeError:
        return False


def save_section(data_dir: Path, section: str, values: dict):
    """Ändert nur die genannten Zeilen eines Abschnitts; Kommentare bleiben erhalten."""
    path = data_dir / "config.toml"
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    header = f"[{section}]"
    if header not in [line.strip() for line in lines]:
        lines += ["", header]
    start = [line.strip() for line in lines].index(header) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    body = lines[start:end]
    for key, value in values.items():
        new = f"{key} = {json.dumps(value, ensure_ascii=False)}"
        for i, line in enumerate(body):
            if re.match(rf"\s*{key}\s*=", line):
                # Von Hand auf mehrere Zeilen verteilte Werte (Listen) vollständig ersetzen.
                stop = i + 1
                while stop < len(body) and not _complete(body[i:stop]):
                    stop += 1
                body[i:stop] = [new]
                break
        else:
            body.insert(0, new)
    text = "\n".join(lines[:start] + body + lines[end:]) + "\n"
    tomllib.loads(text)  # nie eine kaputte Datei schreiben
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def check_reachable(mode: str, host: str, public_url: str):
    """Im Echtbetrieb muss die FreePBX die Ansagen abholen können, sonst bleiben Anrufe stumm."""
    name = public_url.split("//", 1)[-1].split(":")[0]
    if mode == "ari" and (host.startswith("127.") or name == "localhost" or name.startswith("127.")):
        raise ValueError("Für den Echtbetrieb zuerst unter Webserver \"Ganzes lokales Netz\" wählen und als Adresse "
                         "für die FreePBX die Netzwerkadresse dieses PCs eintragen (nicht 127.0.0.1). "
                         "Sonst bleiben die Anrufe stumm.")


def check_sip(server, port, user, local_port, rtp_start) -> dict:
    """Prüft die SIP-Angaben aus der Oberfläche."""
    server, user = server.strip(), user.strip()
    if not re.fullmatch(r"[A-Za-z0-9.\-]+", server):
        raise ValueError("Der SIP-Server ist eine IP-Adresse oder ein Name ohne http://.")
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,40}", user):
        raise ValueError("Die Nebenstelle fehlt oder enthält ungültige Zeichen.")
    numbers = {}
    for key, raw, low in (("port", port, 1), ("local_port", local_port, 1), ("rtp_start", rtp_start, 1024)):
        if not str(raw).strip().isdigit() or not low <= int(raw) <= 65000:
            raise ValueError(f"Port ungültig: {raw!r}")
        numbers[key] = int(raw)
    return {"server": server, "user": user, **numbers}
