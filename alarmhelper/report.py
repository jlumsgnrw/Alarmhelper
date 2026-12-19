"""Auswertung eines Alarms: zählen und sortieren, für Webseite, API, E-Mail und PDF gleich."""
import json
import re

from .mail import LABELS

# Reihenfolge in Listen: Zusagen oben, Absagen unten.
ORDER = ("yes", "open", "divera", "lost", "no", "optout", "aborted", "skipped")
CHOICES = {"yes": "kommt", "no": "kommt nicht", "ignore": "nicht zählen"}


def eta_minutes(status: str):
    """Eintreffzeit aus dem Statusnamen, z. B. "Eintreffen Wache < 1 Stunde" -> 60."""
    match = re.search(r"(\d+)\s*(min|stunde|std|h\b)", status, re.IGNORECASE)
    if not match:
        return None
    return int(match[1]) * (1 if match[2].lower() == "min" else 60)


def default_choice(status: str) -> str:
    name = status.casefold()
    if "keine zeit" in name or "nicht" in name:
        return "no"
    if eta_minutes(status) is not None or "komme" in name or "eintreffen" in name:
        return "yes"
    return "ignore"


def mapping(db) -> dict:
    """Vom Benutzer gewählte Zuordnung: DIVERA-Status -> yes / no / ignore."""
    return json.loads(db.get("divera_mapping") or "{}")


def evaluate(view: dict, chosen: dict, count_divera: bool) -> dict:
    """Ergänzt je Person Kategorie und Anzeigetext, sortiert und zählt."""
    people = []
    for person in view["recipients"]:
        p = dict(person)
        status, note = p["status"], p.get("note") or ""
        p["answer"] = f"DIVERA: {note or 'geantwortet'}" if status == "divera_antwort" else LABELS.get(status, status)
        if status == "divera_antwort":
            choice = chosen.get(note) or default_choice(note) if count_divera else "ignore"
            p["cat"] = choice if choice != "ignore" else "divera"
        else:
            p["cat"] = {"zugesagt": "yes", "abgesagt": "no", "nicht_erreicht": "lost", "abgemeldet": "optout",
                        "abgebrochen": "aborted", "uebersprungen": "skipped"}.get(status, "open")
        eta = eta_minutes(note) if p["cat"] == "yes" else None
        p["eta"] = eta
        people.append(p)
    people.sort(key=lambda p: (ORDER.index(p["cat"]), p["eta"] if p["eta"] is not None else 10 ** 6,
                               p["name"].casefold()))
    counts = {cat: sum(p["cat"] == cat for p in people) for cat in ORDER}
    counts["total"] = len(people)
    etas = {}
    for p in people:  # bereits nach Eintreffzeit sortiert
        if p["cat"] == "yes" and p["status"] == "divera_antwort":
            etas[p["note"]] = etas.get(p["note"], 0) + 1
    return {**view, "recipients": people, "counts": counts, "etas": list(etas.items())}


def view(db, cfg, alarm_id):
    raw = db.alarm_view(alarm_id)
    return evaluate(raw, mapping(db), cfg["divera"]["count_answers"]) if raw else None
