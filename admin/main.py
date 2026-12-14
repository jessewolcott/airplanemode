"""AirplaneMode admin service.

Public:
  GET  /api/status?tz=        internet state (online / captive / offline), how (ethernet / wifi),
                              sign-in link, what the box is doing (joining a saved network?)
  GET  /api/apps              the apps on the landing page (portal/apps.json minus the hidden ones)
  GET  /api/me                who's who: {known, id, name, avatar} for this device, + the avatar list
  PUT  /api/me                {name, avatar}               (X-AirplaneMode: 1 header required)
  DELETE /api/me                                           (forget this device's name)
Admin (password, cookie session):
  POST /api/admin/login       {password}
  POST /api/admin/logout
  GET  /api/admin/wifi        radios, hotspots (with keys), upstream config + live status,
                              saved networks, auto-join state, Ethernet status,
                              default_ssid (the box's airplane.mode-XXXXXX name),
                              known (public networks the box recognises, with autojoin)
  POST /api/admin/scan        {radio}                      -> nearby networks (known ones first,
                                                             labelled with "known")
  PUT  /api/admin/known/{id}  {autojoin}                   (let auto-join use a known network)
  POST /api/admin/upstream    {radio, ssid, encryption, key, macaddr}   (connects + saves it)
  DELETE /api/admin/upstream                                (disconnects + pauses auto-join)
  POST /api/admin/autojoin    {enabled}
  DELETE /api/admin/networks/{ssid}                         (forget a saved network)
  POST /api/admin/hotspots    {radio, ssid, encryption, key}
  PUT  /api/admin/hotspots/{id} {ssid, encryption, key, disabled}
  DELETE /api/admin/hotspots/{id}
  GET  /api/admin/devices                                   (DHCP leases + paused state + who's who name
                                                             + lost & found: here / since / last_seen)
  DELETE /api/admin/devices/history                         (clear lost & found)
  GET  /api/home                                            (who's home, for the TV board: named people
                                                             on the hotspot now who didn't opt out)
  GET  /api/where                                           (public: the country the box's internet connection
                                                             was last in, from its public IP; decision 0030)
  PUT  /api/admin/where {enabled}                           (turn that lookup on or off)
  GET  /api/tv-out                                          (public: is a TV on the box's HDMI port, and should
                                                             the kiosk show TV Board on it; decision 0031)
  PUT  /api/admin/tv-out {enabled, quiet: {on, from, to}}   (TV Board on the HDMI port on or off; quiet hours)
  PUT  /api/tv-out/app {app}                                (anyone: an app's TV page on the TV, or null = TV
                                                             Board; X-AirplaneMode: 1; decision 0036)
  POST /api/admin/devices/{mac}/pause {paused}              (internet off for one device; box apps still work)
  GET  /api/admin/usage       data used per uplink network, and on the current one
  DELETE /api/admin/usage
  GET  /api/admin/vpn         home VPN settings (never the private key) + tunnel state
  PUT  /api/admin/vpn         {config: WireGuard .conf text, enabled}
  POST /api/admin/vpn/enabled {enabled}
  PUT  /api/admin/vpn/signin  {enabled}  may the sign-in window pause the tunnel (decision 0033)
  DELETE /api/admin/vpn
  GET  /api/admin/apps        every installed app, with "enabled" (on the menu or not)
  PUT  /api/admin/apps/{id}   {enabled}                    (hide/show an app on the menu)
  GET  /api/admin/session     200 if the caller's am_admin cookie is a live session (apps ask this)
UI:
  /admin/                     the admin panel (static)

Background supervisor (every SUPERVISE_INTERVAL seconds):
  - no uplink at all (no Ethernet, no Wi-Fi link) -> join the strongest saved network in range
  - no uplink for a while -> turn on the offline popup; any uplink -> turn it off immediately
  - online -> note which country the public IP is in (GEO_URL, every 30 min; not through the home VPN)
  - full-tunnel VPN stuck behind a sign-in page -> pause it for the sign-in, web only (decision 0033)
"""
import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from router import (UPSTREAM_SECURITY, VPN_FRESH, MockRouter, OpenWrtRouter, RouterError, check_key, check_mac,
                    check_ssid)
from vpn import full_tunnel, parse_wg_conf

log = logging.getLogger("airplanemode")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

HERE = Path(__file__).parent
BACKEND = os.getenv("ROUTER_BACKEND", "openwrt")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
DEFAULT_SSID = os.getenv("DEFAULT_SSID", "")   # airplane.mode-XXXXXX, from router-setup.sh (decision 0028)
PROBE_URL = os.getenv("PROBE_URL", "http://connectivitycheck.gstatic.com/generate_204")
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
SUPERVISE_INTERVAL = float(os.getenv("SUPERVISE_INTERVAL", "30"))
AUTOJOIN = os.getenv("AUTOJOIN", "1") == "1"
OFFLINE_PORTAL = os.getenv("OFFLINE_PORTAL", "1") == "1"
JOIN_GRACE = float(os.getenv("JOIN_GRACE", "45"))        # seconds to wait for a join to come up
PORTAL_AFTER = int(os.getenv("PORTAL_AFTER_TICKS", "2"))  # ticks with no uplink before the popup turns on
MAX_TRIES = 2                                              # failed joins before skipping a network
RETRY_AFTER = 600                                          # ...for this many seconds
GEO_URL = os.getenv("GEO_URL", "https://1.1.1.1/cdn-cgi/trace")   # country of the public IP (decision 0030)
GEO_EVERY = 1800                                           # seconds between lookups that worked
GEO_RETRY = 300                                            # ...and after one that didn't (sign-in page, offline)
DRM_DIR = Path(os.getenv("DRM_DIR", "/sys/class/drm"))     # HDMI connectors: card*-HDMI-A-*/status (decision 0031)
TV_PAGE = "/tv/screen"                                     # what the HDMI kiosk shows
BOX_TZ = os.getenv("BOX_TZ", "")                           # time zone until a phone reports one (.env TZ)
TZ_RE = re.compile(r"^[A-Za-z]+(?:/[A-Za-z0-9_+\-]+){1,2}$")
TZ_KEEP = 6 * 3600                                         # phones' zones count this long
SIGNIN_AFTER = int(os.getenv("SIGNIN_AFTER_TICKS", "2"))   # stuck ticks before the sign-in window opens
SIGNIN_MAX = 900                                           # seconds a window may stay open
SIGNIN_GIVE_UP = 120                                       # ...or this long if it never finds a sign-in page
SIGNIN_QUIET = 600                                         # don't retry the same network this soon after that


def load_known(path):
    """Public networks the box recognises (decision 0029): hand-curated, open with a sign-in page."""
    try:
        nets = json.loads(Path(path).read_text(encoding="utf-8"))["networks"]
    except Exception as e:
        log.warning("could not read %s: %s", path, e)
        return []
    return [n for n in nets if n.get("id") and n.get("name") and (n.get("ssids") or n.get("prefixes"))]


KNOWN = load_known(os.getenv("KNOWN_NETWORKS", HERE / "known_networks.json"))


def known_for(ssid):
    """The known-network entry an SSID belongs to, or None."""
    for k in KNOWN:
        if ssid in k.get("ssids", ()) or any(ssid.startswith(p) for p in k.get("prefixes", ())):
            return k
    return None
SESSION_HOURS = 12

client = httpx.AsyncClient()
if BACKEND == "mock":
    router = MockRouter()
else:
    router = OpenWrtRouter(os.getenv("ROUTER_URL", "http://host.docker.internal/ubus"),
                           os.getenv("ROUTER_USER", "airplanemode"), os.getenv("ROUTER_PASSWORD", ""), client,
                           lan_ip=os.getenv("LAN_IP", "192.168.2.1"), http_port=os.getenv("HTTP_PORT", "8080"),
                           wan_iface=os.getenv("WAN_IFACE", "wan"))

# One change to the router at a time. The supervisor and admin requests share one ubus
# session, and "uci apply" applies everything staged in it, so interleaved changes could
# apply each other half-done.
router_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(_supervise_forever()) if SUPERVISE_INTERVAL > 0 else None
    yield
    if task:
        task.cancel()
    store.save_soon(every=0)  # keep data-use counts across restarts


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.exception_handler(RouterError)
async def router_error(_req, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)


# ---------------- saved networks (on the box, in the admin-data volume) ----------------
class Store:
    def __init__(self, path):
        self.path = path
        self.data = {"networks": [], "paused": False}
        try:
            self.data.update(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("could not read %s: %s", path, e)

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)

    @property
    def networks(self):
        return self.data["networks"]

    def remember(self, radio, ssid, encryption, key, macaddr):
        nets = [n for n in self.networks if n["ssid"] != ssid]
        nets.insert(0, {"ssid": ssid, "encryption": encryption, "key": key, "macaddr": macaddr,
                        "radio": radio, "last_used": time.time()})
        self.data["networks"] = nets[:50]
        self.save()

    def forget(self, ssid):
        before = len(self.networks)
        self.data["networks"] = [n for n in self.networks if n["ssid"] != ssid]
        self.save()
        return len(self.networks) != before

    def known_on(self):
        """Ids of known networks the admin lets auto-join use."""
        return set(self.data.get("known_autojoin", []))

    def public(self):
        return [{"ssid": n["ssid"], "encryption": n["encryption"], "has_key": bool(n.get("key")),
                 "macaddr": n.get("macaddr"), "last_used": n.get("last_used")} for n in self.networks]

    # ---- data use per uplink network ("Ethernet" or an SSID) ----
    def add_usage(self, name, rx, tx):
        u = self.data.setdefault("usage", {})
        now = time.time()
        e = u.setdefault(name, {"rx": 0, "tx": 0, "first": now})
        e["rx"] += rx
        e["tx"] += tx
        e["last"] = now
        if len(u) > 100:  # keep the 100 most recent networks
            for old in sorted(u, key=lambda k: u[k].get("last", 0))[:len(u) - 100]:
                del u[old]
        self._dirty = True

    def save_soon(self, every=300):
        """Counters change every tick; write them to flash at most every few minutes."""
        if getattr(self, "_dirty", False) and time.monotonic() - getattr(self, "_saved_at", -1e9) >= every:
            self.save()
            self._dirty, self._saved_at = False, time.monotonic()


store = Store(DATA_DIR / "networks.json")


# ---------------- supervisor ----------------
class Supervisor:
    def __init__(self):
        self.joining = None        # ssid we're waiting on
        self.grace_until = 0.0
        self.fails = {}            # ssid -> (count, since)
        self.down_ticks = 0
        self.last = {}             # last tick summary (for the admin panel)
        self.counters = {}         # uplink -> last byte counters seen
        self.session = None        # data used on the current uplink since it came up

    async def count_usage(self, wifi):
        """Add the bytes that went over each uplink since the last tick to that network's total."""
        try:
            now = await router.uplink_counters()
        except RouterError:
            return
        for key in list(self.counters):
            if key not in now:
                del self.counters[key]  # link went down: start over when it's back
        for key, c in now.items():
            prev = self.counters.get(key)
            self.counters[key] = c
            name = "Ethernet" if key == "ethernet" else wifi.get("ssid") or (self.session or {}).get("name")
            if prev is None or not name:
                continue
            # counters restart from 0 when the device is recreated
            rx = c["rx"] - prev["rx"] if c["rx"] >= prev["rx"] else c["rx"]
            tx = c["tx"] - prev["tx"] if c["tx"] >= prev["tx"] else c["tx"]
            store.add_usage(name, rx, tx)
            primary = "Ethernet" if "ethernet" in now else name
            if name == primary:
                if not self.session or self.session["name"] != name:
                    self.session = {"name": name, "rx": 0, "tx": 0, "since": time.time()}
                self.session["rx"] += rx
                self.session["tx"] += tx
        if not now:
            self.session = None
        store.save_soon()

    async def links(self):
        eth = await router.ethernet_status()
        wifi = await router.upstream_status()
        return eth, wifi

    def _skippable(self, ssid, now):
        count, since = self.fails.get(ssid, (0, now))
        if count >= MAX_TRIES and now - since < RETRY_AFTER:
            return True
        if now - since >= RETRY_AFTER:
            self.fails.pop(ssid, None)
        return False

    async def _autojoin(self, now):
        known_on = store.known_on()
        if not AUTOJOIN or store.data.get("paused") or not (store.networks or known_on):
            return None
        if now < self.grace_until:
            return f"waiting for {self.joining}"
        if self.joining:  # the last attempt didn't come up in time
            count, since = self.fails.get(self.joining, (0, now))
            self.fails[self.joining] = (count + 1, since)
            log.info("join of %r didn't come up (%d/%d)", self.joining, count + 1, MAX_TRIES)
            self.joining = None
        ov = await router.overview()
        radios = [r["id"] for r in ov["radios"] if not r["disabled"]]
        if not radios:
            return "no radios"
        up = ov.get("upstream") or {}
        radio = up.get("radio") if up.get("radio") in radios else (store.networks or [{}])[0].get("radio")
        radio = radio if radio in radios else radios[0]
        visible = {n["ssid"]: n for n in await router.scan(radio)}
        saved = [n for n in store.networks if n["ssid"] in visible and not self._skippable(n["ssid"], now)]
        if not saved:
            # Known public networks the admin ticked, only when no saved one is in range, and
            # only while they're open: a password network is joined only once it's saved.
            saved = [{"ssid": s, "encryption": "none"} for s, v in visible.items()
                     if v.get("security") == "none" and (k := known_for(s)) and k["id"] in known_on
                     and not self._skippable(s, now)]
        if not saved:
            return "no saved network in range"
        best = max(saved, key=lambda n: (visible[n["ssid"]].get("signal") or -999, n.get("last_used") or 0))
        log.info("auto-joining %r on %s", best["ssid"], radio)
        await router.join(radio, best["ssid"], best["encryption"], best.get("key"), best.get("macaddr"))
        self.joining = best["ssid"]
        self.grace_until = now + JOIN_GRACE
        _bust()
        return f"joining {best['ssid']}"

    async def tick(self, now=None):
        async with router_lock:
            return await self._tick(now)

    async def _tick(self, now):
        now = time.monotonic() if now is None else now
        eth, wifi = await self.links()
        linked = bool(eth.get("connected") or wifi.get("connected"))
        action = None
        if linked:
            self.down_ticks = 0
            if wifi.get("connected") and self.joining:
                self.fails.pop(self.joining, None)
            self.joining, self.grace_until = None, 0.0
            if OFFLINE_PORTAL and await router.set_offline_portal(False):
                action = "offline popup off"
        else:
            self.down_ticks += 1
            action = await self._autojoin(now)
            # don't flip the popup on while a join is in progress
            if OFFLINE_PORTAL and self.down_ticks >= PORTAL_AFTER and now >= self.grace_until:
                if await router.set_offline_portal(True):
                    action = (action + "; " if action else "") + "offline popup on"
        if linked:
            await self.count_usage(wifi)
        elif self.counters:
            self.counters, self.session = {}, None
        self.last = {"linked": linked, "ethernet": eth.get("connected"), "wifi": wifi.get("connected"),
                     "uplink": "ethernet" if eth.get("connected") else wifi.get("ssid"),
                     "action": action, "joining": self.joining}
        if action:
            log.info("supervisor: %s", action)
            _bust()
        return self.last


supervisor = Supervisor()


# ---------------- lost & found: when each device was last on the hotspot ----------------
SEEN_KEEP_DAYS = 14     # forget a device this long after it was last seen
SEEN_MAX = 300
SEEN_REJOIN = 120       # back within this many seconds = the same visit (a blip, not a new arrival)


class Presence:
    """Who is on the hotspot, from the router's Wi-Fi station lists, sampled every supervisor
    tick. Kept per MAC in the store: `since` (this visit began), `last` (last seen), `here`.
    Location data about people: only the admin sees it (decision 0025)."""

    def __init__(self):
        self.ok = None          # did the last sample work? None = not tried yet

    async def track(self, now=None):
        now = time.time() if now is None else now
        try:
            here = {s["mac"] for s in await router.stations()}
        except RouterError as e:
            if self.ok is not False:
                log.warning("lost & found: %s", e)
            self.ok = False
            return
        self.ok = True
        try:  # remember the DHCP name, for when the lease is gone
            hosts = {d["mac"]: d.get("name") for d in await router.devices()}
        except RouterError:
            hosts = {}
        seen = store.data.setdefault("seen", {})
        for mac in here:
            e = seen.setdefault(mac, {"since": now, "last": now})
            if not e.get("here") and now - e.get("last", 0) > SEEN_REJOIN:
                e["since"] = now
            e["here"], e["last"] = True, now
            if hosts.get(mac):
                e["host"] = hosts[mac]
        for mac, e in seen.items():
            if mac not in here:
                e["here"] = False
        cutoff = now - SEEN_KEEP_DAYS * 86400
        keep = sorted((m for m, e in seen.items() if e.get("last", 0) >= cutoff),
                      key=lambda m: -seen[m]["last"])[:SEEN_MAX]
        store.data["seen"] = {m: seen[m] for m in keep}
        store._dirty = True
        store.save_soon()


presence = Presence()


# ---------------- where the box is: country of the public IP (decision 0030) ----------------
def parse_trace(text):
    """The country code from Cloudflare's trace page ("loc=FR"), or None. A hotel sign-in page
    or anything else that isn't the trace page gives None."""
    m = re.search(r"^loc=([A-Z]{2})\s*$", text or "", re.M)
    return m.group(1) if m and m.group(1) not in ("XX", "T1") else None


class Locator:
    """Remembers which country the box's internet connection is in, for First aid's emergency
    numbers. One small request while online: every GEO_EVERY seconds, at once after the uplink
    comes back (a new country after a flight), never while a full home-VPN tunnel is on (the IP
    would be home's). The last answer is kept with its time, so it still helps once offline.
    The admin can turn it off; it only ever sends what every website sees, the box's IP."""

    def __init__(self):
        self.next_at = 0.0
        self.was_linked = False
        self.vpn = False

    async def check(self, linked, now=None):
        now = time.monotonic() if now is None else now
        came_back, self.was_linked = linked and not self.was_linked, bool(linked)
        if came_back:
            self.next_at = 0.0
        if store.data.get("where_off") or not linked or now < self.next_at:
            return None
        try:
            cfg = await router.vpn_config()
        except RouterError:
            cfg = None
        self.vpn = bool(cfg and cfg.get("enabled") and full_tunnel(cfg["allowed_ips"]))
        if self.vpn:
            self.next_at = now + GEO_RETRY
            return None
        code = await self.lookup()
        self.next_at = now + (GEO_EVERY if code else GEO_RETRY)
        if code:
            before = store.data.get("where") or {}
            store.data["where"] = {"country": code, "at": time.time()}
            if before.get("country") != code:
                log.info("the internet connection is in %s", code)
                store.save()
            else:
                store._dirty = True
        return code

    async def lookup(self):
        if BACKEND == "mock":
            return getattr(router, "country", None)
        try:
            r = await client.get(GEO_URL, follow_redirects=False, timeout=5)
        except Exception:
            return None
        return parse_trace(r.text) if r.status_code == 200 else None


locator = Locator()


# ---------------- home VPN vs. hotel sign-in pages (decision 0033) ----------------
class SigninWindow:
    """A full-tunnel VPN can't come up behind a hotel sign-in page: the page needs the hotel's
    network, the tunnel needs the page done. When the tunnel is stuck on an uplink (the probe
    sees a sign-in page, or nothing at all and no fresh handshake) for SIGNIN_AFTER ticks, the
    tunnel is paused and only web traffic (TCP 80/443) may go out around it, so someone can
    sign in from the landing page. As soon as the probe gets through (or after SIGNIN_MAX, or
    SIGNIN_GIVE_UP without ever seeing a sign-in page, or when the uplink goes) the tunnel comes
    back. The admin can turn this off; then the tunnel stays a strict kill switch."""

    def __init__(self):
        self.stuck = 0
        self.opened = None        # monotonic time the window opened (None = closed)
        self.saw_page = False     # did the probe see a sign-in page while it was open?
        self.uplink = None
        self.quiet = {}           # uplink -> monotonic time before which we don't try again

    def _reset(self):
        self.stuck, self.opened, self.saw_page = 0, None, False

    async def close(self, why, now, quiet=False):
        if await router.set_signin(False):
            log.info("sign-in window closed: %s", why)
        if quiet and self.uplink:
            self.quiet[self.uplink] = now + SIGNIN_QUIET
        self._reset()
        _bust()
        return f"VPN back on ({why})"

    async def check(self, linked, uplink, now=None):
        """One supervisor tick (holding router_lock). Returns what it did, or None."""
        now = time.monotonic() if now is None else now
        if uplink != self.uplink:
            self.stuck, self.uplink = 0, uplink
        cfg = await router.vpn_config()
        if not cfg or not cfg["enabled"] or not full_tunnel(cfg["allowed_ips"]):
            self._reset()
            return None
        if cfg.get("signin"):
            if self.opened is None:       # the admin service restarted with a window open
                self.opened = now
            if not linked:
                return await self.close("the uplink went away", now)
            state, _ = await probe()
            self.saw_page = self.saw_page or state == "captive"
            if state == "online":
                return await self.close("online" if self.saw_page else "no sign-in page here", now,
                                        quiet=not self.saw_page)
            if now - self.opened > SIGNIN_MAX:
                return await self.close("the sign-in took too long", now, quiet=True)
            if not self.saw_page and now - self.opened > SIGNIN_GIVE_UP:
                return await self.close("no sign-in page found", now, quiet=True)
            return None
        if self.opened is not None:   # closed by someone else (the admin turned the VPN off or on)
            self._reset()
        if store.data.get("vpn_signin_off") or not linked or now < self.quiet.get(uplink, 0):
            self.stuck = 0
            return None
        state, _ = await probe()
        if state == "online":
            self.stuck = 0
            return None
        if state != "captive":
            st = await router.vpn_status()
            hs = st.get("handshake")
            if st.get("up") is None or (hs and time.time() - hs < VPN_FRESH):
                self.stuck = 0    # can't tell, or the tunnel did just work: leave it alone
                return None
        self.stuck += 1
        if self.stuck < SIGNIN_AFTER:
            return None
        if not await router.set_signin(True):
            return None
        self._reset()
        self.opened = now
        log.info("sign-in window opened on %s: the home VPN is paused, web only", uplink)
        _bust()
        return "VPN paused for a sign-in page"

    async def online_now(self):
        """The landing page's probe got through while the window was open: close it now rather
        than at the next tick, so the gap without the tunnel stays short."""
        async with router_lock:
            cfg = await router.vpn_config()
            if cfg and cfg.get("signin"):
                self.saw_page = True
                await self.close("online", time.monotonic())


signin = SigninWindow()


async def _supervise_forever():
    await asyncio.sleep(3)
    while True:
        try:
            await supervisor.tick()
        except Exception as e:  # never let the loop die
            log.warning("supervisor tick failed: %s", e)
        try:
            async with router_lock:
                await signin.check(supervisor.last.get("linked"), supervisor.last.get("uplink"))
        except Exception as e:
            log.warning("sign-in window check failed: %s", e)
        try:
            await presence.track()
        except Exception as e:
            log.warning("lost & found failed: %s", e)
        try:
            await locator.check(supervisor.last.get("linked"))
        except Exception as e:
            log.warning("country lookup failed: %s", e)
        await asyncio.sleep(SUPERVISE_INTERVAL)


# ---------------- internet / captive portal ----------------
_status_cache = {"at": 0.0, "value": None}


def _bust():
    _status_cache["value"] = None


async def probe():
    """Ask a well-known 'are we online?' URL, the same trick phones use to spot hotel sign-in pages."""
    if BACKEND == "mock":
        state = router.internet()
        return state, ("/api/mock/portal" if state == "captive" else None)
    try:
        r = await client.get(PROBE_URL, follow_redirects=False, timeout=5)
    except Exception:
        return "offline", None
    if r.status_code == 204:
        return "online", None
    if r.status_code in (301, 302, 303, 307, 308):
        return "captive", r.headers.get("location") or PROBE_URL
    # 200 with a page instead of an empty 204: the network is serving its sign-in page
    return "captive", PROBE_URL


async def vpn_summary():
    cfg = await router.vpn_config()
    if not cfg:
        return {"configured": False}
    st = await router.vpn_status() if cfg["enabled"] else {"up": False}
    hs = st.get("handshake")
    age = int(time.time() - hs) if hs else None
    return {"configured": True, **cfg, "full_tunnel": full_tunnel(cfg["allowed_ips"]),
            "signin_window": not store.data.get("vpn_signin_off"),
            "up": st.get("up"), "handshake_age": age,
            # None = can't tell (luci-proto-wireguard not installed)
            "connected": None if st.get("up") is None else bool(age is not None and age < VPN_FRESH),
            "rx": st.get("rx"), "tx": st.get("tx")}


# ---------------- the box's time zone: whatever the phones on the hotspot say (decision 0031) ----------------
phone_tz: dict[str, tuple[str, float]] = {}   # client IP -> (zone, when), from the landing page


def note_tz(ip, zone, now=None):
    """The landing page sends each phone's time zone with its status request. Phones set it from
    the cell network when they land, so it follows the trip; the box's own clock zone doesn't."""
    if not zone or len(zone) > 64 or not TZ_RE.match(zone) or not ip:
        return
    now = time.time() if now is None else now
    phone_tz[ip] = (zone, now)
    if len(phone_tz) > 300:
        for old in sorted(phone_tz, key=lambda k: phone_tz[k][1])[:len(phone_tz) - 300]:
            del phone_tz[old]
    zone = box_tz(now)
    if zone != (store.data.get("tz") or {}).get("zone"):
        log.info("time zone (from the phones): %s", zone)
        store.data["tz"] = {"zone": zone, "at": now}
        store.save()


def box_tz(now=None):
    """The zone most phones reported in the last TZ_KEEP seconds (ties: the latest), else the
    last one remembered, else BOX_TZ, else UTC."""
    now = time.time() if now is None else now
    votes = {}
    for zone, at in phone_tz.values():
        if now - at < TZ_KEEP:
            n, last = votes.get(zone, (0, 0))
            votes[zone] = (n + 1, max(last, at))
    if votes:
        return max(votes, key=lambda z: votes[z])
    return (store.data.get("tz") or {}).get("zone") or BOX_TZ or "UTC"


@app.get("/api/status")
async def status(request: Request, refresh: bool = False, tz: str = ""):
    note_tz(client_ip(request), tz)
    now = time.monotonic()
    if refresh or not _status_cache["value"] or now - _status_cache["at"] > 10:
        try:
            eth, wifi = await supervisor.links()
        except RouterError:
            eth, wifi = {"connected": None}, {"connected": None}
        linked = eth.get("connected") or wifi.get("connected")
        # no uplink at all: don't probe (DNS may be answering with the offline popup address)
        internet, login_url = await probe() if linked or eth.get("connected") is None else ("offline", None)
        if internet == "online" and signin.opened is not None:
            asyncio.create_task(signin.online_now())
        via = "ethernet" if eth.get("connected") else "wifi" if wifi.get("connected") else None
        try:
            vpn = await vpn_summary()
        except RouterError:
            vpn = {"configured": False}
        _status_cache.update(at=now, value={
            "vpn": {k: vpn.get(k) for k in ("configured", "enabled", "connected", "signin")},
            "internet": internet, "login_url": login_url, "via": via,
            "upstream": {"ssid": wifi.get("ssid"), "connected": wifi.get("connected"), "signal": wifi.get("signal")},
            "ethernet": {"connected": eth.get("connected")},
            "joining": supervisor.joining,
            "saved_networks": len(store.networks),
            "autojoin": AUTOJOIN and not store.data.get("paused"),
            "backend": router.name,
        })
    return _status_cache["value"]


# ---------------- admin auth ----------------
# Sessions live in memory: restarting the admin service signs everyone out.
_sessions: dict[str, float] = {}
_login_lock = asyncio.Lock()   # one password check at a time, so the delay can't be run in parallel
COOKIE = "am_admin"


class Login(BaseModel):
    password: str


@app.post("/api/admin/login")
async def login(body: Login, response: Response):
    if not ADMIN_PASSWORD:
        raise HTTPException(503, "Admin is disabled: set ADMIN_PASSWORD in .env and restart.")
    async with _login_lock:
        if not hmac.compare_digest(body.password.encode(), ADMIN_PASSWORD.encode()):
            await asyncio.sleep(1.5)  # slow down guessing
            raise HTTPException(401, "Wrong password.")
    now = time.time()
    for t in [t for t, exp in _sessions.items() if exp < now]:
        del _sessions[t]
    token = secrets.token_urlsafe(32)
    _sessions[token] = time.time() + SESSION_HOURS * 3600
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=SESSION_HOURS * 3600, path="/")
    return {"ok": True}


def require_admin(request: Request):
    token = request.cookies.get(COOKIE)
    exp = _sessions.get(token or "")
    if not exp or exp < time.time():
        _sessions.pop(token or "", None)
        raise HTTPException(401, "Please sign in.")
    # cross-site form posts can't set custom headers; our own pages always do
    if request.method != "GET" and request.headers.get("x-airplanemode") != "1":
        raise HTTPException(403, "Missing request header.")
    return token


@app.post("/api/admin/logout")
async def logout(response: Response, token: str = Depends(require_admin)):
    _sessions.pop(token, None)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@app.get("/api/admin/session")
async def session(_token: str = Depends(require_admin)):
    """200 if the caller's cookie is a live admin session. Apps (Drop) ask this, passing the
    cookie the browser sent them, to know whether the person using them is the admin."""
    return {"ok": True}


# ---------------- apps on the landing page ----------------
# The installed apps are listed in portal/apps.json (mounted read-only). The admin can hide an
# app from the menu; hidden ids are kept with the other settings. Hidden means "not on the menu
# and not offered by other apps" (Drop's "Play in..."); the app's own address still works.
APPS_FILE = Path(os.getenv("APPS_FILE", "/config/apps.json"))


def profile_on(name):
    """Whether a compose profile runs. Compose passes COMPOSE_PROFILES (maybe empty); unset means
    not run by compose (tests): all on."""
    profiles = os.getenv("COMPOSE_PROFILES")
    return profiles is None or name in re.split(r"[,\s]+", profiles)


def model_on():
    """Whether the shared model (and so the apps that need it) runs: the "llm" compose profile."""
    return profile_on("llm")


def installed_apps():
    try:
        apps = json.loads(APPS_FILE.read_text(encoding="utf-8"))
        apps = [a for a in apps if isinstance(a, dict) and isinstance(a.get("id"), str)]
        # Model apps don't run without the model (GL.iNet lite profile), so they aren't installed.
        return apps if model_on() else [a for a in apps if not a.get("uses_llm")]
    except FileNotFoundError:
        return []
    except Exception as e:
        log.warning("could not read %s: %s", APPS_FILE, e)
        return []


def hidden_apps():
    return set(store.data.get("hidden_apps", []))


@app.get("/api/apps")
async def apps_on_menu():
    hidden = hidden_apps()
    return [a for a in installed_apps() if a["id"] not in hidden]


@app.get("/api/admin/apps")
async def apps_admin(_token: str = Depends(require_admin)):
    hidden = hidden_apps()
    return {"apps": [{**a, "enabled": a["id"] not in hidden} for a in installed_apps()]}


class AppSwitch(BaseModel):
    enabled: bool


@app.put("/api/admin/apps/{app_id}")
async def app_switch(app_id: str, body: AppSwitch, _token: str = Depends(require_admin)):
    if app_id not in {a["id"] for a in installed_apps()}:
        raise HTTPException(404, "No such app.")
    hidden = hidden_apps()
    hidden.discard(app_id) if body.enabled else hidden.add(app_id)
    store.data["hidden_apps"] = sorted(hidden)
    store.save()
    return {"ok": True, "enabled": body.enabled}


# ---------------- who's who: a name and an emoji per device, no accounts ----------------
# A device is recognised by its MAC (its IP looked up in the DHCP leases), so every browser on
# a phone gets the same name, and by a long-lived cookie as well, for when there's no lease
# (dev stack, a laptop on Ethernet with a fixed IP) or the phone's random MAC changes.
# people: {pid: {name, avatar, updated}}; who_links: {"mac:<mac>" | "tok:<cookie>": pid}.
# Apps get "id": a hash of pid, so they never see MACs.
WHO_COOKIE = "am_who"
AVATARS = ["🦊", "🐼", "🐙", "🦉", "🐢", "🦁", "🐧", "🐝", "🦋", "🐳", "🦜", "🐨",
           "🌵", "🌻", "🍄", "🌙", "⭐", "🔥", "🌊", "⛰️", "✈️", "🚂", "⛵", "🎈"]
MAX_PEOPLE = 300
NAME_MAX = 20
_leases = {"at": -1e9, "by_ip": {}}


class Me(BaseModel):
    name: str
    avatar: str
    on_tv: bool | None = None   # show me on the TV's "who's home" (None = keep as is; new people: yes)


def check_name(name):
    name = " ".join(name.split())  # trims and folds runs of spaces, tabs, newlines
    if not name or any(ord(ch) < 32 or 0x7f <= ord(ch) < 0xa0 for ch in name):
        raise HTTPException(400, "Pick a name.")
    if len(name) > NAME_MAX:
        raise HTTPException(400, f"Keep the name to {NAME_MAX} characters.")
    return name


async def mac_for(ip):
    """The MAC holding a DHCP lease for this IP, or None. Leases are cached for 10 s; a miss
    refreshes at most every 3 s, so a phone that just joined is found quickly."""
    if not ip:
        return None
    age = time.monotonic() - _leases["at"]
    if age > 10 or (ip not in _leases["by_ip"] and age > 3):
        try:
            devs = await router.devices()
            _leases["by_ip"] = {d["ip"]: d["mac"] for d in devs if d.get("ip") and d.get("mac")}
        except RouterError:
            _leases["by_ip"] = {}
        _leases["at"] = time.monotonic()
    return _leases["by_ip"].get(ip)


def _who_token(request):
    tok = request.cookies.get(WHO_COOKIE) or ""
    return tok if re.fullmatch(r"[A-Za-z0-9_-]{20,64}", tok) else None


def _person_id(pid):
    secret = store.data.get("who_secret")
    if not secret:  # made once per box, so ids stay the same across restarts
        secret = store.data["who_secret"] = secrets.token_hex(16)
        store.save()
    return hmac.new(secret.encode(), pid.encode(), "sha256").hexdigest()[:16]


async def _who(request, response):
    """(pid or None, link keys for this caller). Sets the cookie if the browser has none."""
    tok = _who_token(request)
    if not tok:
        tok = secrets.token_urlsafe(24)
        response.set_cookie(WHO_COOKIE, tok, httponly=True, samesite="lax", max_age=365 * 86400, path="/")
    mac = await mac_for(client_ip(request))
    keys = ([f"mac:{mac}"] if mac else []) + [f"tok:{tok}"]
    links, people = store.data.setdefault("who_links", {}), store.data.setdefault("people", {})
    pid = next((links[k] for k in keys if links.get(k) in people), None)
    if pid and any(links.get(k) != pid for k in keys):  # new browser or new random MAC: same person
        links.update({k: pid for k in keys})
        store.save()
    return pid, keys


def _me(pid):
    p = store.data.get("people", {}).get(pid) if pid else None
    if not p:
        return {"known": False, "id": None, "name": None, "avatar": None, "on_tv": None}
    return {"known": True, "id": _person_id(pid), "name": p["name"], "avatar": p["avatar"],
            "on_tv": p.get("on_tv", True)}


def _require_header(request):
    if request.headers.get("x-airplanemode") != "1":  # blocks cross-site form posts
        raise HTTPException(403, "Missing request header.")


@app.get("/api/me")
async def get_me(request: Request, response: Response):
    """Who is asking: {known, id, name, avatar}. Apps' backends may call this on
    http://admin:8000 passing on the request's X-Forwarded-For and the am_who cookie."""
    pid, _ = await _who(request, response)
    return {**_me(pid), "avatars": AVATARS}


@app.put("/api/me")
async def put_me(body: Me, request: Request, response: Response):
    _require_header(request)
    name = check_name(body.name)
    if body.avatar not in AVATARS:
        raise HTTPException(400, "Pick one of the pictures.")
    pid, keys = await _who(request, response)
    people, links = store.data["people"], store.data["who_links"]
    pid = pid or secrets.token_hex(8)
    on_tv = body.on_tv if body.on_tv is not None else people.get(pid, {}).get("on_tv", True)
    people[pid] = {"name": name, "avatar": body.avatar, "on_tv": on_tv, "updated": time.time()}
    links.update({k: pid for k in keys})
    if len(people) > MAX_PEOPLE:  # forget the people who haven't changed their name for longest
        for old in sorted(people, key=lambda p: people[p].get("updated", 0))[:len(people) - MAX_PEOPLE]:
            del people[old]
        store.data["who_links"] = {k: v for k, v in links.items() if v in people}
    store.save()
    return _me(pid)


@app.delete("/api/me")
async def delete_me(request: Request, response: Response):
    _require_header(request)
    pid, _ = await _who(request, response)
    if pid:
        store.data["people"].pop(pid, None)
        store.data["who_links"] = {k: v for k, v in store.data["who_links"].items() if v != pid}
        store.save()
    return _me(None)


@app.get("/api/home")
async def home():
    """Who's home, for the TV board (decision 0027): the who's who name and picture of everyone
    whose phone is on the hotspot right now, unless they said not to. No times, no MACs, nobody
    unnamed. `tracking: false` = the box can't tell right now (no station lists)."""
    if presence.ok is not True:
        return {"tracking": False, "people": []}
    links, people = store.data.get("who_links", {}), store.data.get("people", {})
    out = {}
    for mac, e in store.data.get("seen", {}).items():
        pid = links.get(f"mac:{mac}")
        p = people.get(pid) if e.get("here") and pid else None
        if p and p.get("on_tv", True):
            out[pid] = {"name": p["name"], "avatar": p["avatar"]}
    return {"tracking": True, "people": sorted(out.values(), key=lambda p: p["name"].casefold())}


class Where(BaseModel):
    enabled: bool


@app.get("/api/where")
async def where():
    """Public (decision 0030): the country the box's internet connection was last in. Apps
    (First aid) weigh it against the phone's own time zone; it goes stale while offline."""
    on = not store.data.get("where_off")
    w = store.data.get("where") if on else None
    return {"enabled": on, "country": w["country"] if w else None,
            "age_s": max(0, int(time.time() - w["at"])) if w else None, "vpn": locator.vpn}


@app.put("/api/admin/where")
async def set_where(body: Where, _=Depends(require_admin)):
    store.data["where_off"] = not body.enabled
    if not body.enabled:
        store.data.pop("where", None)
    locator.next_at = 0.0
    store.save()
    return await where()


# ---------------- TV on the box's HDMI port (decision 0031) ----------------
mock_hdmi = None if BACKEND != "mock" else False   # mock: None = no port, False = nothing plugged in, True = a TV


def hdmi_status():
    """{available, connected, outputs}: the box's HDMI connectors from sysfs (the kernel's DRM
    driver). No connectors (GL.iNet, a PC, a kernel without the display driver) = not available."""
    if BACKEND == "mock" and mock_hdmi is not None:
        return {"available": True, "connected": bool(mock_hdmi), "outputs": ["HDMI-A-1"] if mock_hdmi else []}
    outputs, found = [], False
    for d in sorted(DRM_DIR.glob("card*-HDMI-A-*")):
        found = True
        try:
            if (d / "status").read_text().strip() == "connected":
                outputs.append(d.name.split("-", 1)[1])
        except OSError:
            continue
    return {"available": found, "connected": bool(outputs), "outputs": outputs}


def box_address():
    """What a phone on the hotspot types to reach the box (TV Board shows it on the TV: the
    kiosk itself reaches the box as "proxy", which phones can't). The IP, not airplane.mode:
    phones using Private DNS can't resolve the local name."""
    ip, port = os.getenv("LAN_IP", "192.168.2.1"), os.getenv("HTTP_PORT", "8080")
    return ip if port == "80" else f"{ip}:{port}"


TV_APP_MAX = 4 * 3600                       # an app on the TV goes back to TV Board after this
TV_PAGE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9/_.-]{0,63}")
HHMM_RE = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
QUIET_DEFAULT = {"on": False, "from": "23:00", "to": "07:00"}


class Quiet(BaseModel):
    on: bool
    start: str = Field(alias="from")
    to: str


class TvOut(BaseModel):
    enabled: bool | None = None
    quiet: Quiet | None = None


class TvApp(BaseModel):
    app: str | None = None


def tv_apps():
    """Apps with a TV page (apps.json "tv", relative to the app's path) that are on the menu."""
    hidden, out = hidden_apps(), []
    for a in installed_apps():
        page, path = a.get("tv"), a.get("path")
        if a["id"] in hidden or not isinstance(page, str) or not isinstance(path, str):
            continue
        if not TV_PAGE_RE.fullmatch(page) or ".." in page or not re.fullmatch(r"/[a-z0-9-]+/", path):
            continue
        out.append({"id": a["id"], "name": a.get("name") or a["id"], "page": path + page})
    return out


def tv_app_now(now=None):
    """The app on the TV, or None (dropped after TV_APP_MAX, or once it's hidden or gone)."""
    cur = store.data.get("tv_app")
    if not cur:
        return None
    now = time.time() if now is None else now
    match = next((a for a in tv_apps() if a["id"] == cur.get("id")), None)
    if not match or now - cur.get("since", 0) > TV_APP_MAX:
        store.data.pop("tv_app", None)
        store.save()
        return None
    # ?addr= like TV Board's page: inside the kiosk the box is "proxy", which phones can't open
    return {**match, "page": f"{match['page']}?addr={box_address()}", "by": cur.get("by"), "since": cur.get("since")}


def quiet_now(q, zone, now=None):
    """Are we inside the quiet hours [from, to) in the box's time zone? (Over midnight works.)"""
    if not q.get("on"):
        return False
    try:
        local = datetime.fromtimestamp(time.time() if now is None else now, ZoneInfo(zone))
    except Exception:
        local = datetime.fromtimestamp(time.time() if now is None else now, timezone.utc)
    hm = local.strftime("%H:%M")
    a, b = q["from"], q["to"]
    return (a <= hm < b) if a <= b else (hm >= a or hm < b)


@app.get("/api/tv-out")
async def tv_out():
    """Public. The kiosk container polls this: `show` = a TV is plugged in, the admin didn't
    turn it off, and TV Board is installed and on the menu. `app` = an app's TV page shown
    instead of TV Board (decision 0036); `quiet` = the admin's quiet hours."""
    h = hdmi_status()
    enabled = not store.data.get("tv_out_off")
    board = any(a["id"] == "tv" for a in installed_apps()) and "tv" not in hidden_apps()
    zone = box_tz()
    q = {**QUIET_DEFAULT, **(store.data.get("tv_quiet") or {})}
    # kiosk: the "hdmi" profile (the kiosk container) runs; without it nothing draws on the TV.
    return {**h, "enabled": enabled, "board": board, "kiosk": profile_on("hdmi"), "page": f"{TV_PAGE}?addr={box_address()}", "tz": zone,
            "show": h["connected"] and enabled and board,
            "app": tv_app_now(), "apps": tv_apps(), "quiet": {**q, "now": quiet_now(q, zone)}}


@app.put("/api/admin/tv-out")
async def set_tv_out(body: TvOut, _=Depends(require_admin)):
    if body.enabled is not None:
        store.data["tv_out_off"] = not body.enabled
    if body.quiet is not None:
        for v in (body.quiet.start, body.quiet.to):
            if not HHMM_RE.fullmatch(v):
                raise HTTPException(400, "Times are HH:MM, like 23:00.")
        store.data["tv_quiet"] = {"on": body.quiet.on, "from": body.quiet.start, "to": body.quiet.to}
    store.save()
    return await tv_out()


@app.put("/api/tv-out/app")
async def set_tv_app(body: TvApp, request: Request, response: Response):
    """Anyone on the hotspot: put an app's TV page on the TV, or go back to TV Board (null)."""
    _require_header(request)
    if body.app is None:
        if store.data.pop("tv_app", None) is not None:
            store.save()
        return await tv_out()
    match = next((a for a in tv_apps() if a["id"] == body.app), None)
    if not match:
        raise HTTPException(404, "That app can't go on the TV.")
    state = await tv_out()
    if not state["show"] or not state["kiosk"]:
        raise HTTPException(409, "The TV isn't on. Plug it in, or switch TV Board on.")
    pid, _ = await _who(request, response)
    me = _me(pid)
    store.data["tv_app"] = {"id": match["id"], "since": time.time(),
                            "by": {"name": me["name"], "avatar": me["avatar"]} if me["known"] else None}
    store.save()
    return await tv_out()


def person_for_mac(mac):
    p = store.data.get("people", {}).get(store.data.get("who_links", {}).get(f"mac:{mac}", ""))
    return {"name": p["name"], "avatar": p["avatar"]} if p else None


# ---------------- admin: Wi-Fi ----------------
class Scan(BaseModel):
    radio: str


class Upstream(BaseModel):
    radio: str
    ssid: str
    encryption: str
    key: str | None = None
    macaddr: str | None = None


class AutoJoin(BaseModel):
    enabled: bool


class Known(BaseModel):
    autojoin: bool


class NewHotspot(BaseModel):
    radio: str
    ssid: str
    encryption: str
    key: str | None = None


class Hotspot(BaseModel):
    ssid: str
    encryption: str
    key: str | None = None
    disabled: bool = False


@app.get("/api/admin/wifi")
async def wifi(_=Depends(require_admin)):
    ov = await router.overview()
    ov["upstream_status"] = await router.upstream_status()
    ov["ethernet"] = await router.ethernet_status()
    ov["saved"] = store.public()
    ov["autojoin"] = {"enabled": AUTOJOIN, "paused": bool(store.data.get("paused")),
                      "joining": supervisor.joining, "last": supervisor.last}
    ov["offline_popup"] = await router.portal_mode()
    ov["backend"] = router.name
    ov["default_ssid"] = DEFAULT_SSID or getattr(router, "default_ssid", "")
    on = store.known_on()
    ov["known"] = [{**k, "autojoin": k["id"] in on} for k in KNOWN]
    return ov


@app.post("/api/admin/scan")
async def scan(body: Scan, _=Depends(require_admin)):
    nets = await router.scan(body.radio)
    for n in nets:
        k = known_for(n["ssid"])
        if k:
            # a known name with a password isn't the public network the list means
            n["known"] = {"id": k["id"], "name": k["name"], "kind": k["kind"], "note": k.get("note"),
                          "open": n.get("security") == "none"}
    # known open networks first, then by signal (router.scan already sorts by signal)
    nets.sort(key=lambda n: not (n.get("known") or {}).get("open"))
    return {"networks": nets}


@app.put("/api/admin/known/{kid}")
async def set_known(kid: str, body: Known, _=Depends(require_admin)):
    if not any(k["id"] == kid for k in KNOWN):
        raise HTTPException(404, "No known network with that id.")
    on = store.known_on()
    if body.autojoin:
        on.add(kid)
    else:
        on.discard(kid)
    store.data["known_autojoin"] = sorted(on)
    store.save()
    return {"ok": True}


@app.post("/api/admin/upstream")
async def join(body: Upstream, _=Depends(require_admin)):
    # validate before touching anything, so a typo doesn't get saved
    ssid = check_ssid(body.ssid)
    key = check_key(body.encryption, body.key, UPSTREAM_SECURITY)
    mac = check_mac(body.macaddr)
    async with router_lock:
        await router.join(body.radio, ssid, body.encryption, key, mac)
    store.remember(body.radio, ssid, body.encryption, key, mac)
    store.data["paused"] = False
    store.save()
    supervisor.joining, supervisor.grace_until = ssid, time.monotonic() + JOIN_GRACE
    supervisor.fails.pop(ssid, None)
    _bust()
    return {"ok": True}


@app.delete("/api/admin/upstream")
async def leave(_=Depends(require_admin)):
    async with router_lock:
        await router.leave()
    store.data["paused"] = True  # otherwise auto-join would reconnect straight away
    store.save()
    supervisor.joining, supervisor.grace_until = None, 0.0
    _bust()
    return {"ok": True}


@app.post("/api/admin/autojoin")
async def set_autojoin(body: AutoJoin, _=Depends(require_admin)):
    store.data["paused"] = not body.enabled
    store.save()
    _bust()
    return {"ok": True}


@app.delete("/api/admin/networks/{ssid:path}")  # :path, since SSIDs may contain "/"
async def forget(ssid: str, _=Depends(require_admin)):
    if not store.forget(ssid):
        raise HTTPException(404, "No saved network with that name.")
    return {"ok": True}


@app.post("/api/admin/hotspots")
async def add_hotspot(body: NewHotspot, _=Depends(require_admin)):
    async with router_lock:
        return {"id": await router.add_hotspot(body.radio, body.ssid, body.encryption, body.key)}


@app.put("/api/admin/hotspots/{hid}")
async def save_hotspot(hid: str, body: Hotspot, _=Depends(require_admin)):
    async with router_lock:
        await router.save_hotspot(hid, body.ssid, body.encryption, body.key, body.disabled)
    return {"ok": True}


@app.delete("/api/admin/hotspots/{hid}")
async def delete_hotspot(hid: str, _=Depends(require_admin)):
    async with router_lock:
        await router.delete_hotspot(hid)
    return {"ok": True}


# ---------------- admin: devices ----------------
class Pause(BaseModel):
    paused: bool


def client_ip(request: Request):
    # Caddy sets X-Forwarded-For to the real client address (it ignores one sent by the client).
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[-1].strip() or (request.client.host if request.client else None)


@app.get("/api/admin/devices")
async def devices(request: Request, _=Depends(require_admin)):
    """DHCP leases plus lost & found: every device seen on the hotspot in the last
    SEEN_KEEP_DAYS, with `here`, `since` and `last_seen` (null while there's no station data)."""
    me = client_ip(request)
    seen = store.data.get("seen", {})
    tracked = presence.ok is True
    out = {d["mac"]: dict(d) for d in await router.devices()}
    for mac, e in seen.items():
        if mac not in out:  # the lease is gone, but we saw it
            out[mac] = {"mac": mac, "ip": None, "name": e.get("host") or "", "expires": None, "paused": False}
    for mac, d in out.items():
        e = seen.get(mac) or {}
        d.update(you=bool(me and d.get("ip") == me), person=person_for_mac(mac),
                 here=bool(e.get("here")) if tracked else None, since=e.get("since") if e.get("here") else None,
                 last_seen=e.get("last"))
        if not d["name"] and e.get("host"):
            d["name"] = e["host"]
    # here now (by name) first, then the ones that left (most recent first), then the rest
    order = sorted(out.values(), key=lambda d: (d["name"] == "", d["name"].lower(), d["mac"]))
    order.sort(key=lambda d: (0 if d["here"] else 1 if d["last_seen"] else 2, -(d["last_seen"] or 0) if not d["here"] else 0))
    return {"devices": order, "tracking": tracked, "keep_days": SEEN_KEEP_DAYS}


@app.delete("/api/admin/devices/history")
async def forget_seen(_=Depends(require_admin)):
    """Clear lost & found (who was here when). Devices still on the hotspot reappear next tick."""
    store.data["seen"] = {}
    store.save()
    return {"ok": True}


@app.post("/api/admin/devices/{mac}/pause")
async def pause_device(mac: str, body: Pause, _=Depends(require_admin)):
    async with router_lock:
        await router.set_device_paused(mac, body.paused)
    return {"ok": True}


# ---------------- admin: data use ----------------
@app.get("/api/admin/usage")
async def usage(_=Depends(require_admin)):
    u = store.data.get("usage", {})
    nets = sorted(({"name": k, **v} for k, v in u.items()), key=lambda e: -e.get("last", 0))
    return {"current": supervisor.session, "linked": bool(supervisor.last.get("linked")), "networks": nets}


@app.delete("/api/admin/usage")
async def reset_usage(_=Depends(require_admin)):
    store.data["usage"] = {}
    if supervisor.session:
        supervisor.session.update(rx=0, tx=0, since=time.time())
    store.save()
    return {"ok": True}


# ---------------- admin: home VPN ----------------
class VpnConfig(BaseModel):
    config: str
    enabled: bool = True


class VpnEnabled(BaseModel):
    enabled: bool


@app.get("/api/admin/vpn")
async def get_vpn(_=Depends(require_admin)):
    return await vpn_summary()


@app.put("/api/admin/vpn")
async def put_vpn(body: VpnConfig, _=Depends(require_admin)):
    cfg = parse_wg_conf(body.config)  # validate before touching the router
    async with router_lock:
        await router.set_vpn(cfg, body.enabled)
    _bust()
    return {"ok": True}


@app.post("/api/admin/vpn/enabled")
async def vpn_enabled(body: VpnEnabled, _=Depends(require_admin)):
    async with router_lock:
        await router.set_vpn_enabled(body.enabled)
    _bust()
    return {"ok": True}


class SigninSetting(BaseModel):
    enabled: bool


@app.put("/api/admin/vpn/signin")
async def vpn_signin(body: SigninSetting, _=Depends(require_admin)):
    store.data["vpn_signin_off"] = not body.enabled
    store.save()
    if not body.enabled:
        async with router_lock:
            await signin.close("turned off by the admin", time.monotonic())
    _bust()
    return {"ok": True, "enabled": body.enabled}


@app.delete("/api/admin/vpn")
async def delete_vpn(_=Depends(require_admin)):
    async with router_lock:
        await router.remove_vpn()
    _bust()
    return {"ok": True}


# ---------------- mock-only: pretend hotel sign-in page and travel controls ----------------
if BACKEND == "mock":
    @app.get("/api/mock/portal", response_class=HTMLResponse)
    async def mock_portal():
        return """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>Harbor Hotel Wi-Fi</title>
<body style="font-family:system-ui;max-width:420px;margin:40px auto;padding:0 16px;background:#f4f1ea;color:#222">
<h1 style="font-size:1.4rem">Welcome to Harbor Hotel</h1>
<p>(Pretend sign-in page from the mock router.) Accept the terms to get online.</p>
<form method=post><label><input type=checkbox required> I accept the terms of use</label>
<p><button style="padding:10px 18px;font-size:1rem">Connect</button></p></form></body>"""

    @app.post("/api/mock/portal")
    async def mock_portal_accept():
        router.clear_portal()
        _bust()
        return RedirectResponse("/?signed-in=1", status_code=303)

    class MockWorld(BaseModel):
        ethernet: bool | None = None
        in_range: list[str] | None = None
        away: list[str] | None = None   # device names or MACs that left the hotspot
        country: str | None = None      # where the public IP is (decision 0030), e.g. "JP"
        hdmi: bool | None = None        # a TV plugged into the HDMI port (decision 0031)

    @app.post("/api/mock/world")
    async def mock_world(body: MockWorld):
        """Simulate travel: plug/unplug Ethernet, change which networks are in range, walk
        devices off the hotspot (lost & found)."""
        if body.ethernet is not None:
            router.ethernet = body.ethernet
        if body.in_range is not None:
            router.in_range = set(body.in_range)
        if body.away is not None:
            router.away = {d["mac"] for d in router.devices_list if d["mac"] in body.away or d["name"] in body.away}
        if body.hdmi is not None:
            global mock_hdmi
            mock_hdmi = body.hdmi
        if body.country is not None:
            router.country = body.country.upper()[:2] or None
            locator.next_at = 0.0
        result = await supervisor.tick()
        await presence.track()
        await locator.check(supervisor.last.get("linked"))
        _bust()
        return {"ethernet": router.ethernet, "in_range": sorted(router.in_range),
                "away": sorted(router.away), "offline_popup": router.portal_on, "tick": result,
                "country": router.country, "hdmi": mock_hdmi}


app.mount("/admin", StaticFiles(directory=HERE / "static", html=True), name="admin")
