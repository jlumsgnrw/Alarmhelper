"""Alarmbericht als PDF, ohne Zusatzpaket (A4, Helvetica). Enthält bewusst keine Rufnummern."""
import time

WIDTH, HEIGHT, LEFT, RIGHT, TOP, BOTTOM = 595, 842, 50, 545, 792, 60
STATUS = {"laeuft": "läuft", "abgeschlossen": "abgeschlossen", "abgebrochen": "abgebrochen",
          "unterbrochen": "unterbrochen", "fehler": "Fehler"}
COLORS = {"yes": "0.12 0.48 0.24", "no": "0.70 0.15 0.12", "lost": "0.70 0.15 0.12", "divera": "0.12 0.37 0.68",
          "open": "0.58 0.38 0", "optout": "0.70 0.15 0.12"}


def wrap(text: str, size: float, width: float) -> list:
    """Umbruch nach geschätzter Breite (Helvetica im Mittel etwa halbe Schriftgröße je Zeichen)."""
    limit = max(int(width / (size * 0.52)), 8)
    lines = []
    for part in str(text).splitlines() or [""]:
        line = ""
        for word in part.split():
            while len(word) > limit:
                lines, word, line = lines + ([line] if line else []) + [word[:limit]], word[limit:], ""
            if line and len(line) + 1 + len(word) > limit:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    return lines


class Page:
    def __init__(self):
        self.pages, self.y = [[]], TOP

    @staticmethod
    def _line(x, y, text, size, bold, color) -> bytes:
        data = str(text).encode("cp1252", "replace")
        data = data.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        return f"BT /F{2 if bold else 1} {size} Tf {color} rg {x:.0f} {y:.0f} Td (".encode() + data + b") Tj ET"

    def text(self, x, text, size=10, bold=False, color="0 0 0"):
        self.pages[-1].append(self._line(x, self.y, text, size, bold, color))

    def box(self, x, y, width, height, color):
        self.pages[-1].append(f"{color} rg {x:.0f} {y:.0f} {width:.0f} {height:.0f} re f".encode())

    def down(self, amount):
        self.y -= amount

    def need(self, amount, header=None):
        if self.y - amount < BOTTOM:
            self.pages.append([])
            self.y = TOP
            if header:
                header()

    def render(self) -> bytes:
        total = len(self.pages)
        objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
                   b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"]
        kids = []
        for number, content in enumerate(self.pages, start=1):
            content = content + [
                self._line(LEFT, 36, f"Alarmhelper - erstellt am {time.strftime('%d.%m.%Y %H:%M')}", 8, False, "0.4 0.4 0.4"),
                self._line(RIGHT - 60, 36, f"Seite {number} von {total}", 8, False, "0.4 0.4 0.4")]
            stream = b"\n".join(content)
            page_id = len(objects) + 1
            kids.append(f"{page_id} 0 R")
            objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] "
                           f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {page_id + 1} 0 R >>".encode())
            objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {total} >>".encode()
        out, offsets = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"), []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
        out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return bytes(out)


def filename(alarm: dict) -> str:
    return f"Alarm-{alarm['id']}-{time.strftime('%Y-%m-%d', time.localtime(alarm['created']))}.pdf"


def alarm_report(alarm: dict) -> bytes:
    """alarm: Ergebnis von report.evaluate."""
    page = Page()
    page.text(LEFT, f"Alarm {alarm['id']}", 20, True)
    page.down(20)
    created = time.strftime("%d.%m.%Y %H:%M", time.localtime(alarm["created"]))
    for line in wrap(f"{created} Uhr - {alarm['source']} - {STATUS.get(alarm['status'], alarm['status'])}", 10, 495):
        page.text(LEFT, line, 10, color="0.4 0.4 0.4")
        page.down(14)
    for line in wrap(f"Gruppen: {alarm['groups']}", 10, 495):
        page.text(LEFT, line, 10, color="0.4 0.4 0.4")
        page.down(14)
    page.down(8)
    for line in wrap(alarm["text"] or "Sprachaufnahme vom Anrufer", 13, 495):
        page.need(18)
        page.text(LEFT, line, 13)
        page.down(18)
    page.down(16)

    c = alarm["counts"]
    boxes = [("kommen", c["yes"], "yes"), ("kommen nicht", c["no"], "no"), ("offen", c["open"], "open"),
             ("nicht erreicht", c["lost"], "lost")]
    boxes += [("DIVERA geantwortet", c["divera"], "divera")] if c["divera"] else []
    boxes += [("gesamt", c["total"], "")]
    page.need(50)
    for i, (label, value, cat) in enumerate(boxes):
        x = LEFT + i * (495 // len(boxes))
        page.text(x, value, 22, True, COLORS.get(cat, "0 0 0"))
        page.y -= 14
        page.text(x, label, 8, color="0.4 0.4 0.4")
        page.y += 14
    page.down(34)
    for status, number in alarm["etas"]:
        page.need(14)
        page.text(LEFT, f"davon {status}: {number}", 10)
        page.down(14)
    page.down(10)

    def header():
        page.text(LEFT, "Name", 9, True)
        page.text(230, "Rückmeldung", 9, True)
        page.text(495, "Stand", 9, True)
        page.box(LEFT, page.y - 6, RIGHT - LEFT, 0.8, "0.4 0.4 0.4")
        page.down(20)

    page.need(60)
    header()
    for person in alarm["recipients"]:
        names, answers = wrap(person["name"], 10, 170), wrap(person["answer"], 10, 250)
        rows = max(len(names), len(answers))
        page.need(rows * 13 + 6, header)
        page.box(LEFT - 8, page.y - (rows - 1) * 13 - 2, 3, rows * 13 - 2, COLORS.get(person["cat"], "0.6 0.6 0.6"))
        page.text(495, time.strftime("%H:%M", time.localtime(person["updated"])), 10)
        for i in range(rows):
            if i < len(names):
                page.text(LEFT, names[i], 10)
            if i < len(answers):
                page.text(230, answers[i], 10)
            page.down(13)
        page.down(5)
    return page.render()
