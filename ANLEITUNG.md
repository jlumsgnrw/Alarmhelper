# Alarmhelper – Anleitung

Schritt für Schritt von der Installation bis zum Betrieb. Was das Programm kann und wie es aufgebaut ist, steht in der [README](README.md).

## Inhalt

1. [Installieren](#1-installieren)
2. [Personen und Gruppen](#2-personen-und-gruppen)
3. [FreePBX anbinden](#3-freepbx-anbinden)
4. [Alarm auslösen](#4-alarm-auslösen)
5. [Rückmeldungen ansehen](#5-rückmeldungen-ansehen)
6. [DIVERA 24/7](#6-divera-247)
7. [Einstellungen](#7-einstellungen)
8. [Betrieb und Pflege](#8-betrieb-und-pflege)
9. [Fehlersuche](#9-fehlersuche)
10. [Alternative: SIP-Nebenstelle](#10-alternative-sip-nebenstelle)

## 1. Installieren

### Als Windows-Dienst (Normalbetrieb)

Doppelklick auf `dienst-installieren.cmd` und die Administrator-Abfrage bestätigen. Der Installer

- sucht Python 3.11 oder neuer und bietet sonst die Installation über `winget` an,
- kopiert Programm und Python nach `C:\Program Files\Alarmhelper`,
- lädt die Pakete aus `requirements.txt` von pypi.org (Internet nötig),
- übersetzt den Dienst mit dem in Windows enthaltenen Compiler,
- richtet den Dienst **Alarmhelper** ein (startet automatisch, Neustart bei Absturz, eingeschränktes Konto) und legt Firewallregeln an.

Am Ende nennt er die Adresse, normalerweise <http://127.0.0.1:8080>. Ist der Port belegt oder gesperrt, wählt er einen anderen. Beim ersten Aufruf legst du **am Alarmhelper-PC** das Admin-Passwort fest.

Daten, Protokolle und Einstellungen liegen in `C:\ProgramData\Alarmhelper` (nur mit Administratorrechten lesbar).

- **Update:** neuen Projektordner kopieren und den Installer erneut ausführen. Daten und Einstellungen bleiben. Nicht während eines laufenden oder wartenden Alarms.
- **Entfernen:** `dienst-entfernen.cmd`. Die Daten bleiben erhalten.
- **Protokoll der Installation:** `install.log` und `install-pip.log` im Projektordner.

### Zum Ausprobieren ohne Dienst

Doppelklick auf `start.cmd`. Die Daten liegen dann in `%USERPROFILE%\Alarmhelper-Daten`; der Installer übernimmt Einstellungen und Datenbank von dort, falls es noch keine gibt. Vor der Installation das Fenster schließen.

Am Anfang läuft alles als **Simulation**: Es wird niemand angerufen, die Rückmeldungen sind erfunden.

## 2. Personen und Gruppen

### Gruppen

Unter **Gruppen** eine Nummer und einen Namen anlegen. Die Nummer tippt ein Anrufer am Telefon ein. Über **Mitglieder** fügst du Personen hinzu (mit Namenssuche) und entfernst sie.

### Personen

Unter **Personen** einzeln anlegen oder als Datei importieren:

```
name;nummer;gruppen;test
Vorname Nachname;01701234567;1,2;ja
```

Der **Export des DRK-Servers** (Nachname, Vorname, Mobilfunk …) kann unverändert hochgeladen werden. Verwendet wird die erste Mobilnummer, `+49` wird zu `0`. Ein erneuter Import aktualisiert vorhandene Personen (gleiche Nummer) und entfernt niemanden und keine Gruppen.

- **aktiv:** Nur aktive Personen werden alarmiert.
- **Testnummer:** Im Testbetrieb werden ausschließlich diese angerufen.

## 3. FreePBX anbinden

Beschrieben für FreePBX 17; Menünamen können leicht abweichen. Eine Nebenstelle ist dafür **nicht** nötig, der Alarmhelper steuert die Anlage über die REST-Schnittstelle ARI. Trunk und Ausgangsrouten bleiben unverändert.

### In der FreePBX

1. **ARI einschalten:** *Settings → Advanced Settings*: Asterisk REST Interface und mini-HTTP-Server aktivieren, *HTTP Bind Address* = LAN-Adresse der Anlage (nicht `127.0.0.1`), Port `8088`. *Submit* und *Apply Config*.
2. **ARI-Benutzer:** *Settings → Asterisk REST Interface Users*: Name `alarmhelper`, eigenes Passwort, *Read Only* = No.
3. **Ordner prüfen** (per SSH), sie fehlen auf manchen Installationen:

   ```bash
   install -d -o asterisk -g asterisk -m 0755 /var/cache/asterisk /var/spool/asterisk/recording
   ```
4. **Firewall:** Der Alarmhelper-PC muss Port 8088 erreichen. Port 8088 nie ins Internet freigeben.

### Im Alarmhelper (Einstellungen)

1. **Webserver:** „Ganzes lokales Netz“, *Adresse für die FreePBX* `http://<IP des Alarmhelper-PCs>:8080`.
2. **Telefonanlage:** Betriebsart *Echtbetrieb über ARI*, **Testbetrieb angehakt lassen**, ARI-Adresse `http://<IP der FreePBX>:8088`, Benutzer, Passwort, Absenderkennung.
3. Oben muss **„mit FreePBX verbunden“** stehen.

Die Absenderkennung ist die Nummer, die beim Angerufenen erscheint. Die Einsatzkräfte sollten sie als Kontakt speichern, der „Nicht stören“ umgehen darf.

### Anrufe an den Alarmhelper (Auslösung per Telefon)

1. In `/etc/asterisk/extensions_custom.conf` ergänzen (auch über *Admin → Config Edit*):

   ```
   [alarmhelper-in]
   exten => s,1,Stasis(alarmhelper,in)
    same => n,Hangup()
   ```
2. *Admin → Custom Destinations*: Ziel `alarmhelper-in,s,1`, Beschreibung `Alarmhelper`.
3. Rufnummer zuweisen:
   - interne Kurzwahl: *Applications → Misc Applications*, zum Beispiel Feature Code `999`, Ziel *Alarmhelper*,
   - oder eigene Rufnummer: *Connectivity → Inbound Routes* auf dasselbe Ziel.
4. *Apply Config*.

Es gibt **keine PIN**: Wer die Nummer erreicht, kann alarmieren.

### Erster Test

Nur eigene Handys mit Häkchen **Testnummer** anlegen und prüfen:

- Klingelt das Telefon, hörst du Ansage und Text?
- Wird **1** als „kommt“ und **2** als „kommt nicht“ angezeigt?
- Wird bei Nichtabheben erneut angerufen?
- Funktioniert der Anruf beim Alarmhelper samt Aufnahme?

Erst wenn alles passt, unter *Einstellungen → Telefonanlage* den Haken bei **Testbetrieb** entfernen.

## 4. Alarm auslösen

| Weg | So geht's |
|---|---|
| Weboberfläche | Startseite: Gruppen ankreuzen, Text eingeben, *Alarm auslösen* |
| Telefon | siehe unten |
| Script | `.\alarm.ps1 -Gruppen 1,2 -Text "Brand Hauptstraße" -Url http://<PC>:<Port>` |
| WebAPI | `POST /api/alarm` |
| DIVERA 24/7 | automatisch, siehe [Abschnitt 6](#6-divera-247) |

### Per Telefon

1. Nummer des Alarmhelpers anrufen.
2. Nach dem Ton die Nachricht sprechen und mit `#` beenden.
3. `1` übernehmen, `2` anhören, `9` neu aufsprechen.
4. Gruppennummer und `#` eingeben, auch mehrere nacheinander. **`*` liest alle Gruppen vor.**
5. Nur `#` zum Abschließen.
6. `1` bestätigt, `9` bricht ab. Legst du vorher auf, wird nichts ausgelöst.

### WebAPI

Den Token findest du unter *Einstellungen*. Die API ist nur aus dem lokalen Netz erreichbar.

```
POST /api/alarm              {"groups": [1], "text": "Brand Hauptstraße"}
GET  /api/alarm/<id>         Stand des Alarms
POST /api/alarm/<id>/cancel  abbrechen
```

Kopfzeile: `Authorization: Bearer <Token>`. Für das Script den Token als Umgebungsvariable `ALARMHELPER_TOKEN` setzen oder mit `-Token` angeben.

### Beim Angerufenen

**1** = komme, **2** = komme nicht, **0** = wiederholen, **99** = von Alarmanrufen abmelden (wird einmal je Anruf angesagt). Reagiert niemand, etwa bei einer Mailbox, wird der Alarmtext wiederholt.

Abgemeldete Personen werden inaktiv, stehen unter **Personen** oben in Rot und lassen sich dort **wieder aktivieren**. Ein Import meldet sie nicht wieder an. Als erreicht gilt nur, wer eine Taste drückt; eine Mailbox zählt nicht. Ohne Erfolg wird bis zu 3-mal im Abstand von einer Minute angerufen.

## 5. Rückmeldungen ansehen

- **Alarme:** Liste aller Alarme. Ein Klick zeigt den Live-Stand je Person, dort lässt sich ein laufender Alarm abbrechen.
- **Letzter Alarm** (`/status`): ohne Anmeldung im lokalen Netz sichtbar, mit Alarmtext, Namen und Rückmeldungen, ohne Rufnummern. Abschaltbar unter *Einstellungen → Webserver*.
- **E-Mail:** Zusammenfassung nach Abschluss, wenn eingerichtet.
- **Löschen:** Der Knopf unter der Liste entfernt alle Alarme, die nicht mehr laufen.

Zusagen stehen oben (nach Eintreffzeit, dann per Telefon), darunter Offene und nicht Erreichte, unten die Absagen.

### PDF und E-Mail

Auf der Alarmseite gibt es **Als PDF herunterladen**. Dasselbe PDF hängt an der E-Mail. Es enthält keine Rufnummern.

Bei DIVERA-Alarmen geht die E-Mail erst einige Minuten nach den Anrufen raus (Standard 10), damit spätere DIVERA-Antworten mitzählen. Solange aktualisiert sich die Alarmseite.

## 6. DIVERA 24/7

DIVERA-Alarme lösen automatisch einen Anrufalarm aus. Vorgelesen werden Titel, Text und Adresse.

### Einrichten (API-Abfrage, empfohlen)

1. In DIVERA den Accesskey holen: *Verwaltung → Einstellungen → Schnittstellen → API*.
2. Im Alarmhelper unter *Einstellungen → DIVERA 24/7* **Alarme per API abfragen** anhaken und den Accesskey eintragen.
3. Unter **Gruppen** bei jeder Gruppe die **DIVERA-ID** eintragen. Die IDs des letzten DIVERA-Alarms stehen in den Einstellungen.
4. Bei „Gruppennummern ohne DIVERA-Zuordnung“ festlegen, wen ein nicht zugeordneter Alarm anruft (leer = niemand).

Bereits vorhandene Alarme werden beim ersten Start nicht ausgelöst. Ein Testalarm in DIVERA benachrichtigt dort alle Empfänger, der Testbetrieb des Alarmhelpers ändert daran nichts.

### Nur anrufen, wer nicht geantwortet hat

Standardmäßig wartet der Alarmhelper nach einem DIVERA-Alarm **3 Minuten** und ruft dann nur die an, die in DIVERA noch nicht geantwortet haben. Vor jedem weiteren Versuch fragt er erneut. Auf der Alarmseite steht der DIVERA-Status der anderen.

- Zugeordnet wird über **Vor- und Nachname**. Wer nicht zugeordnet werden kann, wird immer angerufen; die Namen stehen in den Einstellungen.
- Die Liste wird täglich, beim Start und bei jedem DIVERA-Alarm neu berechnet. Nach Änderungen in DIVERA: *Einstellungen → DIVERA 24/7 → Namen jetzt neu abgleichen*. Dabei wird niemand angerufen.
- Ist DIVERA nicht erreichbar oder liefert keine Rückmeldungen, werden **alle** angerufen.
- **Während der Wartezeit den Dienst nicht neu starten**, sonst entfallen die Anrufe dieses Alarms.
- Ein- und ausschalten und die Wartezeit: *Einstellungen → DIVERA 24/7*.

`divera-pruefen.ps1` (als Administrator) zeigt den Aufbau der DIVERA-Antworten ohne Namen und Schlüssel, falls die Zuordnung Probleme macht.

### DIVERA-Antworten mitzählen

*Einstellungen → DIVERA 24/7*: Mit **DIVERA-Antworten in Statistik, E-Mail und PDF mitzählen** (Standard: an) zählen sie bei „kommen“ und „kommen nicht“. Darunter legst du für jeden DIVERA-Status fest: *kommt*, *kommt nicht* oder *nicht zählen*. Die Status erscheinen nach **Namen jetzt neu abgleichen**. Die Eintreffzeit wird aus dem Statusnamen gelesen („15 Min“, „1 Stunde“).

### Webhook statt Abfrage

Nur wenn DIVERA deinen PC aus dem Internet erreichen kann (Portfreigabe oder Tunnel), und laut DIVERA erst ab der ALARM-Version.

1. *Einstellungen → DIVERA 24/7*: Webhook-Port eintragen, zum Beispiel `8090`.
2. In DIVERA *Verwaltung → Einstellungen → Schnittstellen → Datenübergabe → Webhooks*: die angezeigte Adresse mit deiner öffentlichen Adresse eintragen, Format **POST application/json**, Inhalt **Vollständiges Objekt**.

Nur den Webhook-Port freigeben, nie den Port der Weboberfläche. Die Adresse enthält ein Geheimnis; ohne HTTPS (Reverse Proxy oder Tunnel) wird sie unverschlüsselt übertragen.
## 7. Einstellungen

Alles wird im Browser unter **Einstellungen** geändert und wirkt ohne Neustart.

Die Kategorien sind eingeklappt und zeigen ihren Stand in der Überschriftzeile; ein Klick öffnet sie.

| Kategorie | Inhalt |
|---|---|
| Telefonanlage | Betriebsart, Testbetrieb, ARI- oder SIP-Zugang |
| Webserver | Erreichbarkeit, Port, Adresse für die FreePBX, öffentliche Anzeige |
| Alarmierung | Versuche, Pausen, Klingeldauer, gleichzeitige Gespräche |
| DIVERA 24/7 | Abfrage, Anrufe, Auswertung und E-Mail, Webhook, Namensabgleich, Statuszuordnung |
| Stimme und Ansagen | Edge-Stimme und alle gesprochenen Texte |
| E-Mail | SMTP-Server, Zugang, Empfänger |
| System und Sicherheit | Löschfrist (Standard 90 Tage), API-Token, Admin-Passwort |

Die Edge-Stimme braucht Internet, der gesprochene Text geht dabei an Microsoft. Fällt sie aus, spricht die Windows-Stimme. Das E-Mail-Passwort und der Accesskey stehen unverschlüsselt in der Einstellungsdatei, nimm für E-Mail ein eigenes App-Passwort.

## 8. Betrieb und Pflege

- Der PC muss rund um die Uhr laufen und darf nicht in den Ruhezustand gehen.
- Nach einem Neustart des PCs einmal prüfen, ob ein Alarm ohne Anmeldung ausgelöst werden kann.
- Etwa monatlich einen Probealarm durchführen.
- Den Alarmhelper als **zusätzlichen** Weg nutzen: Er hängt an diesem PC, der FreePBX und deinem Telefonanschluss.
- Ein Alarm, der beim Neustart des Dienstes läuft, wird als „unterbrochen“ markiert und nicht fortgesetzt.

### Was auf der FreePBX liegen bleibt

**Aufnahmen** (`/var/spool/asterisk/recording`): Der Alarmhelper löscht sie selbst, sobald der Alarm beendet ist, ebenso bei Abbruch oder neu Aufsprechen. Reste nach einem Absturz räumt er beim Start und einmal täglich weg.

**Ansagen** (`/var/cache/asterisk`): Asterisk speichert jede abgeholte Ansage und löscht sie **nicht** von selbst. Richte auf der FreePBX einmalig (als `root`) eine tägliche Bereinigung ein, die Dateien älter als 7 Tage entfernt:

```bash
echo '17 3 * * * asterisk find /var/cache/asterisk -maxdepth 1 -type f -name "bucket-*" -mtime +7 -delete' > /etc/cron.d/alarmhelper-cache
```

Fehlt eine Datei beim nächsten Alarm, holt Asterisk sie neu.

## 9. Fehlersuche

Protokolle: `C:\ProgramData\Alarmhelper\dienst.log` und `alarmhelper.log` (PowerShell als Administrator):

```powershell
Get-Content C:\ProgramData\Alarmhelper\dienst.log -Tail 30 -Encoding UTF8
```

| Problem | Prüfen |
|---|---|
| Seite nicht erreichbar | Läuft der Dienst (`Get-Service Alarmhelper`)? Richtiger Port? Ist das Netzwerk in Windows als *Privat* eingestuft? |
| Port belegt (`winerror 10013` oder `10048`) | Befehl unter der Tabelle |
| „KEINE VERBINDUNG“ | Fehlertext unter *Telefonanlage*. `401`: Benutzer oder Passwort falsch. Abgelehnt: auf der FreePBX `asterisk -rx "http show status"`, Bind-Adresse darf nicht `127.0.0.1` sein |
| Anruf klingelt, bleibt aber stumm | Erreicht die FreePBX die *Adresse für die FreePBX*? `asterisk -rx "module show like http_media"` muss `res_http_media_cache` zeigen |
| `Failed to create temporary storage` (FreePBX-Protokoll) | Ordner `/var/cache/asterisk` fehlt, siehe [Abschnitt 3](#3-freepbx-anbinden) |
| Beim Anruf nach der Ansage aufgelegt, `Unrecognized recording error` | Ordner `/var/spool/asterisk/recording` fehlt |
| Stimme klingt künstlich | Edge nicht erreichbar, Meldung im Protokoll. Internet prüfen, sonst Installer erneut ausführen |
| E-Mail kommt nicht | Meldung `E-Mail konnte nicht gesendet werden` im Protokoll |
| „… war zu alt und wurde nicht ausgelöst. Uhrzeit dieses PCs prüfen.“ | Ein DIVERA-Alarm wurde verworfen. Uhrzeit und Zeitzone in Windows prüfen und automatisch synchronisieren lassen |
| `TOMLDecodeError` | Die Einstellungsdatei wurde von Hand falsch geändert; die Zeile steht in der Meldung |

Port von Hand ändern, wenn die Weboberfläche nicht startet (Administrator-PowerShell):

```powershell
$f='C:\ProgramData\Alarmhelper\config.toml'; (Get-Content $f -Raw -Encoding UTF8) -replace '8080','8123' | Set-Content $f -Encoding UTF8; Restart-Service Alarmhelper
```

## 10. Alternative: SIP-Nebenstelle

Falls ARI nicht nutzbar ist, kann sich der Alarmhelper wie ein Telefon an der Anlage anmelden. **Dieser Weg ist nur gegen eine nachgebildete Anlage getestet, noch nie gegen eine echte.** Wer ARI nutzen kann, sollte dabei bleiben.

1. In FreePBX eine **PJSIP-Nebenstelle** anlegen (Kennwort = *Secret*). DTMF nach RFC 4733, keine Verschlüsselung, *Direct Media* = **No**, Zahl gleichzeitiger Gespräche nicht begrenzen.
2. *Einstellungen → Telefonanlage*: Betriebsart *SIP*, Server, Nebenstelle und Kennwort. Oben muss „angemeldet als …“ stehen.
3. Ein Anruf an diese Nebenstelle öffnet das Alarmmenü, ein Wählplan-Eintrag ist nicht nötig.

Angezeigt wird die *Outbound CID* der Nebenstelle. Ports: SIP 5062/UDP, Sprache ab 16000/UDP. Nur UDP und G.711 im eigenen Netz ohne NAT.
