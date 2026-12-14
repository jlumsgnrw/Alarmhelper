"""E-Mail-Zusammenfassung nach Abschluss eines Alarms."""
import asyncio
import logging
import smtplib
import ssl
import time
from email.message import EmailMessage

import certifi

log = logging.getLogger("mail")

LABELS = {
    "wartet": "wartet", "wartet_divera": "wartet auf Rückmeldung in DIVERA",
    "divera_antwort": "hat in DIVERA geantwortet", "ruft_an": "wird angerufen", "im_gespraech": "abgenommen, wartet auf Taste",
    "zugesagt": "kommt", "abgesagt": "kommt nicht", "nicht_erreicht": "nicht erreicht",
    "besetzt": "besetzt, neuer Versuch folgt", "keine_antwort": "nicht abgenommen, neuer Versuch folgt",
    "ohne_antwort": "keine Taste (Mailbox?), neuer Versuch folgt", "fehler": "Fehler, neuer Versuch folgt",
    "uebersprungen": "übersprungen (Testbetrieb)", "abgebrochen": "abgebrochen",
    "abgemeldet": "hat sich abgemeldet (99)",
}


class Mailer:
    def __init__(self, cfg):
        self.cfg = cfg["mail"]

    def build(self, alarm) -> EmailMessage:
        people = alarm["recipients"]
        coming = sum(p["status"] == "zugesagt" for p in people)
        msg = EmailMessage()
        msg["Subject"] = f"Alarm {alarm['id']}: {coming} von {len(people)} kommen"
        msg["From"] = self.cfg["sender"] or self.cfg["user"]
        msg["To"] = ", ".join(self.cfg["recipients"])
        lines = [
            f"Ausgelöst: {time.strftime('%d.%m.%Y %H:%M', time.localtime(alarm['created']))} ({alarm['source']})",
            f"Gruppen: {alarm['groups']}",
            f"Nachricht: {alarm['text'] or 'Sprachaufnahme'}",
            f"Status: {alarm['status']}", "",
        ]
        lines += [f"{p['name']}: " + (f"DIVERA: {p['note']}" if p.get("note") else LABELS.get(p['status'], p['status']))
                  for p in people]
        msg.set_content("\n".join(lines))
        return msg

    def _send(self, msg):
        with smtplib.SMTP(self.cfg["host"], self.cfg["port"], timeout=20) as smtp:
            if self.cfg["starttls"]:
                # Windows lädt Stammzertifikate erst bei Bedarf nach, Python merkt davon nichts.
                context = ssl.create_default_context()
                context.load_verify_locations(certifi.where())
                smtp.starttls(context=context)
            if self.cfg["user"]:
                smtp.login(self.cfg["user"], self.cfg["password"])
            smtp.send_message(msg)

    async def summary(self, alarm):
        if not self.cfg["host"] or not self.cfg["recipients"]:
            return
        try:
            await asyncio.to_thread(self._send, self.build(alarm))
        except Exception:
            log.exception("E-Mail konnte nicht gesendet werden")
