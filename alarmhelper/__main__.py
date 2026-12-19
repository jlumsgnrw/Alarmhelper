"""Start: python -m alarmhelper"""
import asyncio
import logging
import logging.handlers
import sys
import time

from . import config
from .audio import Audio
from .db import Database
from .divera import Divera
from .engine import Engine
from .ivr import Menu
from .mail import Mailer
from .server import WebServer
from .telephony import create
from .web import Web

log = logging.getLogger("alarmhelper")


async def cleanup_once(engine, divera=None):
    """Jeder Schritt für sich: eine nicht erreichbare Anlage darf die übrigen nicht verhindern."""
    limit = time.time() - engine.cfg["retention"]["days"] * 86400

    async def forget_divera():
        engine.db.run("DELETE FROM divera_seen WHERE seen<?", limit)

    async def old_files():
        for path in engine.audio.dir.iterdir():
            if path.suffix in (".wav", ".tmp", ".part") and path.stat().st_mtime < limit:
                path.unlink()

    async def compare_names():
        if divera and divera.cfg["accesskey"]:
            await divera.refresh_names()

    # Zuerst die Ansagen: sie werden für den nächsten Alarm gebraucht.
    for name, step in (("Ansagen vorbereiten", engine.audio.prepare),
                       ("alte Alarme löschen", lambda: engine.delete_finished(older_than=limit)),
                       ("verwaiste Aufnahmen löschen", engine.sweep_recordings),
                       ("DIVERA-Merkliste kürzen", forget_divera),
                       ("alte Dateien löschen", old_files),
                       ("DIVERA-Namen abgleichen", compare_names)):
        try:
            await step()
        except Exception:
            log.exception("Aufräumen: %s fehlgeschlagen", name)


async def cleanup(engine, divera=None):
    """Löscht täglich alles, was älter als die Aufbewahrungsfrist ist."""
    while True:
        await cleanup_once(engine, divera)
        await asyncio.sleep(86400)


async def main():
    cfg = config.load()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(), logging.handlers.TimedRotatingFileHandler(
            cfg["data_dir"] / "alarmhelper.log", when="D", backupCount=cfg["retention"]["days"], encoding="utf-8")])
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    telephony = create(cfg)

    db = Database(cfg["data_dir"] / "alarmhelper.db")
    engine = Engine(cfg, db, Audio(cfg), telephony, Mailer(cfg))
    menu = Menu(engine)
    telephony.on_incoming = menu.handle

    divera = Divera(engine)
    engine.update_answers = divera.update_answers
    server = WebServer()
    try:
        await server.start(Web(engine, divera, server, menu).app(), cfg["web"]["host"], cfg["web"]["port"])
    except OSError as e:
        await server.stop()
        log.error("Port %s auf %s lässt sich nicht öffnen: %s", cfg["web"]["port"], cfg["web"]["host"], e)
        raise SystemExit(
            f"Der Port {cfg['web']['port']} ist belegt oder von Windows gesperrt. Anderen Port einstellen:\n"
            f"    python -m alarmhelper --port 8123\n(oder in {cfg['data_dir'] / 'config.toml'})") from None
    db.api_token()
    await telephony.start()
    await divera.start()
    log.info("Weboberfläche: http://127.0.0.1:%s  (%s)", cfg["web"]["port"], telephony.status())
    reports = asyncio.create_task(engine.report_loop())
    try:
        await cleanup(engine, divera)
    finally:
        reports.cancel()
        await divera.stop()
        await engine.telephony.close()  # kann in den Einstellungen getauscht worden sein
        await server.stop()


def set_port(port: str):
    """python -m alarmhelper --port 8123: für den Fall, dass die Weboberfläche nicht startet."""
    cfg = config.load()
    web_cfg = cfg["web"]
    url = web_cfg["public_url"]
    if url.endswith(f":{web_cfg['port']}"):
        url = url.rsplit(":", 1)[0] + f":{port}"
    host, number, url = config.check_web(web_cfg["host"], port, url)
    config.save_section(cfg["data_dir"], "web", {"port": number, "public_url": url})
    print(f"Port {number} gespeichert in {cfg['data_dir'] / 'config.toml'}")


if __name__ == "__main__":  # beim Import (Tests) darf nichts starten
    if len(sys.argv) == 3 and sys.argv[1] == "--port":
        set_port(sys.argv[2])
    else:
        try:
            asyncio.run(main())
        except KeyboardInterrupt:
            pass
