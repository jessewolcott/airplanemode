"""The TV player (decision 0032): plays films on the TV plugged into the box's HDMI port.

Runs in the kiosk container as the "kiosk" user, next to cage + Chromium (TV Board). Playing
starts mpv as a second window in the same cage session: it covers the board while it plays,
and the board is back when mpv exits.

Two ways in:
- Phones on the hotspot (Cinema's "Play on TV" and its remote), through Caddy at /api/tv/*.
  Only Drop's files can be played (`/drop/api/files/<id>`): the TV never opens an address a
  phone typed.
- Jellyfin: once the admin signs in to a Jellyfin server in the admin panel, the box shows up
  as a cast target ("Play on" in the Jellyfin apps). Only Jellyfin's access token is kept,
  never the password.

Since decision 0036 it also serves the page Chromium shows (/api/tv/screen: TV Board or an
app's TV page in a frame, photos, a now-playing bar for music), shows photos from Drop, puts
the screen to sleep in the admin's quiet hours, and reads the TV's own remote over HDMI-CEC.

API (all JSON):
  GET    /api/tv/state?since=N      long-poll (25 s): {v, ready, playing, photos, tv, jellyfin, cec}
  GET    /api/tv/screen             the page the kiosk's Chromium shows (never reloads)
  GET    /api/tv/display            for run.sh: {on, tz, busy}: should cage run, in which zone
  POST   /api/tv/photos {items: [{path, title?}], start?, interval?, title?}  Drop's photos
  POST   /api/tv/photos/control {type}   next | prev | pause | resume | toggle | stop
  POST   /api/tv/play {path, title}  play a Drop file (header X-AirplaneMode: 1)
  POST   /api/tv/control {type, value?}
         type: pause | resume | toggle | seek (s) | skip (+/- s) | volume (0-100) | mute (bool)
               | audio (track id) | sub (track id or 0 = off) | stop
  GET    /api/tv/jellyfin            admin: {server, user, connected, error, max_mbps}
  PUT    /api/tv/jellyfin {server, user, password, max_mbps?}  admin: sign in
  DELETE /api/tv/jellyfin            admin: sign out (also on the server)
"""
import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import time
import urllib.parse
from pathlib import Path

import aiohttp
from aiohttp import web

log = logging.getLogger("tvplayer")
logging.basicConfig(level=logging.INFO, format="tvplayer: %(message)s")

VERSION = "0.1"
ADMIN_URL = os.getenv("ADMIN_URL", "http://admin:8000").rstrip("/")
BOX_URL = os.getenv("BOX_URL", "http://proxy").rstrip("/")
DATA = Path(os.getenv("DATA_DIR", "/data"))
RUNTIME = Path(os.getenv("XDG_RUNTIME_DIR", "/run/kiosk"))
PORT = int(os.getenv("TVPLAYER_PORT", "8000"))
MPV = os.getenv("MPV", "mpv")
VO = os.getenv("KIOSK_VO", "gpu,wlshm")                 # wlshm = software, for the headless tests
HWDEC = os.getenv("KIOSK_HWDEC", "auto-safe")
AO = os.getenv("KIOSK_AO", "alsa")
AUDIO_DEVICE = os.getenv("KIOSK_AUDIO_DEVICE", "")      # e.g. alsa/hdmi:CARD=hdmi0 (untested)
POLL_WAIT = 25.0
DEVICE_NAME = os.getenv("JELLYFIN_DEVICE_NAME", "AirplaneMode TV")
CEC_DEVICE = os.getenv("KIOSK_CEC_DEVICE", "/dev/cec0")
CEC_CTL = os.getenv("CEC_CTL", "cec-ctl")
QUIET_IDLE = float(os.getenv("KIOSK_QUIET_IDLE", "600"))   # quiet hours: dark after this long with nothing on
WAKE_WAIT = float(os.getenv("KIOSK_WAKE_WAIT", "20"))      # how long a play request waits for the screen
MAX_PHOTOS = 500
SCREEN_HTML = Path(__file__).with_name("screen.html")
PAGE_RE = re.compile(r"^/(?![/.])(?!.*\.\.)[A-Za-z0-9/_.\-]*(\?[A-Za-z0-9_.:=&\-]*)?$")   # the box's own pages
TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$")

DROP_FILE_RE = re.compile(r"^/drop/api/files/[0-9a-f]{16}$")
COOKIE_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
SERVER_RE = re.compile(r"^https?://[A-Za-z0-9.\-\[\]:]+(:[0-9]{1,5})?(/[A-Za-z0-9._~\-/]*)?$")
JF_ID_RE = re.compile(r"^[0-9a-fA-F-]{32,36}$")
TICKS = 10_000_000                                     # Jellyfin counts time in 100 ns ticks


def clean_title(t, fallback="Video"):
    t = re.sub(r"[\x00-\x1f\x7f]", "", str(t or "")).strip()
    return t[:120] or fallback


# ---------------------------------------------------------------- shared state + long-poll
class Hub:
    """The one thing the TV is doing, with a version number phones long-poll on."""

    def __init__(self):
        self.v = 1
        self.playing = None            # dict (see Player.public) or None
        self.photos = None             # dict (see Photos.public) or None
        self.ready = False             # cage is up: TV Board on a plugged-in TV
        self.jellyfin = None           # {"user", "server"} when signed in and connected
        self.tv = {"page": None, "app": None, "quiet": False, "tz": "UTC"}   # from the admin service
        self.show = None               # the admin's "show" (None = not asked yet)
        self.display = False           # should cage run (show, and not asleep in quiet hours)
        self.last_busy = 0.0           # monotonic: when something was last on the TV
        self.cec = False               # the TV's remote works (HDMI-CEC)
        self.on_photos_stop = None     # set by make_app: stops the photos when a film starts
        self.wake = None               # set by make_app: wake_screen(app), for Jellyfin
        self._changed = asyncio.Event()

    def bump(self):
        self.v += 1
        self._changed.set()
        self._changed = asyncio.Event()

    def public(self):
        return {"v": self.v, "ready": self.ready, "playing": self.playing, "photos": self.photos,
                "tv": self.tv, "jellyfin": self.jellyfin, "cec": self.cec}

    def busy(self):
        return bool(self.playing or self.photos or self.tv.get("app"))

    async def wait(self, since, timeout=POLL_WAIT):
        if since != self.v:
            return
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._changed.wait(), timeout)


# ---------------------------------------------------------------- mpv
class Mpv:
    """One mpv process per title, steered over its JSON IPC socket."""

    def __init__(self, on_event):
        self.proc = None
        self.reader = self.writer = None
        self.on_event = on_event       # async callback(name, data)
        self._req = 0
        self._waiters = {}
        self._task = None
        self.sock = RUNTIME / "mpv.sock"

    async def start(self, url, title, start=0.0, volume=None, extra=()):
        await self.stop()
        with contextlib.suppress(FileNotFoundError):
            self.sock.unlink()
        args = [MPV, "--fs", "--no-terminal", "--idle=no", "--keep-open=no", "--osd-level=1",
                f"--vo={VO}", f"--hwdec={HWDEC}", f"--ao={AO}", f"--input-ipc-server={self.sock}",
                "--cache=yes", "--demuxer-max-bytes=48MiB", "--demuxer-max-back-bytes=16MiB",
                "--network-timeout=20", "--user-agent=AirplaneMode-TV", "--sub-auto=no",
                "--input-default-bindings=no", "--no-input-cursor", "--cursor-autohide=always",
                f"--force-media-title={title}", *extra]
        if AUDIO_DEVICE:
            args.append(f"--audio-device={AUDIO_DEVICE}")
        if start > 0:
            args.append(f"--start={start:.1f}")
        if volume is not None:
            args.append(f"--volume={int(volume)}")
        args += ["--", url]
        env = {**os.environ, "XDG_RUNTIME_DIR": str(RUNTIME), "WAYLAND_DISPLAY": "wayland-0",
               "HOME": os.getenv("HOME", "/tmp")}
        self.proc = await asyncio.create_subprocess_exec(*args, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                         stdout=asyncio.subprocess.DEVNULL,
                                                         stderr=asyncio.subprocess.DEVNULL)
        for _ in range(100):                           # the socket appears within a second or so
            if self.proc.returncode is not None:
                break
            try:
                self.reader, self.writer = await asyncio.open_unix_connection(str(self.sock))
                break
            except OSError:
                await asyncio.sleep(0.1)
        if not self.writer:
            await self.stop()
            raise RuntimeError("The player didn't start.")
        self._task = asyncio.create_task(self._read(self.proc))
        for i, prop in enumerate(["time-pos", "duration", "pause", "volume", "mute", "track-list",
                                  "aid", "sid", "paused-for-cache"], 1):
            await self.send(["observe_property", i, prop])

    async def _read(self, proc):
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "request_id" in msg and msg["request_id"] in self._waiters:
                    self._waiters.pop(msg["request_id"]).set_result(msg)
                elif msg.get("event") == "property-change":
                    await self.on_event("prop", (msg.get("name"), msg.get("data")))
                elif msg.get("event") in ("seek", "playback-restart", "end-file"):
                    await self.on_event(msg["event"], msg)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                await proc.wait()
            if proc is self.proc:
                self.proc = None
                self.writer = None
                await self.on_event("exit", proc.returncode)

    async def send(self, command):
        if not self.writer:
            return None
        self._req += 1
        rid = self._req
        fut = asyncio.get_running_loop().create_future()
        self._waiters[rid] = fut
        try:
            self.writer.write((json.dumps({"command": command, "request_id": rid}) + "\n").encode())
            await self.writer.drain()
            return await asyncio.wait_for(fut, 3)
        except (OSError, asyncio.TimeoutError):
            return None
        finally:
            self._waiters.pop(rid, None)

    async def stop(self):
        proc, self.proc = self.proc, None
        if self.writer:
            with contextlib.suppress(Exception):
                self.writer.close()
        self.writer = None
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        if self._task:
            self._task.cancel()
            self._task = None


# ---------------------------------------------------------------- what's playing
class Player:
    """What's on the TV and who started it. Sources: "drop" (Cinema) and "jellyfin"."""

    def __init__(self, hub, mpv_cls=Mpv):
        self.hub = hub
        self.mpv = mpv_cls(self._event)
        self.now = None               # internal: {source, title, by, ..., pos, at, ...}
        self.on_change = []           # callbacks(kind) for the Jellyfin reporter
        self._lock = asyncio.Lock()

    def public(self):
        n = self.now
        if not n:
            return None
        pos = n["pos"]
        if not n["paused"] and n["started"]:
            pos += time.monotonic() - n["at"]
        if n["duration"]:
            pos = min(pos, n["duration"])
        return {"id": n["id"], "title": n["title"], "source": n["source"], "by": n["by"],
                "pos": round(pos, 1), "duration": n["duration"], "paused": n["paused"],
                "buffering": n["buffering"], "volume": n["volume"], "muted": n["muted"],
                "audio": n["audio"], "subs": n["subs"], "aid": n["aid"], "sid": n["sid"],
                "item": n.get("item"), "video": n.get("video", True)}

    def _publish(self):
        self.hub.playing = self.public()
        self.hub.bump()

    async def play(self, url, title, source, by, start=0.0, extra=(), item=None, meta=None):
        if self.hub.on_photos_stop:                   # a film replaces the photos
            await self.hub.on_photos_stop()
        async with self._lock:
            old = self.now
            if old:
                self._notify("stopped", old)
            volume = old["volume"] if old else None
            self.now = {"id": secrets.token_hex(4), "title": clean_title(title), "source": source, "by": by,
                        "pos": float(start), "at": time.monotonic(), "duration": None, "paused": False,
                        "started": False, "buffering": True, "volume": volume if volume is not None else 100,
                        "muted": False, "audio": [], "subs": [], "aid": None, "sid": None,
                        "item": item, "meta": meta or {}, "url": url, "announced": False}
            self._publish()
            try:
                await self.mpv.start(url, self.now["title"], start, volume, extra)
            except Exception:
                self.now = None
                self._publish()
                raise
            if self.now:
                self.now["announced"] = True              # progress reports only after "started"
                self._notify("started", self.now)

    def _notify(self, kind, now):
        for cb in self.on_change:
            with contextlib.suppress(Exception):
                cb(kind, now)

    async def _event(self, name, data):
        n = self.now
        if name == "exit":
            if n:
                self.now = None
                self._notify("stopped", n)
                self._publish()
            return
        if not n:
            return
        bump = False
        if name == "prop":
            prop, val = data
            if prop == "time-pos" and isinstance(val, (int, float)):
                n["pos"], n["at"] = float(val), time.monotonic()
                if not n["started"]:
                    n["started"], n["buffering"], bump = True, False, True
            elif prop == "duration" and isinstance(val, (int, float)):
                n["duration"], bump = round(float(val), 1), True
            elif prop == "pause" and isinstance(val, bool):
                n["paused"], bump = val, True
            elif prop == "paused-for-cache" and isinstance(val, bool):
                n["buffering"], bump = val, True
            elif prop == "volume" and isinstance(val, (int, float)):
                n["volume"], bump = round(float(val)), True
            elif prop == "mute" and isinstance(val, bool):
                n["muted"], bump = val, True
            elif prop == "track-list" and isinstance(val, list):
                n["audio"] = [_track(t) for t in val if t.get("type") == "audio"]
                n["subs"] = [_track(t) for t in val if t.get("type") == "sub"]
                n["video"] = any(t.get("type") == "video" and not t.get("albumart") for t in val)
                bump = True
            elif prop in ("aid", "sid"):
                n[prop], bump = (val if isinstance(val, int) and not isinstance(val, bool) else None), True
        elif name in ("seek", "playback-restart"):
            bump = True
        if bump:
            self._publish()
            if n["announced"]:
                self._notify("progress", n)

    async def control(self, kind, value=None):
        n = self.now
        if not n:
            raise web.HTTPConflict(text=json.dumps({"detail": "Nothing is playing on the TV."}),
                                   content_type="application/json")
        send = self.mpv.send
        if kind == "pause":
            await send(["set_property", "pause", True])
        elif kind == "resume":
            await send(["set_property", "pause", False])
        elif kind == "toggle":
            await send(["cycle", "pause"])
        elif kind == "seek":
            await send(["seek", max(0.0, _num(value)), "absolute"])
        elif kind == "skip":
            await send(["seek", max(-3600.0, min(3600.0, _num(value))), "relative"])
        elif kind == "volume":
            await send(["set_property", "volume", max(0, min(100, int(_num(value))))])
        elif kind == "mute":
            await send(["set_property", "mute", bool(value)])
        elif kind == "audio":
            await send(["set_property", "aid", _track_id(value, n["audio"], allow_off=False)])
        elif kind == "sub":
            await send(["set_property", "sid", _track_id(value, n["subs"], allow_off=True)])
        elif kind == "stop":
            await self.stop()
        else:
            raise _bad("Unknown control.")

    async def stop(self):
        await self.mpv.stop()
        n, self.now = self.now, None
        if n:
            self._notify("stopped", n)
            self._publish()


def _track(t):
    name = clean_title(t.get("title") or "", "")
    lang = str(t.get("lang") or "")[:8]
    return {"id": t.get("id"), "title": name, "lang": lang, "codec": str(t.get("codec") or "")[:16],
            "external": bool(t.get("external"))}


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise _bad("A number, please.") from None
    if f != f or f in (float("inf"), float("-inf")):
        raise _bad("A number, please.")
    return f


def _track_id(value, tracks, allow_off):
    if allow_off and value in (0, False, None, "no"):
        return "no"
    if isinstance(value, int) and any(t["id"] == value for t in tracks):
        return value
    raise _bad("No such track.")


def _bad(msg):
    return web.HTTPBadRequest(text=json.dumps({"detail": msg}), content_type="application/json")


# ---------------------------------------------------------------- photos
class Photos:
    """Drop's photos on the TV (decision 0036). The shell page draws them; this keeps the list,
    the current one and the timer, so every phone's remote sees the same thing."""

    def __init__(self, hub):
        self.hub = hub
        self.now = None
        self._task = None

    def public(self):
        n = self.now
        if not n:
            return None
        return {"id": n["id"], "title": n["title"], "items": n["items"], "index": n["index"],
                "paused": n["paused"], "interval": n["interval"], "by": n["by"]}

    def _publish(self):
        self.hub.photos = self.public()
        self.hub.bump()

    def _restart_timer(self):
        if self._task:
            self._task.cancel()
        self._task = asyncio.create_task(self._tick()) if self.now and not self.now["paused"] else None

    async def _tick(self):
        with contextlib.suppress(asyncio.CancelledError):
            while self.now and not self.now["paused"]:
                await asyncio.sleep(self.now["interval"])
                if self.now and not self.now["paused"] and len(self.now["items"]) > 1:
                    self.now["index"] = (self.now["index"] + 1) % len(self.now["items"])
                    self._publish()

    async def show(self, items, start, interval, title, by):
        self.now = {"id": secrets.token_hex(4), "title": clean_title(title, "Photos"), "items": items,
                    "index": start, "paused": False, "interval": interval, "by": by}
        self._publish()
        self._restart_timer()

    async def control(self, kind):
        n = self.now
        if not n:
            raise web.HTTPConflict(text=json.dumps({"detail": "No photos on the TV."}), content_type="application/json")
        if kind in ("next", "prev"):
            n["index"] = (n["index"] + (1 if kind == "next" else -1)) % len(n["items"])
        elif kind in ("pause", "resume", "toggle"):
            n["paused"] = (not n["paused"]) if kind == "toggle" else kind == "pause"
        elif kind == "stop":
            await self.stop()
            return
        else:
            raise _bad("Unknown control.")
        self._publish()
        self._restart_timer()                          # a full interval on the new photo

    async def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None
        if self.now:
            self.now = None
            self._publish()


def photo_items(raw):
    """[{path, title}] from a phone: Drop's files only, like films."""
    if not isinstance(raw, list) or not raw:
        raise _bad("Pick some photos.")
    if len(raw) > MAX_PHOTOS:
        raise _bad(f"At most {MAX_PHOTOS} photos at a time.")
    out = []
    for it in raw:
        path = it.get("path") if isinstance(it, dict) else None
        if not isinstance(path, str) or not DROP_FILE_RE.match(path):
            raise _bad("Only Drop's files show on the TV.")
        out.append({"path": path, "title": clean_title(it.get("title"), "")})
    return out


# ---------------------------------------------------------------- the TV's own remote
CEC_KEYS = {0x00: "ok", 0x01: "up", 0x02: "down", 0x03: "left", 0x04: "right", 0x0D: "back",
            0x41: "vol_up", 0x42: "vol_down", 0x43: "mute", 0x44: "play", 0x45: "stop", 0x46: "pause",
            0x48: "left", 0x49: "right", 0x4B: "right", 0x4C: "left", 0x61: "ok", 0x64: "stop"}
CEC_KEY_RE = re.compile(r"ui-cmd:.*\((0x[0-9a-fA-F]{1,2})\)")


class Cec:
    """HDMI-CEC through v4l-utils' cec-ctl (decision 0036): register as a playback device, read
    the TV remote's keys, wake the TV when something starts, standby for quiet hours.
    Untested on the R6S: whether its kernel gives the container a working /dev/cec0."""

    def __init__(self, hub, on_key):
        self.hub = hub
        self.on_key = on_key           # async callback(name)
        self._task = None

    def present(self):
        try:
            st = os.stat(CEC_DEVICE)
        except OSError:
            return False
        import stat as _stat
        # compose maps /dev/null when the box has no CEC device (major 1 = mem devices)
        return _stat.S_ISCHR(st.st_mode) and os.major(st.st_rdev) != 1

    async def run(self, *args):
        try:
            proc = await asyncio.create_subprocess_exec(CEC_CTL, "-d", CEC_DEVICE, *args,
                                                        stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.DEVNULL)
            return await asyncio.wait_for(proc.wait(), 10) == 0
        except (OSError, asyncio.TimeoutError):
            return False

    def start(self):
        if self.present():
            self._task = asyncio.create_task(self._monitor())

    async def stop(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task

    async def _monitor(self):
        fails = 0
        while fails < 5:
            if not await self.run("--playback", "--osd-name", "AirplaneMode"):
                log.info("HDMI-CEC: %s doesn't answer; the TV's remote won't work", CEC_DEVICE)
                return
            started = time.monotonic()
            try:
                proc = await asyncio.create_subprocess_exec(CEC_CTL, "-d", CEC_DEVICE, "--monitor",
                                                            stdin=asyncio.subprocess.DEVNULL,
                                                            stdout=asyncio.subprocess.PIPE,
                                                            stderr=asyncio.subprocess.DEVNULL)
            except OSError:
                return
            self.hub.cec = True
            self.hub.bump()
            log.info("HDMI-CEC: listening to the TV's remote")
            pressed = False
            try:
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        break
                    s = line.decode("utf-8", "replace")
                    if "USER_CONTROL_PRESSED" in s:
                        pressed = True
                    elif pressed:
                        m = CEC_KEY_RE.search(s)
                        if m:
                            pressed = False
                            key = CEC_KEYS.get(int(m.group(1), 16))
                            if key:
                                with contextlib.suppress(Exception):
                                    await self.on_key(key)
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    with contextlib.suppress(Exception):
                        await proc.wait()
                self.hub.cec = False
                self.hub.bump()
            fails = fails + 1 if time.monotonic() - started < 60 else 0
            await asyncio.sleep(5)

    async def wake_tv(self):
        if self.hub.cec:
            await self.run("--to", "0", "--image-view-on")

    async def standby_tv(self):
        if self.hub.cec:
            await self.run("--to", "0", "--standby")


async def remote_key(app, key):
    """What the TV remote's keys do: the film first, then the photos, then an app on the TV."""
    player, photos = app["player"], app["photos"]
    if player.now:
        n = player.now
        acts = {"ok": ("toggle", None), "play": ("resume", None), "pause": ("pause", None),
                "left": ("skip", -10), "right": ("skip", 30), "stop": ("stop", None), "back": ("stop", None),
                "up": ("volume", min(100, n["volume"] + 5)), "vol_up": ("volume", min(100, n["volume"] + 5)),
                "down": ("volume", max(0, n["volume"] - 5)), "vol_down": ("volume", max(0, n["volume"] - 5)),
                "mute": ("mute", not n["muted"])}
        if key in acts:
            await player.control(*acts[key])
    elif photos.now:
        acts = {"ok": "toggle", "play": "resume", "pause": "pause", "left": "prev", "right": "next",
                "stop": "stop", "back": "stop"}
        if key in acts:
            await photos.control(acts[key])
    elif app["hub"].tv.get("app") and key in ("back", "stop"):
        await app["admin"].clear_app()


def tv_view(t):
    """The parts of the admin's /api/tv-out the shell page needs, checked."""
    page = t.get("page") if isinstance(t.get("page"), str) and PAGE_RE.match(t.get("page") or "") else None
    a = t.get("app")
    app = None
    if isinstance(a, dict) and isinstance(a.get("page"), str) and PAGE_RE.match(a["page"]):
        by = a.get("by") if isinstance(a.get("by"), dict) else None
        app = {"id": str(a.get("id") or "")[:32], "name": clean_title(a.get("name"), "App"), "page": a["page"],
               "by": {"name": str(by.get("name") or "")[:20], "avatar": str(by.get("avatar") or "")[:8]} if by else None}
    q = t.get("quiet") if isinstance(t.get("quiet"), dict) else {}
    tz = t.get("tz") if isinstance(t.get("tz"), str) and TZ_RE.match(t.get("tz")) else "UTC"
    return {"page": page, "app": app, "quiet": bool(q.get("now")), "tz": tz}


# ---------------------------------------------------------------- the admin service
class Admin:
    """Who's who names, the admin check, and whether the TV is showing (GET /api/tv-out)."""

    def __init__(self, session):
        self.s = session
        self._who = {}

    async def whois(self, request):
        fwd = request.headers.get("X-Forwarded-For", "")
        cookie = request.cookies.get("am_who", "")
        cookie = cookie if COOKIE_RE.match(cookie) else ""
        key = (fwd, cookie)
        hit = self._who.get(key)
        if hit and time.monotonic() - hit[0] < 30:
            return hit[1]
        headers = {}
        if fwd:
            headers["X-Forwarded-For"] = fwd
        if cookie:
            headers["Cookie"] = f"am_who={cookie}"
        who = None
        try:
            async with self.s.get(f"{ADMIN_URL}/api/me", headers=headers, timeout=aiohttp.ClientTimeout(total=2)) as r:
                d = await r.json() if r.status == 200 else {}
            if d.get("known") and isinstance(d.get("name"), str):
                who = {"id": str(d.get("id") or "")[:16], "name": d["name"][:20], "avatar": str(d.get("avatar") or "")[:8]}
        except Exception:
            who = None
        if len(self._who) > 500:
            self._who.clear()
        self._who[key] = (time.monotonic(), who)
        return who

    async def is_admin(self, request):
        token = request.cookies.get("am_admin", "")
        if not COOKIE_RE.match(token):
            return False
        try:
            async with self.s.get(f"{ADMIN_URL}/api/admin/session", headers={"Cookie": f"am_admin={token}"},
                                  timeout=aiohttp.ClientTimeout(total=3)) as r:
                return r.status == 200
        except Exception:
            return False

    async def tv_out(self):
        """The admin's GET /api/tv-out, or None when it doesn't answer."""
        try:
            async with self.s.get(f"{ADMIN_URL}/api/tv-out", timeout=aiohttp.ClientTimeout(total=3)) as r:
                return await r.json() if r.status == 200 else None
        except Exception:
            return None

    async def clear_app(self):
        """Back to TV Board (the TV's remote: "back" while an app is on)."""
        try:
            async with self.s.put(f"{ADMIN_URL}/api/tv-out/app", json={"app": None},
                                  headers={"X-AirplaneMode": "1"}, timeout=aiohttp.ClientTimeout(total=3)) as r:
                return r.status == 200
        except Exception:
            return False


# ---------------------------------------------------------------- Jellyfin cast target
def device_profile(max_bps):
    """What the TV plays without transcoding. mpv plays nearly anything; the limits are the
    hotel line (max_bps) and decoding on the box's CPU (1080p at most)."""
    return {
        "Name": DEVICE_NAME,
        "MaxStreamingBitrate": max_bps,
        "MaxStaticBitrate": max_bps,
        "MusicStreamingTranscodingBitrate": 320000,
        "DirectPlayProfiles": [
            {"Type": "Video", "Container": "mp4,m4v,mkv,webm,mov,ts,avi",
             "VideoCodec": "h264,hevc,vp9,av1,mpeg4,mpeg2video,vp8",
             "AudioCodec": "aac,mp3,ac3,eac3,opus,flac,vorbis,dts,truehd,pcm_s16le,mp2"},
            {"Type": "Audio", "Container": "mp3,flac,m4a,aac,ogg,opus,wav,webma"},
        ],
        "TranscodingProfiles": [
            {"Type": "Video", "Container": "ts", "VideoCodec": "h264", "AudioCodec": "aac,mp3,ac3",
             "Protocol": "hls", "Context": "Streaming", "MaxAudioChannels": "6", "BreakOnNonKeyFrames": True},
            {"Type": "Audio", "Container": "mp3", "AudioCodec": "mp3", "Protocol": "http", "Context": "Streaming"},
        ],
        "CodecProfiles": [
            {"Type": "Video", "Conditions": [
                {"Condition": "LessThanEqual", "Property": "Width", "Value": "1920", "IsRequired": True},
                {"Condition": "LessThanEqual", "Property": "Height", "Value": "1080", "IsRequired": True}]},
        ],
        "SubtitleProfiles": [{"Format": f, "Method": m} for f in ("srt", "subrip", "ass", "ssa", "vtt", "pgssub", "dvdsub")
                             for m in ("Embed", "External")],
        "ContainerProfiles": [],
        "ResponseProfiles": [],
    }


def jf_track_map(media_streams, kind):
    """Jellyfin numbers streams across the whole file; mpv numbers each kind from 1. Returns
    {jellyfin index: mpv id} for the embedded streams of one kind ("Audio" or "Subtitle")."""
    embedded = sorted((s for s in media_streams if s.get("Type") == kind and not s.get("IsExternal")),
                      key=lambda s: s.get("Index", 0))
    return {s["Index"]: i for i, s in enumerate(embedded, 1)}


class Jellyfin:
    """Signs in once (the token is kept, the password isn't), then keeps a websocket open so the
    server lists the box as a cast target and sends it Play/Playstate/GeneralCommand messages."""

    COMMANDS = ["SetVolume", "VolumeUp", "VolumeDown", "Mute", "Unmute", "ToggleMute",
                "SetAudioStreamIndex", "SetSubtitleStreamIndex", "DisplayMessage", "Play", "Playstate"]

    def __init__(self, session, player, path=None):
        self.s = session
        self.player = player
        self.path = path or DATA / "jellyfin.json"
        self.cfg = self._load()
        self.error = None
        self.connected = False
        self._task = None
        self._ws = None
        self.queue = []                       # item ids after the current one
        player.on_change.append(self._player_changed)
        self._report_lock = asyncio.Lock()       # reports reach the server in the order they happened

    # -- config
    def _load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) and d.get("token") else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.cfg), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    def public(self):
        return {"server": self.cfg.get("server"), "user": self.cfg.get("user"), "connected": self.connected,
                "error": self.error, "max_mbps": self.cfg.get("max_mbps", 8), "device": DEVICE_NAME}

    def _auth(self, token=None):
        dev = self.cfg.get("device_id") or ""
        a = f'MediaBrowser Client="AirplaneMode", Device="{DEVICE_NAME}", DeviceId="{dev}", Version="{VERSION}"'
        if token:
            a += f', Token="{token}"'
        return {"Authorization": a, "X-Emby-Authorization": a}

    async def sign_in(self, server, user, password, max_mbps=8):
        server = server.strip().rstrip("/")
        if not SERVER_RE.match(server) or len(server) > 200:
            raise _bad("Server address: http://… or https://…, e.g. http://192.168.1.20:8096")
        if not user or len(user) > 100:
            raise _bad("Your Jellyfin user name, please.")
        try:
            max_mbps = max(1, min(100, int(max_mbps)))
        except (TypeError, ValueError):
            raise _bad("Highest bitrate: a number of Mbit/s.") from None
        await self.stop()
        device_id = self.cfg.get("device_id") or ("airplanemode-" + secrets.token_hex(8))
        self.cfg = {"device_id": device_id}
        try:
            async with self.s.post(f"{server}/Users/AuthenticateByName", json={"Username": user, "Pw": password or ""},
                                   headers=self._auth(), timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status in (401, 403):
                    raise _bad("Jellyfin didn't accept that user name and password.")
                if r.status != 200:
                    raise _bad(f"Jellyfin answered {r.status}. Is that the server's address?")
                d = await r.json()
        except aiohttp.ClientError as e:
            raise _bad(f"Couldn't reach {server} ({type(e).__name__}). Is the box online, or the home VPN on?") from None
        except asyncio.TimeoutError:
            raise _bad(f"{server} didn't answer. Is the box online, or the home VPN on?") from None
        token, uid = d.get("AccessToken"), (d.get("User") or {}).get("Id")
        if not token or not uid:
            raise _bad("Jellyfin's answer had no access token.")
        self.cfg = {"server": server, "user": (d.get("User") or {}).get("Name") or user, "user_id": uid,
                    "token": token, "device_id": device_id, "max_mbps": max_mbps}
        self._save()
        self.start()
        return self.public()

    async def sign_out(self):
        cfg = self.cfg
        await self.stop()
        self.queue = []
        if self.player.now and self.player.now["source"] == "jellyfin":
            await self.player.stop()
        if cfg.get("token"):
            with contextlib.suppress(Exception):
                async with self.s.post(f"{cfg['server']}/Sessions/Logout", headers=self._auth(cfg["token"]),
                                       timeout=aiohttp.ClientTimeout(total=5)):
                    pass
        self.cfg = {"device_id": cfg.get("device_id")} if cfg.get("device_id") else {}
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        self.error = None

    # -- connection
    def start(self):
        if self.cfg.get("token") and not self._task:
            self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._task = None
        self._set_connected(False)

    def _set_connected(self, on):
        if self.connected != on:
            self.connected = on
            self.player.hub.jellyfin = {"user": self.cfg.get("user"), "server": self.cfg.get("server")} if on else None
            self.player.hub.bump()

    async def _run(self):
        delay = 5
        while True:
            try:
                await self._session_once()
                delay = 5
            except asyncio.CancelledError:
                raise
            except web.HTTPException:
                raise
            except Exception as e:                     # offline, server down, token revoked
                self.error = f"{type(e).__name__}: {e}"[:200]
                log.info("jellyfin: %s (retrying in %d s)", self.error, delay)
            self._set_connected(False)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)

    async def _session_once(self):
        c = self.cfg
        ws_url = re.sub(r"^http", "ws", c["server"]) + "/socket?" + urllib.parse.urlencode(
            {"api_key": c["token"], "deviceId": c["device_id"]})
        # Capabilities before the websocket (that creates the session with the box's name, so the
        # socket joins it: without this Jellyfin kept the box off the cast list after a restart)
        # and again once the socket is open.
        await self._capabilities()
        async with self.s.ws_connect(ws_url, heartbeat=None, timeout=aiohttp.ClientWSTimeout(ws_close=10)) as ws:
            self._ws = ws
            await asyncio.sleep(0.5)
            await self._capabilities()
            self.error = None
            self._set_connected(True)
            log.info("jellyfin: connected to %s as %s", c["server"], c["user"])
            keepalive = None
            ticker = asyncio.create_task(self._progress_every(10))
            try:
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
                        continue
                    try:
                        m = json.loads(msg.data)
                    except ValueError:
                        continue
                    t, data = m.get("MessageType"), m.get("Data")
                    if t == "ForceKeepAlive" and keepalive is None:
                        every = max(5, int(data or 60) // 2)
                        keepalive = asyncio.create_task(self._keepalive(ws, every))
                    elif t in ("Play", "Playstate", "GeneralCommand"):
                        try:
                            await self.handle(t, data or {})
                        except Exception as e:
                            log.warning("jellyfin: %s failed: %s", t, e)
            finally:
                ticker.cancel()
                if keepalive:
                    keepalive.cancel()
                self._ws = None
        raise RuntimeError("the connection closed")

    async def _capabilities(self):
        c = self.cfg
        async with self.s.post(f"{c['server']}/Sessions/Capabilities/Full", headers=self._auth(c["token"]),
                               json={"PlayableMediaTypes": ["Video", "Audio"], "SupportedCommands": self.COMMANDS,
                                     "SupportsMediaControl": True, "SupportsPersistentIdentifier": True},
                               timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 401:
                raise RuntimeError("Jellyfin no longer accepts the box's sign-in. Sign in again in the admin panel.")
            r.raise_for_status()

    async def _keepalive(self, ws, every):
        while True:
            await asyncio.sleep(every)
            await ws.send_str(json.dumps({"MessageType": "KeepAlive"}))

    # -- commands from the server
    async def handle(self, kind, d):
        p = self.player
        mine = p.now and p.now["source"] == "jellyfin"
        if kind == "Play":
            ids = [i for i in (d.get("ItemIds") or []) if isinstance(i, str) and JF_ID_RE.match(i)]
            if not ids:
                return
            cmd = d.get("PlayCommand") or "PlayNow"
            if cmd in ("PlayNext", "PlayLast") and mine:
                self.queue = ids + self.queue if cmd == "PlayNext" else self.queue + ids
                return
            try:
                start = min(max(0, int(d.get("StartIndex") or 0)), len(ids) - 1)
            except (TypeError, ValueError):
                start = 0
            self.queue = ids[start + 1:]
            await self.play_item(ids[start], (d.get("StartPositionTicks") or 0) / TICKS,
                                 d.get("MediaSourceId"), d.get("AudioStreamIndex"), d.get("SubtitleStreamIndex"),
                                 by=d.get("ControllingUserId"))
        elif kind == "Playstate" and mine:
            c = d.get("Command")
            if c == "PlayPause":
                await p.control("toggle")
            elif c == "Pause":
                await p.control("pause")
            elif c == "Unpause":
                await p.control("resume")
            elif c == "Stop":
                self.queue = []
                await p.control("stop")
            elif c == "Seek":
                await p.control("seek", (d.get("SeekPositionTicks") or 0) / TICKS)
            elif c in ("NextTrack",) and self.queue:
                await self.play_item(self.queue.pop(0))
            elif c in ("Rewind", "FastForward"):
                await p.control("skip", -10 if c == "Rewind" else 30)
        elif kind == "GeneralCommand" and mine:
            name, args = d.get("Name"), d.get("Arguments") or {}
            n = p.now
            if name == "SetVolume":
                await p.control("volume", args.get("Volume", 100))
            elif name in ("VolumeUp", "VolumeDown"):
                await p.control("volume", n["volume"] + (5 if name == "VolumeUp" else -5))
            elif name in ("Mute", "Unmute", "ToggleMute"):
                await p.control("mute", {"Mute": True, "Unmute": False}.get(name, not n["muted"]))
            elif name == "SetAudioStreamIndex":
                await self.set_stream("Audio", int(args.get("Index", -1)))
            elif name == "SetSubtitleStreamIndex":
                await self.set_stream("Subtitle", int(args.get("Index", -1)))

    async def _get(self, path, **params):
        c = self.cfg
        async with self.s.get(f"{c['server']}{path}", params=params, headers=self._auth(c["token"]),
                              timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            return await r.json()

    async def play_item(self, item_id, start=0.0, source_id=None, audio=None, sub=None, by=None):
        c = self.cfg
        items = (await self._get("/Items", ids=item_id, userId=c["user_id"], fields="MediaSources")).get("Items") or []
        if not items:
            raise RuntimeError(f"item {item_id} not found")
        item = items[0]
        title = item.get("Name") or "Jellyfin"
        if item.get("SeriesName"):
            ep = f"S{item.get('ParentIndexNumber') or 0}E{item.get('IndexNumber') or 0}"
            title = f"{item['SeriesName']} · {ep} · {title}"
        max_bps = int(c.get("max_mbps", 8)) * 1_000_000
        body = {"DeviceProfile": device_profile(max_bps), "MaxStreamingBitrate": max_bps,
                "StartTimeTicks": int(start * TICKS), "AutoOpenLiveStream": True, "UserId": c["user_id"]}
        if source_id:
            body["MediaSourceId"] = source_id
        if audio is not None:
            body["AudioStreamIndex"] = audio
        if sub is not None:
            body["SubtitleStreamIndex"] = sub
        async with self.s.post(f"{c['server']}/Items/{item_id}/PlaybackInfo", params={"userId": c["user_id"]},
                               json=body, headers=self._auth(c["token"]), timeout=aiohttp.ClientTimeout(total=20)) as r:
            r.raise_for_status()
            info = await r.json()
        sources = info.get("MediaSources") or []
        if not sources:
            raise RuntimeError("no playable source")
        src = next((s for s in sources if s.get("Id") == source_id), sources[0])
        streams = src.get("MediaStreams") or []
        transcode = bool(src.get("TranscodingUrl")) and not src.get("SupportsDirectStream")
        extra = []
        if transcode:
            url = c["server"] + src["TranscodingUrl"]
            if "api_key=" not in url.lower() and "apikey=" not in url.lower():
                url += ("&" if "?" in url else "?") + "api_key=" + c["token"]
            method = "Transcode"     # the HLS playlist covers the whole film: the player seeks to the start itself
        else:
            kind = "Audio" if item.get("MediaType") == "Audio" else "Videos"
            url = f"{c['server']}/{kind}/{item_id}/stream?" + urllib.parse.urlencode(
                {"static": "true", "mediaSourceId": src.get("Id") or item_id, "api_key": c["token"]})
            method = "DirectStream"
            amap, smap = jf_track_map(streams, "Audio"), jf_track_map(streams, "Subtitle")
            a = audio if audio is not None else src.get("DefaultAudioStreamIndex")
            s = sub if sub is not None else src.get("DefaultSubtitleStreamIndex")
            if a in amap:
                extra.append(f"--aid={amap[a]}")
            extra.append(f"--sid={smap[s]}" if s in smap else "--sid=no")
            for st in streams:                                    # external subtitles (.srt next to the film)
                if st.get("Type") == "Subtitle" and st.get("IsExternal") and st.get("DeliveryUrl"):
                    extra.append("--sub-file=" + c["server"] + st["DeliveryUrl"]
                                 + ("&" if "?" in st["DeliveryUrl"] else "?") + "api_key=" + c["token"])
        meta = {"item_id": item_id, "source_id": src.get("Id"), "play_session": info.get("PlaySessionId"),
                "method": method, "audio": audio if audio is not None else src.get("DefaultAudioStreamIndex"),
                "sub": sub if sub is not None else src.get("DefaultSubtitleStreamIndex", -1),
                "streams": streams}
        who = {"id": "", "name": c.get("user") or "Jellyfin", "avatar": ""}
        if self.player.hub.wake and not await self.player.hub.wake():
            raise RuntimeError("the TV isn't on")
        await self.player.play(url, title, "jellyfin", who, start, extra,
                               item={"jellyfin": item_id}, meta=meta)

    async def set_stream(self, kind, index):
        n = self.player.now
        m = n["meta"]
        if m.get("method") == "Transcode":                       # the server picks the track: start over
            pos = self.player.public()["pos"]
            await self.play_item(m["item_id"], pos, m["source_id"],
                                 index if kind == "Audio" else m.get("audio"),
                                 index if kind == "Subtitle" else m.get("sub"))
            return
        tmap = jf_track_map(m["streams"], kind)
        if kind == "Audio" and index in tmap:
            await self.player.mpv.send(["set_property", "aid", tmap[index]])
            m["audio"] = index
        elif kind == "Subtitle":
            await self.player.mpv.send(["set_property", "sid", tmap.get(index, "no")])
            m["sub"] = index

    # -- reporting back, so the Jellyfin app shows what's playing and where
    def _player_changed(self, kind, now):
        if not now or now.get("source") != "jellyfin" or not self.cfg.get("token"):
            return
        asyncio.get_running_loop().create_task(self._report(kind, now))

    async def _progress_every(self, every):
        while True:
            await asyncio.sleep(every)
            n = self.player.now
            if n and n["source"] == "jellyfin" and not n["paused"]:
                await self._report("progress", {**n, "pos": self.player.public()["pos"]})

    async def _report(self, kind, now):
        async with self._report_lock:
            await self._report_now(kind, now)

    async def _report_now(self, kind, now):
        c, m = self.cfg, now.get("meta") or {}
        pos = now["pos"]
        body = {"ItemId": m.get("item_id"), "MediaSourceId": m.get("source_id"), "PlaySessionId": m.get("play_session"),
                "PositionTicks": int(pos * TICKS), "IsPaused": now["paused"], "IsMuted": now["muted"],
                "VolumeLevel": now["volume"], "PlayMethod": m.get("method"), "CanSeek": True,
                "AudioStreamIndex": m.get("audio"), "SubtitleStreamIndex": m.get("sub"),
                "QueueableMediaTypes": ["Video", "Audio"]}
        path = {"started": "/Sessions/Playing", "progress": "/Sessions/Playing/Progress",
                "stopped": "/Sessions/Playing/Stopped"}[kind]
        try:
            async with self.s.post(f"{c['server']}{path}", json=body, headers=self._auth(c["token"]),
                                   timeout=aiohttp.ClientTimeout(total=10)):
                pass
            if kind == "stopped":
                if m.get("method") == "Transcode":
                    async with self.s.delete(f"{c['server']}/Videos/ActiveEncodings", headers=self._auth(c["token"]),
                                             params={"deviceId": c["device_id"], "playSessionId": m.get("play_session") or ""},
                                             timeout=aiohttp.ClientTimeout(total=10)):
                        pass
                ended = now["duration"] and pos >= now["duration"] - 2
                if ended and self.queue and self.player.now is None:   # the next one in the Jellyfin queue
                    asyncio.get_running_loop().create_task(self.play_item(self.queue.pop(0)))
        except Exception as e:
            log.info("jellyfin: report %s failed: %s", kind, e)


# ---------------------------------------------------------------- HTTP
def json_response(d, status=200):
    return web.json_response(d, status=status, headers={"Cache-Control": "no-store"})


def need_header(request):
    if request.headers.get("X-AirplaneMode") != "1":
        raise web.HTTPForbidden(text=json.dumps({"detail": "Missing request header."}), content_type="application/json")


async def read_json(request):
    if request.content_length and request.content_length > 8192:
        raise _bad("Too big.")
    try:
        d = await request.json()
    except ValueError:
        raise _bad("JSON, please.") from None
    if not isinstance(d, dict):
        raise _bad("JSON object, please.")
    return d


def make_app(admin=None, player=None, hub=None, watch_tv=True, jellyfin_path=None):
    app = web.Application(client_max_size=8192)
    hub = hub or Hub()
    app["hub"] = hub

    async def on_startup(app):
        app["session"] = aiohttp.ClientSession()
        app["admin"] = admin or Admin(app["session"])
        app["player"] = player or Player(hub)
        app["photos"] = Photos(hub)
        hub.on_photos_stop = app["photos"].stop
        hub.wake = lambda: wake_screen(app)
        app["cec"] = Cec(hub, lambda key: remote_key(app, key))
        if watch_tv:
            app["cec"].start()
        app["jellyfin"] = Jellyfin(app["session"], app["player"], path=jellyfin_path)
        app["jellyfin"].start()
        if watch_tv:
            app["watch"] = asyncio.create_task(watch(app))

    async def on_cleanup(app):
        if app.get("watch"):
            app["watch"].cancel()
        await app["jellyfin"].stop()
        await app["cec"].stop()
        await app["photos"].stop()
        await app["player"].stop()
        await app["session"].close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    async def state(request):
        try:
            since = int(request.query.get("since", "0"))
        except ValueError:
            since = 0
        await hub.wait(since)
        p = request.app["player"]
        hub.playing = p.public()                      # fresh position
        return json_response(hub.public())

    async def wake(request):
        if not await wake_screen(request.app):
            raise web.HTTPConflict(text=json.dumps({"detail": "The TV isn't on. Plug it in, or switch TV Board on."}),
                                   content_type="application/json")

    async def play(request):
        need_header(request)
        d = await read_json(request)
        path = d.get("path")
        if not isinstance(path, str) or not DROP_FILE_RE.match(path):
            raise _bad("Only Drop's files play on the TV.")
        await wake(request)
        who = await request.app["admin"].whois(request) or {"id": "", "name": "Someone", "avatar": ""}
        start = d.get("start") or 0
        start = _num(start) if start else 0.0
        try:
            await request.app["player"].play(BOX_URL + path, d.get("title"), "drop", who, max(0.0, start),
                                             item={"drop": path.rsplit("/", 1)[1]})
        except RuntimeError as e:
            raise web.HTTPServiceUnavailable(text=json.dumps({"detail": str(e)}), content_type="application/json") from None
        return json_response(hub.public())

    async def control(request):
        need_header(request)
        d = await read_json(request)
        v0 = hub.v
        await request.app["player"].control(str(d.get("type") or ""), d.get("value"))
        if hub.v == v0:                               # mpv confirms a moment later: answer with that
            await hub.wait(v0, 0.6)
        hub.playing = request.app["player"].public()
        return json_response(hub.public())

    async def photos(request):
        need_header(request)
        d = await read_json(request)
        items = photo_items(d.get("items"))
        try:
            start = int(d.get("start") or 0)
            interval = int(d.get("interval") or 8)
        except (TypeError, ValueError):
            raise _bad("A number, please.") from None
        if not 0 <= start < len(items):
            start = 0
        interval = max(3, min(60, interval))
        await wake(request)
        who = await request.app["admin"].whois(request) or {"id": "", "name": "Someone", "avatar": ""}
        await request.app["player"].stop()            # photos replace a film
        await request.app["photos"].show(items, start, interval, d.get("title"), who)
        return json_response(hub.public())

    async def photos_control(request):
        need_header(request)
        d = await read_json(request)
        await request.app["photos"].control(str(d.get("type") or ""))
        hub.last_busy = time.monotonic()
        return json_response(hub.public())

    async def screen(_request):
        return web.Response(body=SCREEN_HTML.read_bytes(), content_type="text/html", charset="utf-8",
                            headers={"Cache-Control": "no-store"})

    async def display(_request):
        return json_response({"on": hub.display, "tz": hub.tv["tz"], "busy": hub.busy()})

    async def need_admin(request):
        if not await request.app["admin"].is_admin(request):
            raise web.HTTPUnauthorized(text=json.dumps({"detail": "Please sign in."}), content_type="application/json")

    async def jf_get(request):
        await need_admin(request)
        return json_response(request.app["jellyfin"].public())

    async def jf_put(request):
        need_header(request)
        await need_admin(request)
        d = await read_json(request)
        r = await request.app["jellyfin"].sign_in(str(d.get("server") or ""), str(d.get("user") or ""),
                                                  str(d.get("password") or ""), d.get("max_mbps", 8))
        return json_response(r)

    async def jf_delete(request):
        need_header(request)
        await need_admin(request)
        await request.app["jellyfin"].sign_out()
        return json_response(request.app["jellyfin"].public())

    async def health(_request):
        return json_response({"ok": True})

    app.router.add_get("/api/tv/state", state)
    app.router.add_post("/api/tv/play", play)
    app.router.add_post("/api/tv/control", control)
    app.router.add_post("/api/tv/photos", photos)
    app.router.add_post("/api/tv/photos/control", photos_control)
    app.router.add_get("/api/tv/screen", screen)
    app.router.add_get("/api/tv/display", display)
    app.router.add_get("/api/tv/jellyfin", jf_get)
    app.router.add_put("/api/tv/jellyfin", jf_put)
    app.router.add_delete("/api/tv/jellyfin", jf_delete)
    app.router.add_get("/health", health)
    return app


async def wake_screen(app):
    """Something should go on the TV. In quiet hours the screen may be asleep: wake it and wait
    for cage (run.sh starts it within a poll or two). Also turns the TV on over HDMI-CEC.
    False if the TV isn't on at all (unplugged, switched off, no TV Board)."""
    hub = app["hub"]
    hub.last_busy = time.monotonic()
    if not hub.ready and hub.show:
        hub.display = True
        hub.bump()
        await app["cec"].wake_tv()
        deadline = time.monotonic() + WAKE_WAIT
        while not hub.ready and time.monotonic() < deadline:
            await asyncio.sleep(0.25)
    elif hub.ready:
        asyncio.create_task(app["cec"].wake_tv())
    return hub.ready


async def watch(app):
    """Every few seconds: the admin's TV answer (show, page, app, quiet hours, time zone), then
    whether the screen should be on (`display`, which run.sh follows) and ready (cage is up)."""
    hub = app["hub"]
    while True:
        await tv_tick(app, await app["admin"].tv_out(), (RUNTIME / "wayland-0").exists())
        await asyncio.sleep(3)


async def tv_tick(app, t, socket_up, now=None):
    hub = app["hub"]
    now = time.monotonic() if now is None else now
    if t is None:                                      # the admin service is restarting: keep things
        return
    changed = False
    view = tv_view(t)
    if view != hub.tv:
        hub.tv, changed = view, True
    show = bool(t.get("show"))
    if show != hub.show:
        hub.show, changed = show, True
    if hub.busy():
        hub.last_busy = now
    asleep = show and view["quiet"] and now - hub.last_busy >= QUIET_IDLE
    display = show and not asleep
    if display != hub.display:
        if not display and asleep:
            log.info("quiet hours: the screen goes dark")
            asyncio.create_task(app["cec"].standby_tv())
        hub.display, changed = display, True
    ready = display and socket_up
    if ready != hub.ready:
        hub.ready, changed = ready, True
        if not ready:
            await app["player"].stop()
            await app["photos"].stop()
    if changed:
        hub.bump()


if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    web.run_app(make_app(), host="0.0.0.0", port=PORT, print=None, access_log=None)
