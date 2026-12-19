"""Alle Werte aus config.toml, die über die allgemeine Einstellungsseite geändert werden.

Webserver und Telefonanlage haben wegen ihrer Prüfungen eigene Formulare.
"""
import re

# Abschnitt der Seite -> (Überschrift, Abschnitt in config.toml, Felder)
# Feld: (Schlüssel, Beschriftung, Art, kleinster Wert, größter Wert)
SECTIONS = {
    "alarmierung": ("Alarmierung", "telephony", [
        ("attempts", "Anrufversuche je Person", "int", 1, 10),
        ("retry_delay", "Pause zwischen den Versuchen (Sekunden)", "int", 0, 3600),
        ("ring_timeout", "Klingeldauer (Sekunden)", "int", 5, 120),
        ("silent_rounds", "Alarmtext ohne Tastendruck so oft ansagen (Mailbox)", "int", 2, 5),
        ("max_outbound", "Gleichzeitige ausgehende Gespräche", "int", 1, 500),
        ("max_inbound", "Gleichzeitige eingehende Gespräche", "int", 1, 20),
        ("calls_per_second", "Neue Anrufe pro Sekunde (0 = unbegrenzt)", "int", 0, 100),
        ("plus_prefix", "Ersatz für + in Rufnummern", "prefix", 0, 0),
    ]),
    "divera": ("DIVERA 24/7", "divera", [
        ("poll", "Alarme per API abfragen", "bool", 0, 0),
        ("accesskey", "Accesskey", "secret", 0, 0),
        ("only_unanswered", "Nur anrufen, wer in DIVERA noch nicht geantwortet hat", "bool", 0, 0),
        ("wait_minutes", "Vorher auf Rückmeldungen warten (Minuten)", "int", 0, 60),
        ("count_answers", "DIVERA-Antworten in Statistik, E-Mail und PDF mitzählen", "bool", 0, 0),
        ("report_wait_minutes", "Nach den Anrufen auf DIVERA-Antworten warten, dann E-Mail (Minuten)", "int", 0, 120),
        ("default_groups", "Gruppennummern ohne DIVERA-Zuordnung (mit Komma)", "groups", 0, 0),
        ("poll_seconds", "Abfrage alle (Sekunden)", "int", 3, 600),
        ("max_age", "Ältere Alarme ignorieren (Sekunden)", "int", 30, 86400),
        ("url", "API-Adresse", "https", 0, 0),
        ("webhook_port", "Webhook-Port (0 = aus)", "int", 0, 65535),
        ("webhook_host", "Webhook-Bind-Adresse", "text", 0, 0),
    ]),
    "sprache": ("Sprachausgabe", "tts", [
        ("voice", "Edge-Stimme (z. B. de-DE-KatjaNeural oder de-DE-ConradNeural)", "voice", 0, 0),
        ("timeout", "Danach Windows-Stimme verwenden (Sekunden)", "int", 1, 60),
    ]),
    "email": ("E-Mail-Zusammenfassung", "mail", [
        ("host", "SMTP-Server (leer = keine E-Mail)", "text", 0, 0),
        ("port", "Port", "int", 1, 65535),
        ("starttls", "STARTTLS verwenden", "bool", 0, 0),
        ("user", "Benutzer", "text", 0, 0),
        ("password", "Passwort", "secret", 0, 0),
        ("sender", "Absender (leer = Benutzer)", "text", 0, 0),
        ("recipients", "Empfänger (mit Komma)", "list", 0, 0),
    ]),
    "aufbewahrung": ("Aufbewahrung", "retention", [
        ("days", "Alarme und Protokolle löschen nach (Tagen)", "int", 1, 3650),
    ]),
    "ansagen": ("Ansagen (Text, der vorgelesen wird)", "prompts", [
        (key, label, "prompt", 0, 0) for key, label in (
            ("intro", "Begrüßung beim Alarmanruf"), ("response_menu", "Rückmelde-Menü"),
            ("optout_hint", "Hinweis zum Abmelden (99)"), ("optout_ok", "Bestätigung Abmeldung"),
            ("coming_ok", "Bestätigung Zusage"), ("not_coming_ok", "Bestätigung Absage"),
            ("dtmf_error", "Falsche Taste"), ("dtmf_timeout", "Keine Taste"), ("goodbye", "Verabschiedung"),
            ("record_start", "Anrufmenü: Aufforderung zum Sprechen"), ("record_menu", "Anrufmenü: Aufnahme prüfen"),
            ("record_empty", "Anrufmenü: nichts aufgenommen"), ("group_first", "Anrufmenü: erste Gruppe"),
            ("group_next", "Anrufmenü: weitere Gruppe"), ("group_unknown", "Anrufmenü: unbekannte Gruppe"),
            ("confirm_intro", "Anrufmenü: Alarmiert werden"), ("confirm_menu", "Anrufmenü: bestätigen"),
            ("alarm_started", "Anrufmenü: ausgelöst"), ("alarm_cancelled", "Anrufmenü: abgebrochen"),
            ("alarm_failed", "Anrufmenü: niemand erreichbar"))
    ]),
}

# Zwischenüberschriften innerhalb eines Abschnitts
GROUPS = {
    "divera": [
        ("Abfrage", ["poll", "accesskey", "default_groups", "poll_seconds", "max_age", "url"]),
        ("Anrufe", ["only_unanswered", "wait_minutes"]),
        ("Auswertung und E-Mail", ["count_answers", "report_wait_minutes"]),
        ("Webhook (nur bei Freigabe aus dem Internet)", ["webhook_port", "webhook_host"]),
    ],
    "alarmierung": [
        ("Versuche", ["attempts", "retry_delay", "ring_timeout", "silent_rounds"]),
        ("Leistung", ["max_outbound", "max_inbound", "calls_per_second", "plus_prefix"]),
    ],
}


def parse(section: str, form, db) -> dict:
    """Prüft die Eingaben. Fehlende Felder bleiben unverändert, leere Passwortfelder auch."""
    _, _, fields = SECTIONS[section]
    values = {}
    for key, label, kind, low, high in fields:
        if kind == "bool":
            values[key] = key in form
            continue
        if kind == "secret":
            if f"{key}__clear" in form:
                values[key] = ""
            elif form.get(key):
                values[key] = str(form[key]).strip()
            continue
        if key not in form:
            continue
        raw = str(form[key]).strip()
        if "\n" in raw or len(raw) > 500:
            raise ValueError(f"{label}: Eingabe zu lang oder mehrzeilig.")
        if kind == "int":
            if not raw.isdigit() or not low <= int(raw) <= high:
                raise ValueError(f"{label}: erlaubt sind {low} bis {high}.")
            values[key] = int(raw)
        elif kind in ("list", "groups"):
            values[key] = [part.strip() for part in raw.split(",") if part.strip()]
            if kind == "groups":
                db.groups_by_key(values[key])
        else:
            if kind == "https" and not raw.startswith("https://"):
                raise ValueError(f"{label}: muss mit https:// beginnen, der Accesskey wird mitgeschickt.")
            if kind == "voice" and not re.fullmatch(r"[a-z]{2,3}-[A-Z]{2}-\w+", raw):
                raise ValueError(f"{label}: unbekannte Schreibweise.")
            if kind == "prefix" and not re.fullmatch(r"\d{0,6}", raw):
                raise ValueError(f"{label}: nur Ziffern.")
            if kind == "prompt" and not raw:
                raise ValueError(f"{label}: Der Text darf nicht leer sein.")
            values[key] = raw
    return values
