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
        """alarm: Ergebnis von report.evaluate (ohne wird ohne DIVERA-Anrechnung ausgewertet)."""
        from . import pdf, report
        if "counts" not in alarm:
            alarm = report.evaluate(alarm, {}, False)
        counts = alarm["counts"]
        msg = EmailMessage()
        msg["Subject"] = f"Alarm {alarm['id']}: {counts['yes']} von {counts['total']} kommen"
        msg["From"] = self.cfg["sender"] or self.cfg["user"]
        msg["To"] = ", ".join(self.cfg["recipients"])
        lines = [
            f"Ausgelöst: {time.strftime('%d.%m.%Y %H:%M', time.localtime(alarm['created']))} ({alarm['source']})",
            f"Gruppen: {alarm['groups']}",
            f"Nachricht: {alarm['text'] or 'Sprachaufnahme'}",
            f"Status: {alarm['status']}", "",
            f"Kommen: {counts['yes']}, kommen nicht: {counts['no']}, offen: {counts['open']}, "
            f"nicht erreicht: {counts['lost']}, gesamt: {counts['total']}",
        ]
        lines += [f"  davon {status}: {number}" for status, number in alarm["etas"]]
        lines += [""] + [f"{p['name']}: {p['answer']}" for p in alarm["recipients"]]
        msg.set_content("\n".join(lines))
        msg.add_attachment(pdf.alarm_report(alarm), maintype="application", subtype="pdf",
                           filename=pdf.filename(alarm))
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
