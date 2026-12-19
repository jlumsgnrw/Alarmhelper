"""SQLite-Datenhaltung. Alle Zugriffe laufen im Thread der asyncio-Schleife."""
import csv
import hashlib
import hmac
import io
import re
import secrets
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS person(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, number TEXT NOT NULL UNIQUE,
  active INTEGER NOT NULL DEFAULT 1, is_test INTEGER NOT NULL DEFAULT 0, opted_out TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS grp(
  id INTEGER PRIMARY KEY, number TEXT NOT NULL UNIQUE, name TEXT NOT NULL UNIQUE,
  divera_id TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS member(
  person_id INTEGER NOT NULL REFERENCES person(id) ON DELETE CASCADE,
  group_id INTEGER NOT NULL REFERENCES grp(id) ON DELETE CASCADE,
  PRIMARY KEY(person_id, group_id));
CREATE TABLE IF NOT EXISTS alarm(
  id INTEGER PRIMARY KEY, created REAL NOT NULL, finished REAL, source TEXT NOT NULL,
  groups TEXT NOT NULL, text TEXT, recording TEXT, status TEXT NOT NULL,
  divera_ref TEXT NOT NULL DEFAULT '', report_due TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS recipient(
  id INTEGER PRIMARY KEY, alarm_id INTEGER NOT NULL REFERENCES alarm(id) ON DELETE CASCADE,
  name TEXT NOT NULL, number TEXT NOT NULL, status TEXT NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL, note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS divera_seen(key TEXT PRIMARY KEY, seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS setting(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def normalize_number(raw: str) -> str:
    """Entfernt Trennzeichen. Nur Ziffern und ein führendes + sind erlaubt."""
    number = re.sub(r"[\s\-/().]", "", raw or "")
    if not re.fullmatch(r"\+?\d{2,20}", number):
        raise ValueError(f"Ungültige Rufnummer: {raw!r}")
    return number


class Database:
    def __init__(self, path):
        self.con = sqlite3.connect(path, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript(SCHEMA)
        # Bestehende Datenbanken um später hinzugekommene Spalten ergänzen.
        for table, column in (("grp", "divera_id"), ("recipient", "note"), ("person", "opted_out"),
                              ("alarm", "divera_ref"), ("alarm", "report_due")):
            if column not in [r["name"] for r in self.con.execute(f"PRAGMA table_info({table})")]:
                self.con.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")

    def rows(self, sql, *args):
        return self.con.execute(sql, args).fetchall()

    def row(self, sql, *args):
        return self.con.execute(sql, args).fetchone()

    def run(self, sql, *args):
        return self.con.execute(sql, args).lastrowid

    # --- Einstellungen, Passwort, Token ---
    def get(self, key):
        r = self.row("SELECT value FROM setting WHERE key=?", key)
        return r["value"] if r else None

    def set(self, key, value):
        self.run("INSERT INTO setting VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)

    def api_token(self):
        if not self.get("api_token"):
            self.set("api_token", secrets.token_urlsafe(32))
        return self.get("api_token")

    def set_password(self, password: str):
        if len(password) < 8:
            raise ValueError("Das Passwort braucht mindestens 8 Zeichen.")
        salt = secrets.token_bytes(16)
        digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
        self.set("password", salt.hex() + ":" + digest.hex())

    @staticmethod
    def verify_password(stored, password: str) -> bool:
        """Rechenintensiv und ohne Datenbankzugriff, darf deshalb in einem eigenen Thread laufen."""
        if not stored:
            return False
        salt, digest = stored.split(":")
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(actual.hex(), digest)

    def check_password(self, password: str) -> bool:
        return self.verify_password(self.get("password"), password)

    # --- Personen und Gruppen ---
    def save_group(self, number: str, name: str, group_id=None, divera_id=""):
        number, name, divera_id = number.strip(), name.strip(), divera_id.strip()
        if divera_id and not divera_id.isdigit():
            raise ValueError("Die DIVERA-Gruppen-ID besteht nur aus Ziffern.")
        if not re.fullmatch(r"\d{1,4}", number) or not name:
            raise ValueError("Eine Gruppe braucht eine Nummer (1 bis 4 Ziffern) und einen Namen.")
        try:
            if group_id:
                self.run("UPDATE grp SET number=?, name=?, divera_id=? WHERE id=?", number, name, divera_id, group_id)
                return group_id
            return self.run("INSERT INTO grp(number,name,divera_id) VALUES(?,?,?)", number, name, divera_id)
        except sqlite3.IntegrityError:
            raise ValueError("Gruppennummer oder Gruppenname ist schon vergeben.") from None

    def save_person(self, name, number, group_ids, active=True, is_test=False, person_id=None):
        name, number = name.strip(), normalize_number(number)
        if not name:
            raise ValueError("Der Name fehlt.")
        try:
            if person_id:
                self.run("UPDATE person SET name=?,number=?,active=?,is_test=? WHERE id=?",
                         name, number, int(active), int(is_test), person_id)
            else:
                person_id = self.run("INSERT INTO person(name,number,active,is_test) VALUES(?,?,?,?)",
                                     name, number, int(active), int(is_test))
        except sqlite3.IntegrityError:
            raise ValueError(f"Die Rufnummer {number} ist schon eingetragen.") from None
        if active:
            self.run("UPDATE person SET opted_out='' WHERE id=?", person_id)
        self.run("DELETE FROM member WHERE person_id=?", person_id)
        for gid in group_ids:
            self.run("INSERT OR IGNORE INTO member VALUES(?,?)", person_id, gid)
        return person_id

    def find_number(self, number: str):
        """Sucht eine Person, auch wenn die Nummer einmal mit 0 und einmal mit +49 geschrieben ist."""
        variants = [number]
        if number.startswith("0") and not number.startswith("00"):
            variants += ["+49" + number[1:], "0049" + number[1:]]
        for prefix in ("+49", "0049"):
            if number.startswith(prefix):
                variants += ["0" + number[len(prefix):], "+49" + number[len(prefix):], "0049" + number[len(prefix):]]
        marks = ",".join("?" * len(variants))
        return self.row(f"SELECT * FROM person WHERE number IN ({marks})", *variants)

    # --- Abmeldung per Telefon (99) ---
    def opt_out(self, number: str):
        self.run("UPDATE person SET active=0, opted_out=? WHERE number=?", time.strftime("%d.%m.%Y %H:%M"), number)

    def is_opted_out(self, number: str) -> bool:
        return bool(self.row("SELECT 1 FROM person WHERE number=? AND active=0 AND opted_out!=''", number))

    def reactivate(self, person_id: int):
        self.run("UPDATE person SET active=1, opted_out='' WHERE id=?", person_id)

    def import_csv(self, content: str, extra_group_ids=()):
        """Liest das eigene Format (name;nummer;gruppen;test) oder den Export des DRK-Servers.

        Vorhandene Personen werden aktualisiert; Gruppen kommen hinzu, nichts wird entfernt.
        Liefert (neu, aktualisiert, Hinweise).
        """
        reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")), delimiter=";")
        rows = list(reader)
        headers = {(h or "").strip().lower() for h in reader.fieldnames or []}
        drk = {"nachname", "vorname", "mobilfunk privat"} <= headers
        if not drk and not {"name", "nummer"} <= headers:
            raise ValueError("Unbekannte Spalten. Erwartet wird name;nummer;gruppen;test oder der DRK-Export.")
        new, updated, notes = 0, 0, []
        self.run("BEGIN")
        try:
            for line, raw in enumerate(rows, start=2):
                r = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items() if isinstance(v, str)}
                try:
                    test, gids = None, []
                    if drk:
                        name = f"{r.get('vorname', '')} {r.get('nachname', '')}".strip()
                        numbers = [n.strip() for column, value in r.items() if column.startswith("mobilfunk")
                                   for n in value.split(",") if n.strip()]
                        if not numbers:
                            notes.append(f"{name}: keine Nummer, übersprungen")
                            continue
                        number = normalize_number(numbers[0])
                        if number.startswith("+49"):
                            number = "0" + number[3:]
                        if len(numbers) > 1:
                            notes.append(f"{name}: {len(numbers)} Nummern, verwendet wird die erste")
                    else:
                        name = r.get("name", "")
                        number = normalize_number(r.get("nummer", ""))
                        gids = [g["id"] for g in self.groups_by_key(filter(None, r.get("gruppen", "").split(",")))]
                        if r.get("test"):
                            test = r["test"].lower() in ("1", "ja", "x")
                    old = self.find_number(number)
                    if old:
                        current = [m["group_id"] for m in
                                   self.rows("SELECT group_id FROM member WHERE person_id=?", old["id"])]
                        self.save_person(name, old["number"], [*current, *gids, *extra_group_ids], old["active"],
                                         old["is_test"] if test is None else test, old["id"])
                        updated += 1
                    else:
                        self.save_person(name, number, [*gids, *extra_group_ids], is_test=bool(test))
                        new += 1
                except ValueError as e:
                    raise ValueError(f"Zeile {line}: {e}") from None
        except Exception:
            self.run("ROLLBACK")
            raise
        self.run("COMMIT")
        return new, updated, notes

    def groups_by_key(self, keys):
        """Gruppen nach Nummer oder Name; unbekannte Angaben sind ein Fehler."""
        result = {}
        for key in keys:
            key = str(key).strip()
            r = self.row("SELECT * FROM grp WHERE number=? OR lower(name)=lower(?) ORDER BY number=? DESC",
                         key, key, key)
            if not r:
                raise ValueError(f"Unbekannte Gruppe: {key}")
            result[r["id"]] = r
        return list(result.values())

    def members(self, group_ids):
        marks = ",".join("?" * len(group_ids))
        return self.rows(f"SELECT DISTINCT p.* FROM person p JOIN member m ON m.person_id=p.id "
                         f"WHERE p.active=1 AND m.group_id IN ({marks}) ORDER BY p.name", *group_ids)

    # --- Alarme ---
    def set_recipient(self, rid, status, attempts=None, note=None):
        self.run("UPDATE recipient SET status=?, attempts=COALESCE(?,attempts), note=COALESCE(?,note), updated=? "
                 "WHERE id=?", status, attempts, note, time.time(), rid)

    def alarm_view(self, alarm_id):
        a = self.row("SELECT * FROM alarm WHERE id=?", alarm_id)
        if not a:
            return None
        view = dict(a)
        view["recipients"] = [dict(r) for r in self.rows(
            "SELECT name,number,status,attempts,updated,note FROM recipient WHERE alarm_id=? ORDER BY name", alarm_id)]
        return view
