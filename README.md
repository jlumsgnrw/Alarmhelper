# Alarmhelper

Telefonische Alarmierung von Einsatzkräften: Der Alarmhelper ruft möglichst schnell alle Personen der gewählten Gruppen an, liest die Alarmnachricht vor und erfasst per Tastendruck, wer kommt.

**➜ Installation und Bedienung: [ANLEITUNG.md](ANLEITUNG.md)**

## Was er kann

**Alarm auslösen**
- in der Weboberfläche,
- per Telefonanruf (Nachricht aufsprechen, Gruppen wählen, bestätigen),
- per Script oder WebAPI,
- automatisch aus DIVERA 24/7.

**Anrufen**
- viele Gespräche gleichzeitig (Standard: 100 ausgehend, 2 eingehend),
- wiederholte Versuche bei besetzt oder nicht abgehoben,
- erreicht ist nur, wer eine Taste drückt: eine Mailbox zählt nicht,
- natürliche Stimme (Edge), bei Ausfall die Windows-Stimme,
- auf Wunsch nur diejenigen, die in DIVERA noch nicht geantwortet haben.

**Überblick**
- Live-Anzeige der Rückmeldungen,
- Anzeige des letzten Alarms ohne Anmeldung (ohne Rufnummern),
- Zusammenfassung per E-Mail mit PDF-Bericht, den man auch herunterladen kann,
- Zusagen oben, sortiert nach Eintreffzeit; DIVERA-Antworten zählen auf Wunsch mit.

**Verwaltung im Browser**
- Personen und Gruppen, Import des DRK-Server-Exports,
- alle Einstellungen und Ansagetexte,
- automatisches Löschen alter Alarme.

## So hängt es zusammen

```
 DIVERA 24/7 ──(Abfrage)──┐
 Script / WebAPI ─────────┤
 Browser ─────────────────┼──▶ Alarmhelper ──(ARI)──▶ FreePBX ──▶ Telefone
 Anruf über die FreePBX ──┘    (Windows-Dienst)   ◀── Tastendruck
```

Der Alarmhelper läuft auf einem Windows-PC im lokalen Netz. Die Telefonie übernimmt die FreePBX; gesteuert wird sie über ihre REST-Schnittstelle ARI. Die Ansagen holt sich die FreePBX vom Alarmhelper-PC.

## Voraussetzungen

- Windows-PC, der durchgehend läuft, mit Python 3.11 oder neuer (der Installer kann es einrichten),
- FreePBX 17 mit Trunk und Ausgangsroute,
- Internet für die Edge-Stimme, DIVERA und E-Mail.

## Stand

- Mit FreePBX 17 (ARI) und DIVERA 24/7 erprobt.
- Die alternative Anbindung als SIP-Nebenstelle ist nur gegen eine nachgebildete Anlage getestet.
- Viele gleichzeitige Anrufe wurden nicht mit echten Telefonen geprüft; wie viele möglich sind, hängt auch vom Telefonanschluss ab.

## Sicherheit und Datenschutz

- Weboberfläche mit Passwort, WebAPI mit Token, beides nur aus dem lokalen Netz.
- Die Anzeige des letzten Alarms zeigt ohne Anmeldung Alarmtext und Namen. Sie lässt sich abschalten.
- Für den Anruf beim Alarmhelper gibt es bewusst **keine PIN**.
- Daten bleiben auf dem PC. Nach außen gehen nur: Ansagetexte an Microsoft (Edge-Stimme), Abfragen an DIVERA und die E-Mail-Zusammenfassung.
- Im Testbetrieb werden nur Personen mit dem Häkchen „Testnummer“ angerufen.

Der Alarmhelper ist ein zusätzlicher Alarmierungsweg und kein Ersatz für eine ausfallsichere Alarmierung.

## Aufbau des Projekts

| Pfad | Inhalt |
|---|---|
| `alarmhelper/engine.py` | Alarmierung: Warteschlange, Wiederholungen, Rückmeldung |
| `alarmhelper/ivr.py` | Menü für Anrufer |
| `alarmhelper/ari.py`, `sip.py`, `telephony.py` | Anbindung an die Telefonanlage und Simulation |
| `alarmhelper/divera.py` | DIVERA-Abfrage, Webhook, Rückmeldungen |
| `alarmhelper/web.py`, `settings.py`, `server.py` | Weboberfläche, WebAPI, Einstellungen |
| `alarmhelper/audio.py` | Sprachausgabe |
| `alarmhelper/db.py`, `config.py`, `mail.py` | Datenbank (SQLite), Einstellungsdatei, E-Mail |
| `service/`, `dienst-*.cmd` | Windows-Dienst und Installer |
| `start.cmd` | Start ohne Dienst |
| `alarm.ps1` | Alarm per Script |
| `divera-pruefen.ps1` | Diagnose für DIVERA |
| `tests/` | automatische Tests |

## Entwicklung

Geschrieben in Python; Pakete: `aiohttp`, `edge-tts`, `miniaudio`, `certifi`. Die Tests laufen ohne Telefonanlage und ohne Internet:

```powershell
& "$env:USERPROFILE\Alarmhelper-Daten\venv\Scripts\python.exe" -B -m unittest discover tests
```
