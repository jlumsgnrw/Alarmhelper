"""Anbindung an Asterisk/FreePBX über ARI (REST + WebSocket)."""
import asyncio
import json
import logging
import uuid

import aiohttp

from .telephony import Call, CallFailed, Hangup, Telephony

log = logging.getLogger("ari")
APP = "alarmhelper"


class AriCall(Call):
    def __init__(self, ari, channel_id):
        super().__init__()
        self.ari, self.id = ari, channel_id
        self.answered = asyncio.get_running_loop().create_future()
        self.playback_id = None

    async def _play(self, media):
        kind, _, name = media.partition(":")
        uri = f"recording:{name}" if kind == "rec" else f"sound:{self.ari.media_url}/media/{name}"
        self.playback_id = uuid.uuid4().hex
        done = self.ari.expect("play:" + self.playback_id)
        await self.ari.request("POST", f"/channels/{self.id}/play/{self.playback_id}", media=uri)
        playback = await asyncio.wait_for(done, 300)
        if playback.get("state") == "failed":
            log.error("Asterisk konnte %s nicht abspielen. Erreicht die FreePBX die public_url?", uri)

    async def _stop(self):
        await self.ari.request("DELETE", f"/playbacks/{self.playback_id}", ignore=(404,))

    async def record(self, max_seconds):
        name = "ah-" + uuid.uuid4().hex
        done = self.ari.expect("rec:" + name)
        await self.ari.request("POST", f"/channels/{self.id}/record", name=name, format="wav",
                               maxDurationSeconds=max_seconds, maxSilenceSeconds=8,
                               beep="true", terminateOn="#", ifExists="overwrite")
        await self._first(done, self.hung.wait(), timeout=max_seconds + 15)
        if self.hung.is_set():
            await self.ari.delete_recording("rec:" + name)
            raise Hangup()
        if not done.done() or done.cancelled():
            return None
        info = done.result()
        if info.get("state") != "done" or info.get("talking_duration", info.get("duration", 1)) == 0:
            return None
        return "rec:" + name

    async def hangup(self):
        if not self.hung.is_set():
            try:
                await self.ari.request("DELETE", f"/channels/{self.id}", ignore=(404,))
            except Exception:
                log.warning("Auflegen fehlgeschlagen", exc_info=True)
        self.mark_hung()
        self.ari.calls.pop(self.id, None)


class AriTelephony(Telephony):
    def __init__(self, cfg):
        self.cfg = cfg["ari"]
        self.media_url = cfg["web"]["public_url"].rstrip("/")
        self.base = self.cfg["url"].rstrip("/") + "/ari"
        self.calls: dict[str, AriCall] = {}
        self.waiting: dict[str, asyncio.Future] = {}
        self.connected = False
        self.error = ""
        self.session = None
        self.tasks = set()

    def status(self):
        return "Echtbetrieb - " + ("mit FreePBX verbunden" if self.connected else "KEINE VERBINDUNG zur FreePBX")

    async def start(self):
        self.session = aiohttp.ClientSession(auth=aiohttp.BasicAuth(self.cfg["user"], self.cfg["password"]),
                                             timeout=aiohttp.ClientTimeout(total=15))
        self._spawn(self._listen())

    async def close(self):
        for task in list(self.tasks):
            task.cancel()
        if self.session:
            await self.session.close()

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def request(self, method, path, ignore=(), **params):
        async with self.session.request(method, self.base + path, params=params or None) as response:
            if response.status >= 400 and response.status not in ignore:
                raise RuntimeError(f"ARI {method} {path}: {response.status} {await response.text()}")

    def expect(self, key):
        future = self.waiting[key] = asyncio.get_running_loop().create_future()
        future.add_done_callback(lambda _: self.waiting.pop(key, None))
        return future

    async def _listen(self):
        url = self.base + "/events"
        while True:
            try:
                async with self.session.ws_connect(url, params={"app": APP}, heartbeat=20) as ws:
                    self.connected, self.error = True, ""
                    log.info("Mit ARI verbunden")
                    async for message in ws:
                        if message.type == aiohttp.WSMsgType.TEXT:
                            try:
                                self.handle(json.loads(message.data))
                            except Exception:
                                log.exception("Ereignis konnte nicht verarbeitet werden")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.error = str(e)
                log.error("ARI-Verbindung fehlgeschlagen: %s", e)
            self.connected = False
            for call in list(self.calls.values()):
                self._ended(call, "fehler")
            await asyncio.sleep(3)

    def _ended(self, call, reason):
        call.mark_hung()
        if not call.answered.done():
            call.answered.set_exception(CallFailed(reason))
        self.calls.pop(call.id, None)

    def handle(self, event):
        kind = event.get("type")
        if kind in ("PlaybackFinished", "RecordingFinished", "RecordingFailed"):
            if kind == "PlaybackFinished":
                info, key = event["playback"], "play:" + event["playback"]["id"]
            else:
                info, key = event["recording"], "rec:" + event["recording"]["name"]
            future = self.waiting.get(key)
            if future and not future.done():
                future.set_result(info)
            return
        channel = event.get("channel") or {}
        call = self.calls.get(channel.get("id"))
        if kind == "StasisStart":
            if event.get("args", [""])[0] == "in":
                call = self.calls[channel["id"]] = AriCall(self, channel["id"])
                call.answered.set_result(None)
                self._spawn(self._incoming(call))
            elif call and not call.answered.done():
                call.answered.set_result(None)
        elif not call:
            return
        elif kind == "ChannelDtmfReceived":
            call.push_digit(event["digit"])
        elif kind == "ChannelDestroyed":
            cause = event.get("cause")
            self._ended(call, "besetzt" if cause == 17 else
                        "keine_antwort" if cause in (16, 18, 19, 21) else "fehler")
        elif kind == "StasisEnd":
            self._ended(call, "keine_antwort")

    async def _incoming(self, call):
        try:
            await self.request("POST", f"/channels/{call.id}/answer")
            await asyncio.sleep(0.5)
            await self.on_incoming(call)
        except Exception:
            log.exception("Eingehender Anruf fehlgeschlagen")
            await call.hangup()

    async def originate(self, number, ring_timeout):
        if not self.connected:
            raise CallFailed("fehler")
        channel_id = "ah-" + uuid.uuid4().hex
        call = self.calls[channel_id] = AriCall(self, channel_id)
        params = {"endpoint": self.cfg["endpoint"].format(number=number), "app": APP, "appArgs": "out",
                  "channelId": channel_id, "timeout": ring_timeout}
        if self.cfg["caller_id"]:
            params["callerId"] = self.cfg["caller_id"]
        try:
            await self.request("POST", "/channels", **params)
            await asyncio.wait_for(asyncio.shield(call.answered), ring_timeout + 10)
        except CallFailed:
            raise
        except TimeoutError:
            await call.hangup()
            raise CallFailed("keine_antwort") from None
        except asyncio.CancelledError:
            await call.hangup()  # Alarm abgebrochen: nicht weiterklingeln
            raise
        except Exception as e:
            log.error("Anruf konnte nicht gestartet werden: %s", e)
            await call.hangup()
            raise CallFailed("fehler") from None
        return call

    async def delete_recording(self, media):
        if not media.startswith("rec:"):
            return
        try:
            await self.request("DELETE", f"/recordings/stored/{media.partition(':')[2]}", ignore=(404,))
        except Exception:
            log.warning("Aufnahme konnte nicht gelöscht werden", exc_info=True)
