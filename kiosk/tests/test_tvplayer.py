"""Tests for the TV player (kiosk/tvplayer.py, decision 0032), without mpv or a real Jellyfin.

mpv is replaced by FakeMpv (it records commands and answers like mpv's IPC does), the admin
service by FakeAdmin, and Jellyfin by a small aiohttp app that speaks the parts of its API the
player uses. Run: python kiosk/tests/test_tvplayer.py (needs aiohttp).
"""
import asyncio
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

from aiohttp import web, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="tvplayer-"))
import tvplayer  # noqa: E402
import logging  # noqa: E402
logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

H = {"X-AirplaneMode": "1"}
FILE = "/drop/api/files/0123456789abcdef"
ITEM = "406308cd1a791384299b96e9014e0f38"


class FakeMpv:
    """Stands in for tvplayer.Mpv: records what the player asks and reports back like mpv."""
    instances = []

    def __init__(self, on_event):
        self.on_event = on_event
        self.started = []
        self.sent = []
        self.running = False
        FakeMpv.instances.append(self)

    async def start(self, url, title, start=0.0, volume=None, extra=()):
        self.started.append({"url": url, "title": title, "start": start, "volume": volume, "extra": list(extra)})
        self.running = True
        await self.on_event("prop", ("track-list", [
            {"id": 1, "type": "audio", "lang": "eng", "title": "English", "codec": "aac"},
            {"id": 2, "type": "audio", "lang": "fra", "title": "Français", "codec": "aac"},
            {"id": 1, "type": "sub", "lang": "eng", "codec": "subrip"}]))
        await self.on_event("prop", ("duration", 90.0))
        await self.on_event("prop", ("time-pos", float(start)))

    async def send(self, command):
        self.sent.append(command)
        if command[:2] == ["set_property", "pause"]:
            await self.on_event("prop", ("pause", command[2]))
        elif command[0] == "seek":
            await self.on_event("prop", ("time-pos", float(command[1])))
            await self.on_event("seek", {})
        elif command[:2] == ["set_property", "volume"]:
            await self.on_event("prop", ("volume", command[2]))
        elif command[:2] in (["set_property", "aid"], ["set_property", "sid"]):
            await self.on_event("prop", (command[1], command[2] if command[2] != "no" else False))
        return {"error": "success"}

    async def stop(self):
        self.running = False

    async def finish(self):
        """The film ended: mpv exits by itself."""
        self.running = False
        await self.on_event("exit", 0)


class FakeAdmin:
    def __init__(self):
        self.admin_cookie = "a" * 32
        self.showing = True

    async def whois(self, request):
        if request.headers.get("X-Forwarded-For") == "192.168.2.163":
            return {"id": "abcd1234abcd1234", "name": "Sam", "avatar": "🦊"}
        return None

    async def is_admin(self, request):
        return request.cookies.get("am_admin") == self.admin_cookie

    async def tv_out(self):
        return {"show": self.showing, "page": "/tv/screen?addr=192.168.2.1:8080", "tz": "Europe/Lisbon",
                "app": None, "quiet": {"on": False, "from": "23:00", "to": "07:00", "now": False}}

    async def clear_app(self):
        self.cleared = getattr(self, "cleared", 0) + 1
        return True


def fake_jellyfin(log, transcode=False):
    """Just enough of Jellyfin's API. `log` collects (method, path, body) in order."""
    app = web.Application()
    app["sockets"] = []

    async def auth(request):
        body = await request.json()
        log.append(("POST", "/Users/AuthenticateByName", body))
        if body.get("Pw") != "travel-pass":
            return web.json_response({}, status=401)
        assert 'DeviceId="airplanemode-' in request.headers["Authorization"]
        return web.json_response({"AccessToken": "tok-123", "User": {"Id": "user-1", "Name": "Traveller"}})

    def need_token(request):
        a = request.headers.get("Authorization", "")
        if 'Token="tok-123"' not in a:
            raise web.HTTPUnauthorized()

    async def record(request):
        need_token(request)
        body = await request.json() if request.can_read_body else None
        log.append((request.method, request.path, body))
        return web.Response(status=204)

    async def socket(request):
        assert request.query["api_key"] == "tok-123" and request.query["deviceId"].startswith("airplanemode-")
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        app["sockets"].append(ws)
        await ws.send_str(json.dumps({"MessageType": "ForceKeepAlive", "Data": 60}))
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                log.append(("WS", json.loads(msg.data).get("MessageType"), None))
        return ws

    async def items(request):
        need_token(request)
        assert request.query["ids"] == ITEM and request.query["userId"] == "user-1"
        return web.json_response({"Items": [{"Id": ITEM, "Name": "Test Film", "MediaType": "Video"}]})

    async def playback_info(request):
        need_token(request)
        body = await request.json()
        log.append(("POST", request.path, body))
        streams = [{"Index": 0, "Type": "Video"}, {"Index": 1, "Type": "Audio"}, {"Index": 2, "Type": "Audio"},
                   {"Index": 3, "Type": "Subtitle"},
                   {"Index": 4, "Type": "Subtitle", "IsExternal": True, "DeliveryUrl": "/Videos/x/Subtitles/4/Stream.srt"}]
        src = {"Id": "src-1", "MediaStreams": streams, "DefaultAudioStreamIndex": 1, "DefaultSubtitleStreamIndex": -1,
               "SupportsDirectStream": not transcode}
        if transcode:
            src["TranscodingUrl"] = f"/videos/{ITEM}/master.m3u8?MediaSourceId=src-1&VideoCodec=h264"
        return web.json_response({"MediaSources": [src], "PlaySessionId": "ps-1"})

    app.router.add_post("/Users/AuthenticateByName", auth)
    app.router.add_post("/Sessions/Capabilities/Full", record)
    app.router.add_post("/Sessions/Playing", record)
    app.router.add_post("/Sessions/Playing/Progress", record)
    app.router.add_post("/Sessions/Playing/Stopped", record)
    app.router.add_post("/Sessions/Logout", record)
    app.router.add_delete("/Videos/ActiveEncodings", record)
    app.router.add_get("/socket", socket)
    app.router.add_get("/Items", items)
    app.router.add_post(f"/Items/{ITEM}/PlaybackInfo", playback_info)
    return app


async def until(cond, what, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


async def make_client(tmp, admin=None):
    hub = tvplayer.Hub()
    player = tvplayer.Player(hub, mpv_cls=FakeMpv)
    admin = admin or FakeAdmin()
    app = tvplayer.make_app(admin=admin, player=player, hub=hub, watch_tv=False, jellyfin_path=tmp / "jellyfin.json")
    client = TestClient(TestServer(app))
    await client.start_server()
    hub.ready = True
    return client, hub, player, admin


# ------------------------------------------------------------------------------------------
async def t_play_from_a_phone(tmp):
    c, hub, player, _ = await make_client(tmp)
    try:
        r = await c.post("/api/tv/play", json={"path": FILE, "title": "Film"})
        assert r.status == 403, r.status                                          # no header
        for bad in ["http://evil.example/x.mp4", "/drop/api/files/../../etc", "/admin/", FILE + "?x=1", 5]:
            r = await c.post("/api/tv/play", json={"path": bad}, headers=H)
            assert r.status == 400, (bad, r.status)
        hub.ready = False
        r = await c.post("/api/tv/play", json={"path": FILE}, headers=H)
        assert r.status == 409 and "isn't on" in (await r.json())["detail"]
        hub.ready = True
        r = await c.post("/api/tv/play", json={"path": FILE, "title": "  A\x00 Film  ", "start": 12},
                         headers={**H, "X-Forwarded-For": "192.168.2.163"})
        d = await r.json()
        assert r.status == 200, d
        p = d["playing"]
        assert p["title"] == "A Film" and p["source"] == "drop" and p["by"]["name"] == "Sam", p
        assert [t["id"] for t in p["audio"]] == [1, 2] and p["duration"] == 90.0
        mpv = FakeMpv.instances[-1]
        assert mpv.started[-1]["url"] == "http://proxy" + FILE and mpv.started[-1]["start"] == 12
        # someone without a name
        d = await (await c.post("/api/tv/play", json={"path": FILE}, headers=H)).json()
        assert d["playing"]["by"]["name"] == "Someone"
    finally:
        await c.close()


async def t_remote(tmp):
    c, hub, player, _ = await make_client(tmp)
    try:
        r = await c.post("/api/tv/control", json={"type": "pause"}, headers=H)
        assert r.status == 409                                                    # nothing playing
        await c.post("/api/tv/play", json={"path": FILE}, headers=H)
        mpv = FakeMpv.instances[-1]

        async def ctl(**body):
            r = await c.post("/api/tv/control", json=body, headers=H)
            return r.status, await r.json()

        s, d = await ctl(type="pause")
        assert s == 200 and d["playing"]["paused"] is True, d
        s, d = await ctl(type="seek", value=40)
        assert d["playing"]["pos"] == 40.0, d
        s, d = await ctl(type="skip", value=-10)
        assert mpv.sent[-1] == ["seek", -10.0, "relative"]
        s, d = await ctl(type="volume", value=250)
        assert d["playing"]["volume"] == 100                                      # clamped
        s, d = await ctl(type="audio", value=2)
        assert d["playing"]["aid"] == 2
        s, d = await ctl(type="sub", value=1)
        assert d["playing"]["sid"] == 1
        s, d = await ctl(type="sub", value=0)
        assert d["playing"]["sid"] is None and mpv.sent[-1] == ["set_property", "sid", "no"]
        for bad in [dict(type="audio", value=7), dict(type="audio", value="1"), dict(type="seek", value="x"),
                    dict(type="seek", value=float("nan")), dict(type="explode")]:
            s, d = await ctl(**bad)
            assert s == 400, (bad, s, d)
        r = await c.post("/api/tv/control", json={"type": "pause"})
        assert r.status == 403
        s, d = await ctl(type="stop")
        assert s == 200 and d["playing"] is None and not mpv.running
    finally:
        await c.close()


async def t_long_poll(tmp):
    c, hub, player, _ = await make_client(tmp)
    try:
        v = (await (await c.get("/api/tv/state")).json())["v"]
        waiting = asyncio.create_task(c.get(f"/api/tv/state?since={v}"))
        await asyncio.sleep(0.2)
        assert not waiting.done()                                                 # nothing changed yet
        await c.post("/api/tv/play", json={"path": FILE, "title": "Film"}, headers=H)
        d = await (await asyncio.wait_for(waiting, 2)).json()
        assert d["v"] > v and d["playing"]["title"] == "Film"
        await FakeMpv.instances[-1].finish()                                      # the film ends
        d = await (await c.get("/api/tv/state")).json()
        assert d["playing"] is None
    finally:
        await c.close()


async def t_jellyfin(tmp, transcode=False):
    log = []
    jf = TestServer(fake_jellyfin(log, transcode))
    await jf.start_server()
    server = str(jf.make_url("")).rstrip("/")
    c, hub, player, admin = await make_client(tmp)
    cookie = {"Cookie": f"am_admin={admin.admin_cookie}"}
    try:
        r = await c.put("/api/tv/jellyfin", json={"server": server, "user": "traveller", "password": "travel-pass"}, headers=H)
        assert r.status == 401                                                    # not the admin
        assert (await c.get("/api/tv/jellyfin")).status == 401
        for bad in [{"server": "file:///etc/passwd"}, {"server": "http://x y"}, {"server": server, "user": ""},
                    {"server": server, "user": "t", "max_mbps": "lots"}]:
            r = await c.put("/api/tv/jellyfin", json={"user": "traveller", "password": "p", **bad}, headers={**H, **cookie})
            assert r.status == 400, (bad, r.status)
        r = await c.put("/api/tv/jellyfin", json={"server": server, "user": "traveller", "password": "nope"}, headers={**H, **cookie})
        assert r.status == 400 and "didn't accept" in (await r.json())["detail"]
        r = await c.put("/api/tv/jellyfin", json={"server": server + "/", "user": "traveller", "password": "travel-pass",
                                                  "max_mbps": 4 if transcode else 20}, headers={**H, **cookie})
        d = await r.json()
        assert r.status == 200 and d["server"] == server and d["user"] == "Traveller", d
        saved = tmp / "jellyfin.json"
        text = saved.read_text()
        assert "tok-123" in text and "travel-pass" not in text                   # the token, never the password
        if os.name != "nt":
            assert stat.S_IMODE(saved.stat().st_mode) == 0o600
        await until(lambda: hub.jellyfin, "the websocket")
        assert hub.jellyfin == {"user": "Traveller", "server": server}
        caps = [e for e in log if e[1] == "/Sessions/Capabilities/Full"]
        assert len(caps) == 2 and caps[0][2]["SupportsMediaControl"] is True     # before and after the socket
        ws = jf.app["sockets"][-1]

        # "Play on" from the Jellyfin app, 30 s in, French audio
        await ws.send_str(json.dumps({"MessageType": "Play", "Data": {
            "ItemIds": [ITEM, ITEM], "PlayCommand": "PlayNow", "StartPositionTicks": 300_000_000, "AudioStreamIndex": 2}}))
        await until(lambda: player.now and player.now["source"] == "jellyfin" and player.now["started"], "Jellyfin playback")
        mpv = FakeMpv.instances[-1]
        st = mpv.started[-1]
        assert st["title"] == "Test Film" and st["start"] == 30.0, st
        info = next(e for e in log if e[1].endswith("/PlaybackInfo"))[2]
        assert info["StartTimeTicks"] == 300_000_000 and info["AudioStreamIndex"] == 2
        assert info["MaxStreamingBitrate"] == (4 if transcode else 20) * 1_000_000
        if transcode:
            assert st["url"].startswith(server + f"/videos/{ITEM}/master.m3u8?") and "api_key=tok-123" in st["url"], st
            assert not any(a.startswith("--aid") for a in st["extra"])
        else:
            assert st["url"].startswith(f"{server}/Videos/{ITEM}/stream?static=true") and "api_key=tok-123" in st["url"]
            assert "--aid=2" in st["extra"] and "--sid=no" in st["extra"], st["extra"]
            assert any(a.startswith("--sub-file=" + server + "/Videos/x/Subtitles/4/Stream.srt?api_key=") for a in st["extra"])
        await until(lambda: any(e[1] == "/Sessions/Playing" for e in log), "the started report")
        assert player.public()["by"]["name"] == "Traveller"

        # the Jellyfin app's remote
        await ws.send_str(json.dumps({"MessageType": "Playstate", "Data": {"Command": "Pause"}}))
        await until(lambda: player.now["paused"], "pause")
        await ws.send_str(json.dumps({"MessageType": "Playstate", "Data": {"Command": "Seek", "SeekPositionTicks": 600_000_000}}))
        await until(lambda: player.now["pos"] == 60.0, "seek")
        await ws.send_str(json.dumps({"MessageType": "GeneralCommand", "Data": {"Name": "SetVolume", "Arguments": {"Volume": "40"}}}))
        await until(lambda: player.now["volume"] == 40, "volume")
        if not transcode:
            await ws.send_str(json.dumps({"MessageType": "GeneralCommand", "Data": {"Name": "SetSubtitleStreamIndex", "Arguments": {"Index": "3"}}}))
            await until(lambda: player.now["sid"] == 1, "subtitles")
        else:                                                                     # transcode: starts over with the new track
            n = len(mpv.started)
            await ws.send_str(json.dumps({"MessageType": "GeneralCommand", "Data": {"Name": "SetAudioStreamIndex", "Arguments": {"Index": "1"}}}))
            await until(lambda: len(FakeMpv.instances[-1].started) > n or FakeMpv.instances[-1] is not mpv, "restart")
            assert [e for e in log if e[1].endswith("/PlaybackInfo")][-1][2]["AudioStreamIndex"] == 1
        await until(lambda: any(e[1] == "/Sessions/Playing/Progress" for e in log), "a progress report")

        # the film ends: the next one in the queue starts, and the server hears "stopped" before "started"
        before = len([e for e in log if e[1] == "/Sessions/Playing"])
        player.now["pos"] = 89.5
        player.now["paused"] = True
        await player.mpv.finish()
        await until(lambda: len([e for e in log if e[1] == "/Sessions/Playing"]) > before, "the next item")
        order = [e[1] for e in log if e[1].startswith("/Sessions/Playing")]
        assert order[-2:] == ["/Sessions/Playing/Stopped", "/Sessions/Playing"], order
        if transcode:
            assert any(e[0] == "DELETE" and e[1] == "/Videos/ActiveEncodings" for e in log)

        # a phone's "Play on TV" replaces it; Jellyfin hears that it stopped
        await until(lambda: player.now and player.now["started"], "the next item playing")
        n = len([e for e in log if e[1] == "/Sessions/Playing/Stopped"])
        await c.post("/api/tv/play", json={"path": FILE}, headers=H)
        await until(lambda: len([e for e in log if e[1] == "/Sessions/Playing/Stopped"]) > n, "stopped report")
        assert player.now["source"] == "drop"
        # Jellyfin's remote doesn't steer what a phone started
        await ws.send_str(json.dumps({"MessageType": "Playstate", "Data": {"Command": "Stop"}}))
        await asyncio.sleep(0.2)
        assert player.now and player.now["source"] == "drop"

        # sign out: stops Jellyfin playback, logs out on the server, forgets the token
        await ws.send_str(json.dumps({"MessageType": "Play", "Data": {"ItemIds": [ITEM], "PlayCommand": "PlayNow"}}))
        await until(lambda: player.now["source"] == "jellyfin", "Jellyfin again")
        r = await c.delete("/api/tv/jellyfin", headers={**H, **cookie})
        d = await r.json()
        assert r.status == 200 and d["server"] is None and not d["connected"], d
        assert player.now is None and hub.jellyfin is None and not saved.exists()
        assert any(e[1] == "/Sessions/Logout" for e in log)
    finally:
        await c.close()
        await jf.close()


def t_track_map():
    streams = [{"Index": 0, "Type": "Video"}, {"Index": 3, "Type": "Audio"}, {"Index": 1, "Type": "Audio"},
               {"Index": 2, "Type": "Subtitle"}, {"Index": 5, "Type": "Subtitle", "IsExternal": True}]
    assert tvplayer.jf_track_map(streams, "Audio") == {1: 1, 3: 2}
    assert tvplayer.jf_track_map(streams, "Subtitle") == {2: 1}
    p = tvplayer.device_profile(8_000_000)
    assert p["MaxStreamingBitrate"] == 8_000_000 and p["TranscodingProfiles"][0]["VideoCodec"] == "h264"
    assert tvplayer.clean_title("x" * 200) == "x" * 120 and tvplayer.clean_title("\n") == "Video"


# ---------------------------------------------------------------- decision 0036
PHOTO = "/drop/api/files/00000000000000a{}"


async def t_photos(tmp):
    c, hub, player, _ = await make_client(tmp)
    try:
        items = [{"path": PHOTO.format(i), "title": f"p{i}.jpg"} for i in range(3)]
        assert (await c.post("/api/tv/photos", json={"items": items})).status == 403            # no header
        for bad in [[], [{"path": "http://evil/x.jpg"}], [{"path": FILE + "/../x"}], "x",
                    [{"path": PHOTO.format(1)}] * (tvplayer.MAX_PHOTOS + 1)]:
            r = await c.post("/api/tv/photos", json={"items": bad}, headers=H)
            assert r.status == 400, (bad if not isinstance(bad, list) or len(bad) < 5 else "too many", r.status)
        # a film is playing: photos replace it
        await c.post("/api/tv/play", json={"path": FILE, "title": "Film"}, headers=H)
        assert player.now
        r = await c.post("/api/tv/photos", json={"items": items, "start": 1, "interval": 1, "title": "Lisbon"},
                         headers={**H, "X-Forwarded-For": "192.168.2.163"})
        d = await r.json()
        assert r.status == 200 and d["playing"] is None and not player.now, d
        p = d["photos"]
        assert p["title"] == "Lisbon" and p["index"] == 1 and p["interval"] == 3 and p["by"]["name"] == "Sam", p
        assert [x["path"] for x in p["items"]] == [PHOTO.format(i) for i in range(3)]
        assert hub.busy()
        # controls
        ctl = lambda k: c.post("/api/tv/photos/control", json={"type": k}, headers=H)
        assert (await (await ctl("next")).json())["photos"]["index"] == 2
        assert (await (await ctl("next")).json())["photos"]["index"] == 0       # wraps
        assert (await (await ctl("prev")).json())["photos"]["index"] == 2
        assert (await (await ctl("pause")).json())["photos"]["paused"] is True
        assert (await (await ctl("toggle")).json())["photos"]["paused"] is False
        assert (await ctl("explode")).status == 400
        # the timer moves on by itself (interval clamped to 3 s; pretend time passes)
        tvplayer_photos = c.server.app["photos"]
        tvplayer_photos.now["interval"] = 0.05
        tvplayer_photos._restart_timer()
        await until(lambda: hub.photos and hub.photos["index"] != 2, "the slideshow to move on")
        # a film replaces the photos
        await c.post("/api/tv/play", json={"path": FILE, "title": "Film"}, headers=H)
        assert hub.photos is None and player.now
        await c.post("/api/tv/control", json={"type": "stop"}, headers=H)
        assert (await ctl("next")).status == 409                                # nothing to steer
    finally:
        await c.close()


async def t_screen_and_display(tmp):
    c, hub, player, admin = await make_client(tmp)
    try:
        r = await c.get("/api/tv/screen")
        body = await r.text()
        assert r.status == 200 and "airplanemode:tv-done" in body and r.headers["Cache-Control"] == "no-store"
        app = c.server.app
        await tvplayer.tv_tick(app, await admin.tv_out(), True, now=1000)
        d = await (await c.get("/api/tv/display")).json()
        assert d == {"on": True, "tz": "Europe/Lisbon", "busy": False}, d
        s = await (await c.get("/api/tv/state")).json()
        assert s["tv"] == {"page": "/tv/screen?addr=192.168.2.1:8080", "app": None, "quiet": False, "tz": "Europe/Lisbon"}, s
        # an app on the TV; bad pages and zones from the admin are refused
        t = await admin.tv_out()
        t["app"] = {"id": "quiz", "name": "Party Quiz", "page": "/quiz/screen", "by": {"name": "Sam", "avatar": "🦊"}}
        await tvplayer.tv_tick(app, t, True, now=1001)
        assert hub.tv["app"]["page"] == "/quiz/screen" and hub.busy()
        assert (await (await c.get("/api/tv/display")).json())["busy"] is True
        for page in ["javascript:alert(1)", "//evil.example/", "/quiz/screen\"><script>"]:
            t["app"]["page"] = page
            assert tvplayer.tv_view(t)["app"] is None, page
        assert tvplayer.tv_view({**t, "tz": "../../etc/passwd"})["tz"] == "UTC"
        assert tvplayer.tv_view({**t, "page": "http://evil/"})["page"] is None
    finally:
        await c.close()


async def t_quiet_hours(tmp):
    """Quiet hours: dark once nothing has been on for QUIET_IDLE; something to play wakes it."""
    c, hub, player, admin = await make_client(tmp)
    try:
        app = c.server.app
        cec = app["cec"]
        calls = []

        async def fake_run(*args):
            calls.append(args)
            return True
        cec.run = fake_run
        hub.cec = True
        t = await admin.tv_out()
        t["quiet"]["now"] = True
        q = tvplayer.QUIET_IDLE
        hub.last_busy = 1000.0
        await tvplayer.tv_tick(app, t, True, now=1000 + q - 1)
        assert hub.display and hub.ready
        await tvplayer.tv_tick(app, t, True, now=1000 + q + 1)
        assert not hub.display and not hub.ready
        await until(lambda: ("--to", "0", "--standby") in calls, "CEC standby")
        assert (await (await c.get("/api/tv/display")).json())["on"] is False
        # a phone plays something: the screen wakes; "cage" comes up a moment later
        saved = tvplayer.WAKE_WAIT
        tvplayer.WAKE_WAIT = 3

        async def cage_comes_up():
            await until(lambda: hub.display, "display on")
            await asyncio.sleep(0.2)
            await tvplayer.tv_tick(app, t, True)
        task = asyncio.create_task(cage_comes_up())
        r = await c.post("/api/tv/play", json={"path": FILE, "title": "Late film"}, headers=H)
        await task
        assert r.status == 200 and player.now and hub.ready, await r.text()
        assert ("--to", "0", "--image-view-on") in calls
        # while it plays it stays on, even in quiet hours
        await tvplayer.tv_tick(app, t, True, now=time_now() + 10 * q)
        assert hub.display
        await c.post("/api/tv/control", json={"type": "stop"}, headers=H)
        # TV unplugged: no waking, 409
        admin.showing = False
        t2 = await admin.tv_out()
        await tvplayer.tv_tick(app, t2, False)
        tvplayer.WAKE_WAIT = 0.3
        r = await c.post("/api/tv/play", json={"path": FILE}, headers=H)
        assert r.status == 409
        tvplayer.WAKE_WAIT = saved
    finally:
        await c.close()


def time_now():
    import time
    return time.monotonic()


async def t_cec(tmp):
    """The TV's remote through a fake cec-ctl that prints what the real one prints in monitor mode."""
    fake = tmp / "cec-ctl"
    log = tmp / "cec.log"
    fake.write_text("#!/bin/sh\n"
                    f'echo "$@" >> {log}\n'
                    'case "$*" in *--monitor*)\n'
                    "  sleep 0.3\n"
                    "  for k in 0x44 0x04 0x41; do\n"
                    '    echo "Received from TV to Playback Device 1 (0 to 4): USER_CONTROL_PRESSED (0x44):"\n'
                    '    echo "	ui-cmd: something ($k)"\n'
                    "    sleep 0.1\n"
                    "  done\n"
                    "  sleep 30 ;;\n"
                    "esac\n")
    fake.chmod(0o755)
    dev = Path("/dev/zero")                                  # a character device that isn't /dev/null (major 1 too)
    saved = tvplayer.CEC_CTL, tvplayer.CEC_DEVICE
    tvplayer.CEC_CTL = str(fake)
    c, hub, player, _ = await make_client(tmp)
    try:
        app = c.server.app
        cec = app["cec"]
        tvplayer.CEC_DEVICE = str(dev)
        assert not cec.present()                             # major 1: compose's stand-in, off
        cec.present = lambda: True
        tvplayer.CEC_DEVICE = "/dev/cec-test"
        keys = []

        async def on_key(k):
            keys.append(k)
            await tvplayer.remote_key(app, k)
        cec.on_key = on_key
        await c.post("/api/tv/play", json={"path": FILE, "title": "Film"}, headers=H)
        player.now["paused"] = True
        cec.start()
        await until(lambda: len(keys) == 3, "three keys", timeout=5)
        assert keys == ["play", "right", "vol_up"], keys
        assert hub.cec is True
        mpv = FakeMpv.instances[-1]
        assert ["set_property", "pause", False] in mpv.sent and ["seek", 30.0, "relative"] in mpv.sent, mpv.sent
        assert any(cmd[:2] == ["set_property", "volume"] for cmd in mpv.sent)
        first = log.read_text().splitlines()[0]
        assert "--playback" in first and "AirplaneMode" in first, first
        # photos: left/right step through; back stops
        await c.post("/api/tv/photos", json={"items": [{"path": PHOTO.format(i)} for i in range(3)]}, headers=H)
        await tvplayer.remote_key(app, "right")
        assert hub.photos["index"] == 1
        await tvplayer.remote_key(app, "back")
        assert hub.photos is None
        # an app on the TV: back goes to TV Board
        hub.tv = {**hub.tv, "app": {"id": "quiz", "name": "Party Quiz", "page": "/quiz/screen", "by": None}}
        await tvplayer.remote_key(app, "back")
        assert getattr(app["admin"], "cleared", 0) == 1
        await cec.stop()
    finally:
        tvplayer.CEC_CTL, tvplayer.CEC_DEVICE = saved
        await c.close()



def main():
    tests = [("play from a phone", t_play_from_a_phone), ("remote", t_remote), ("long-poll", t_long_poll),
             ("jellyfin (direct stream)", lambda tmp: t_jellyfin(tmp, False)),
             ("jellyfin (transcode)", lambda tmp: t_jellyfin(tmp, True)),
             ("photos", t_photos), ("shell page + display", t_screen_and_display),
             ("quiet hours", t_quiet_hours), ("HDMI-CEC remote", t_cec)]
    t_track_map()
    print("ok   track map, device profile, titles")
    for name, fn in tests:
        tmp = Path(tempfile.mkdtemp(prefix="tvplayer-"))
        asyncio.run(fn(tmp))
        print("ok  ", name)


if __name__ == "__main__":
    main()
