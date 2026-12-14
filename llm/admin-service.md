# Admin service (`admin/main.py`)

A single FastAPI app (~1440 lines) plus two helper modules:
- `admin/router.py`: router backends (OpenWrt over ubus, and a mock). See [router-control.md](router-control.md).
- `admin/vpn.py`: WireGuard config parser. See [vpn-devices-usage.md](vpn-devices-usage.md).
- `admin/static/index.html`: the admin panel. See [frontends.md](frontends.md).

The module docstring (`main.py:1-59`) lists the endpoints.

## Layout of `main.py`

| Lines | Part |
|---|---|
| 83-132 | Config from env vars (incl. `GEO_URL`, `GEO_EVERY`, `GEO_RETRY`, decision 0030; `DRM_DIR`, `TV_PAGE`, `BOX_TZ`, `TZ_RE`, `TZ_KEEP`, decision 0031); the known-networks list (`load_known`, `KNOWN`, `known_for`, decision 0029) |
| 135-141 | `httpx.AsyncClient` + router backend selection |
| 146 | `router_lock = asyncio.Lock()` |
| 149-158 | `lifespan`: starts the supervisor task, flushes usage on shutdown. `FastAPI(docs_url=None, redoc_url=None, openapi_url=None)`, so there's no Swagger |
| 161-163 | `RouterError` → HTTP 400 `{"detail": msg}` |
| 166-233 | `Store`: `networks.json` |
| 236-361 | `Supervisor` (see [supervisor.md](supervisor.md)) |
| 364-411 | Lost & found: `Presence` (decision 0025) |
| 414-471 | Where the box is: `parse_trace`, `Locator` (decision 0030; see [supervisor.md](supervisor.md#country-of-the-public-ip-locator)) |
| 473-563 | Home VPN vs. hotel sign-in pages: `SigninWindow`, `signin` (decision 0033; see [vpn-devices-usage.md](vpn-devices-usage.md#sign-in-window-decision-0033)) |
| 566-586 | `_supervise_forever`: supervisor tick, then `signin.check` (under `router_lock`), then presence, then locator |
| 589-626 | Status cache, `probe()`, `vpn_summary()` |
| 629-661 | The box's time zone from the phones: `phone_tz`, `note_tz`, `box_tz` (decision 0031) |
| 664-693 | `GET /api/status` |
| 696-747 | Sessions, login/logout, `require_admin`, `/api/admin/session` |
| 750-810 | App menu: `profile_on`, `model_on`, `/api/apps`, `/api/admin/apps`, `PUT /api/admin/apps/{id}` |
| 813-977 | Who's who: `/api/me` (decision 0021), `GET /api/home` (decision 0027); `GET /api/where` and `PUT /api/admin/where` (decision 0030) |
| 980-1118 | TV on the HDMI port: `hdmi_status`, `box_address`, `GET /api/tv-out`, `PUT /api/admin/tv-out` (decision 0031); apps on the TV and quiet hours: `TV_APP_MAX`, `TV_PAGE_RE`, `HHMM_RE`, `QUIET_DEFAULT`, `tv_apps`, `tv_app_now`, `quiet_now`, `PUT /api/tv-out/app` (decision 0036) |
| 1121-1123 | `person_for_mac` (who's who names in the device list) |
| 1126-1265 | Wi-Fi: wifi overview, scan (known labels), known auto-join switch, upstream join/leave, autojoin, forget, hotspots |
| 1268-1315 | Devices + pause + lost & found list |
| 1318-1332 | Data use |
| 1335-1387 | Home VPN |
| 1390-1437 | Mock-only endpoints (`ROUTER_BACKEND=mock`) |
| 1440 | `app.mount("/admin", StaticFiles(directory=static, html=True))` |

## Configuration (env vars read by `main.py`)

| Var | Default | Meaning |
|---|---|---|
| `ROUTER_BACKEND` | `openwrt` | `mock` selects `MockRouter` and enables `/api/mock/*` |
| `ROUTER_URL` | `http://host.docker.internal/ubus` | ubus JSON-RPC endpoint (uhttpd) |
| `ROUTER_USER` | `airplanemode` | rpcd login |
| `ROUTER_PASSWORD` | empty | Empty means every router call raises "ROUTER_PASSWORD isn't set" |
| `ADMIN_PASSWORD` | empty | Empty means login returns **503** ("Admin is disabled") |
| `KNOWN_NETWORKS` | `admin/known_networks.json` | The known public networks list (decision 0029). Unreadable → empty list, warning logged |
| `GEO_URL` | `https://1.1.1.1/cdn-cgi/trace` | Where `Locator` asks for the public IP's country (decision 0030). Must answer with a `loc=XX` line |
| `DRM_DIR` | `/sys/class/drm` | Where `hdmi_status()` looks for `card*-HDMI-A-*/status` (decision 0031; the tests point it at a fake dir) |
| `BOX_TZ` | empty (compose passes `.env`'s `TZ`) | The TV's time zone until a phone reports one (decision 0031); then UTC |
| `COMPOSE_PROFILES` | unset = all on | `profile_on()`: `llm` (model apps on the menu, decision 0017), `hdmi` (the kiosk runs: `kiosk` in `GET /api/tv-out`) |
| `DEFAULT_SSID` | empty | `airplane.mode-XXXXXX`, written to `.env` by router-setup.sh (decision 0028). Returned as `default_ssid` by `GET /api/admin/wifi`; empty falls back to the backend's `default_ssid` (mock only) |
| `LAN_IP` | `192.168.2.1` in code (compose passes `${LAN_IP:-127.0.0.1}`) | DNAT target for the offline popup |
| `HTTP_PORT` | `8080` | DNAT target port |
| `WAN_IFACE` | `wan` | Wired WAN interface name (status + counters) |
| `PROBE_URL` | `http://connectivitycheck.gstatic.com/generate_204` | Captive-portal probe (not set in compose) |
| `DATA_DIR` | `/data` | Where `networks.json` lives |
| `SUPERVISE_INTERVAL` | `30` (dev: `5`) | Seconds between ticks. `0` means no supervisor task (the tests use this) |
| `AUTOJOIN` | `1` | `0` turns auto-join off entirely |
| `OFFLINE_PORTAL` | `1` | `0` turns the offline popup off entirely |
| `JOIN_GRACE` | `45` (dev: `6`) | Seconds to wait for a join to come up |
| `PORTAL_AFTER_TICKS` | `2` | Down ticks before the popup turns on (`PORTAL_AFTER`) |
| `SIGNIN_AFTER_TICKS` | `2` | Stuck ticks before the home VPN's sign-in window opens (`SIGNIN_AFTER`, decision 0033; not set in compose) |
| `APPS_FILE` | `/config/apps.json` | Installed-apps catalogue (bind mount of `portal/apps.json`) |

Constants: `MAX_TRIES = 2` failed joins, then skip for `RETRY_AFTER = 600` s.
`SESSION_HOURS = 12`. Sign-in window (decision 0033): `SIGNIN_MAX = 900` s open at most,
`SIGNIN_GIVE_UP = 120` s if no sign-in page is ever seen, then `SIGNIN_QUIET = 600` s before
that uplink is tried again.

## Concurrency: `router_lock`

The supervisor and HTTP handlers share **one** ubus session (`OpenWrtRouter.sid`). A
`uci apply` applies *everything staged in that session*, so two interleaved changes could
apply each other half-done. Every handler that changes the router does
`async with router_lock:`, and `Supervisor.tick()` holds it for the whole tick
(`main.py:325-327`). `signin.check()` takes it right after the tick, and
`signin.online_now()` (started by `/api/status`) takes it too. Handlers that only touch the local `Store` (autojoin, forget, app
switches, usage reset) don't take it. Read-only handlers (wifi overview, scan, devices
list, vpn summary, status) don't take it either. `test_router_changes_are_serialized` checks
the ordering.

Note: `POST /api/admin/scan` doesn't take the lock, but the supervisor's own scan runs inside
its tick.

## Store (`networks.json`)

`Store(DATA_DIR / "networks.json")` (`main.py:167-233`). It's loaded at import time. A missing
file is fine, and a corrupt file logs a warning and starts with defaults. `save()` writes
`networks.tmp` with `indent=1`, `chmod 600`, then atomically replaces the real file. OS errors
are logged, never raised.

```jsonc
{
  "networks": [            // most recent first, max 50; one entry per SSID
    {"ssid": "CoffeeCorner", "encryption": "psk2", "key": "latte2024",
     "macaddr": null, "radio": "radio1", "last_used": 1763700000.0}
  ],
  "paused": false,         // auto-join paused (set by Disconnect, cleared by Connect/Resume)
  "usage": {               // data use per uplink name ("Ethernet" or an SSID), max 100 (oldest "last" dropped)
    "CoffeeCorner": {"rx": 123, "tx": 45, "first": 1763700000.0, "last": 1763703600.0}
  },
  "hidden_apps": ["cinema"],  // app ids switched off in the admin panel (sorted)
  "known_autojoin": ["hilton"], // known-network ids auto-join may use (decision 0029, sorted)
  "where": {"country": "PT", "at": 1763700000.0},  // public IP's country + when (decision 0030)
  "where_off": false,      // the admin turned the country lookup off
  "tv_out_off": false,     // the admin switched TV Board on the HDMI port off (decision 0031)
  "tv_quiet": {"on": false, "from": "23:00", "to": "07:00"},  // quiet hours, box's time zone (decision 0036)
  "tv_app": {"id": "quiz", "since": 1763700000.0, "by": {"name": "Ana", "avatar": "🦊"}},  // app on the TV (0036)
  "vpn_signin_off": false, // the admin turned the home VPN's sign-in window off (decision 0033)
  "tz": {"zone": "Asia/Tokyo", "at": 1763700000.0}  // last time zone the phones agreed on (decision 0031)
}
```

- `remember(radio, ssid, encryption, key, macaddr)` moves/inserts the network at index 0 and saves.
- `forget(ssid)` returns whether anything was removed.
- `known_on()` returns the set of ticked known-network ids.
- `public()` is the list for the browser: `ssid, encryption, has_key, macaddr, last_used`.
  **It never includes keys.**
- `add_usage(name, rx, tx)` marks the store dirty. `save_soon(every=300)` writes at most every 5 min
  to spare the flash. Shutdown calls `save_soon(every=0)`.

## Authentication

- Sessions are an in-memory dict `token → expiry` (`_sessions`, `main.py:698`). A token is
  `secrets.token_urlsafe(32)` and lasts 12 h.
- `POST /api/admin/login {password}`: 503 if `ADMIN_PASSWORD` is unset. It compares with
  `hmac.compare_digest` inside `_login_lock`, so only one check runs at a time, and a wrong
  password sleeps 1.5 s while holding the lock. Guessing can't be parallelised that way. Expired
  sessions are pruned. The response sets cookie `am_admin` with `HttpOnly`, `SameSite=Strict`,
  `Max-Age=43200`, `Path=/`. A wrong password gives 401 "Wrong password.".
- `require_admin(request)` (`main.py:724`) is a dependency on every admin route:
  - a missing or expired cookie gives **401** "Please sign in." (and drops the token);
  - a non-GET request without the header `X-AirplaneMode: 1` gives **403** "Missing request header."
    That's the CSRF defence: cross-site form posts can't set custom headers.
- `POST /api/admin/logout` deletes the session and the cookie.
- `GET /api/admin/session` returns `{"ok": true}` for a live session and 401 otherwise. Apps (Drop,
  QuickShot) call it from their backend at `http://admin:8000`, forwarding the browser's
  `am_admin` cookie, to know whether the user is the admin (decision 0013).

## Endpoints

Every handler's `RouterError` (including `UbusError`) becomes `400 {"detail": "<human message>"}`.
Pydantic body errors are 422 (the panel shows "Check the fields and try again.").

### Public

| Method + path | Body / query | Does |
|---|---|---|
| `GET /api/status` | `?refresh=1` bypasses the cache; `?tz=Area/City` is the phone's time zone (`note_tz`) | Internet state for the landing page. See [supervisor.md](supervisor.md#apistatus). Never returns keys or the VPN endpoint. |
| `GET /api/apps` | none | `installed_apps()` minus `hidden_apps`. Reads `APPS_FILE` on every call. A missing file gives `[]`, a bad file logs and gives `[]`. Only dict entries with a string `id` are kept. |
| `GET /api/me` | none | Who's who (decision 0021): `{known, id, name, avatar, on_tv, avatars}`. Sets the `am_who` cookie if missing |
| `PUT /api/me` | `{name, avatar, on_tv?}`, header `X-AirplaneMode: 1` | `check_name` (whitespace folded, 1–20 chars, no control chars), avatar must be in `AVATARS`. `on_tv` omitted = keep (new people: true). 403 without the header, 400 on bad input |
| `GET /api/home` | none | Who's home for TV Board (decision 0027): `{tracking, people: [{name, avatar}]}`, people linked by `mac:` to a device that `Presence` saw here on the last sample, with `on_tv` not false, deduped, sorted by name. `tracking: false` (and no people) until a station sample worked. Never times or MACs |
| `DELETE /api/me` | header `X-AirplaneMode: 1` | Forgets the person and every link to them |
| `GET /api/where` | none | Decision 0030: `{enabled, country, age_s, vpn}` from `store.data["where"]` (country `null` when off or never looked up; `age_s` = seconds since the lookup) and `locator.vpn` (a full-tunnel home VPN was on at the last check). First aid weighs it against the phone's time zone |
| `GET /api/tv-out` | none | Decision 0031, polled by the kiosk's TV player: `{available, connected, outputs, enabled, board, kiosk, page, tz, show, app, apps, quiet}`. `available` = sysfs has an HDMI connector; `connected`/`outputs` = which say `connected`; `enabled` = not `tv_out_off`; `board` = TV Board installed and not hidden; `kiosk` = `profile_on("hdmi")`; `page` = `/tv/screen?addr=<box_address()>` (`LAN_IP`, plus `:HTTP_PORT` unless 80); `tz` = `box_tz()`; `show` = connected and enabled and board. Decision 0036: `app` = `tv_app_now()`: `null` or `{id, name, page (+ ?addr=), by: {name, avatar} \| null, since}` (dropped from the store after `TV_APP_MAX` = 4 h or once the app is hidden/gone); `apps` = `tv_apps()`: `[{id, name, page}]`, installed, not hidden, with a `"tv"` field matching `TV_PAGE_RE`, no `..`, `path` like `/<id>/`; `quiet` = `{on, from, to, now}` (`QUIET_DEFAULT` merged with `tv_quiet`; `now` = `quiet_now()`: `[from, to)` in `box_tz()`, over midnight works, a bad zone falls back to UTC) |
| `PUT /api/tv-out/app` | `{app: "<id>" \| null}`, header `X-AirplaneMode: 1` | Decision 0036, anyone on the hotspot (`_require_header`, 403 without). `null` drops `tv_app` (back to TV Board). Otherwise 404 if not in `tv_apps()`, 409 unless `show` and `kiosk`; stores `{id, since, by}` (`by` from who's who, `null` for an unnamed person). Returns what `GET /api/tv-out` would. No router change, no lock |

### Who's who (`main.py`, section after the app menu)

- `store.data["people"] = {pid: {name, avatar, updated}}` (max 300, oldest `updated` dropped)
  and `store.data["who_links"] = {"mac:<mac>" | "tok:<am_who cookie>": pid}`, in `networks.json`.
- `_who(request, response)`: the caller's keys are the MAC whose DHCP lease holds
  `client_ip(request)` (`mac_for`, leases cached 10 s, a miss refreshes after 3 s; a
  `RouterError` means "no MAC") plus the `am_who` cookie (`HttpOnly`, `SameSite=Lax`, 1 year).
  The first key linked to a live person wins, and the other keys are linked to them too, so a
  second browser or a new random MAC picks up the same person.
- Apps get `id = HMAC(who_secret, pid)[:16]`, never MACs. `who_secret` is made once per box.
- `GET /api/admin/devices` adds `person: {name, avatar} | null` per device (`person_for_mac`).
- No router changes, so no `router_lock`.

### Admin: app menu

| Method + path | Body | Does |
|---|---|---|
| `GET /api/admin/apps` | none | `{"apps": [{...entry, "enabled": bool}]}` |
| `PUT /api/admin/apps/{app_id}` | `{enabled: bool}` | 404 if the id isn't in `apps.json`. Adds/removes the id in `store.data["hidden_apps"]` and saves. No router involvement, no lock. |
| `PUT /api/admin/where` | `{enabled: bool}` | Decision 0030: sets `where_off = not enabled`; off also drops `store.data["where"]`. Resets `locator.next_at` (on = look at the next tick), saves, returns what `GET /api/where` would |
| `PUT /api/admin/tv-out` | `{enabled?: bool, quiet?: {on, from, to}}` | Decision 0031: `enabled` sets `tv_out_off = not enabled`. Decision 0036: `quiet` (pydantic `Quiet`, `from` aliased to `start`) needs both times to match `HHMM_RE` (`HH:MM`, 400 "Times are HH:MM, like 23:00." otherwise), saved as `tv_quiet`. Either field may be left out. Saves, returns what `GET /api/tv-out` would |

### Admin: Wi-Fi

| Method + path | Body | Validation | Router calls (under `router_lock`) | Side effects |
|---|---|---|---|---|
| `GET /api/admin/wifi` | none | none | `overview()`, `upstream_status()`, `ethernet_status()`, `portal_mode()` | Returns `{radios, hotspots (with keys), upstream (no key), upstream_status, ethernet, saved: store.public(), autojoin: {enabled, paused, joining, last}, offline_popup, backend, default_ssid, known: [{...entry, autojoin}]}` |
| `POST /api/admin/scan` | `{radio}` | none (the backend checks the radio) | `scan(radio)` (no lock) | `{"networks": [{ssid, bssid, channel, signal, security, known?}]}`, deduplicated by SSID. Known-list matches get `known: {id, name, kind, note, open}` (`open` = the scan says `security == "none"`); known open ones first, then strongest first. `security: null` means enterprise (unsupported) |
| `PUT /api/admin/known/{kid}` | `{autojoin}` | 404 if the id isn't in `KNOWN` | none | Adds/removes the id in `store.data["known_autojoin"]` (sorted) and saves (decision 0029) |
| `POST /api/admin/upstream` | `{radio, ssid, encryption, key?, macaddr?}` | `check_ssid`, `check_key(.., UPSTREAM_SECURITY)`, `check_mac` **before** touching anything | `join(...)` | `store.remember(...)`, `paused=False`, save. Sets `supervisor.joining=ssid`, `grace_until=now+JOIN_GRACE`, clears that SSID's fail count, busts the status cache |
| `DELETE /api/admin/upstream` | none | none | `leave()` (sets the STA `disabled=1`) | `paused=True` (or auto-join would reconnect at once), clears `joining`/grace, busts the cache |
| `POST /api/admin/autojoin` | `{enabled}` | none | none | `paused = not enabled`, save, bust |
| `DELETE /api/admin/networks/{ssid:path}` | none | none | none | `store.forget`. 404 if unknown. `:path` because SSIDs may contain `/` (the client URL-encodes) |
| `POST /api/admin/hotspots` | `{radio, ssid, encryption, key?}` | in the backend: `check_ssid`, `check_key(.., HOTSPOT_SECURITY)`, the radio exists | `add_hotspot(...)` | Returns `{"id": "<uci section name>"}` |
| `PUT /api/admin/hotspots/{hid}` | `{ssid, encryption, key?, disabled=false}` | in the backend, plus the lockout guard if `disabled` | `save_hotspot(...)` | none |
| `DELETE /api/admin/hotspots/{hid}` | none | the lockout guard | `delete_hotspot(hid)` | none |

`UPSTREAM_SECURITY = none, psk, psk2, psk-mixed, sae, sae-mixed`.
`HOTSPOT_SECURITY = sae-mixed, psk2, sae, none`.

### Admin: devices, data use, VPN

| Method + path | Body | Does |
|---|---|---|
| `GET /api/admin/devices` | none | `router.devices()` with `you: true` where the lease IP equals `client_ip(request)` (the last `X-Forwarded-For` entry, else the socket peer), and `person` from who's who; merged with lost & found (`here`, `since`, `last_seen`, plus devices whose lease expired), and `tracking`, `keep_days`. See [vpn-devices-usage.md](vpn-devices-usage.md#lost--found-decision-0025) |
| `DELETE /api/admin/devices/history` | none | Clears lost & found (`seen`) |
| `POST /api/admin/devices/{mac}/pause` | `{paused}` | Under the lock: `set_device_paused(mac, paused)` (`check_mac` in the backend, 400 on multicast or a bad format) |
| `GET /api/admin/usage` | none | `{"current": supervisor.session, "linked": bool, "networks": [{name, rx, tx, first, last}]}`, newest first |
| `DELETE /api/admin/usage` | none | Clears `usage`, zeroes the current session (keeps its name, resets `since`), saves |
| `GET /api/admin/vpn` | none | `vpn_summary()`: `{"configured": false}` or `{configured, enabled, signin, addresses, dns, endpoint, public_key, allowed_ips, full_tunnel, signin_window, up, handshake_age, connected, rx, tx}`. `signin` = a sign-in window is open now; `signin_window` = the admin switch (not `vpn_signin_off`). **Never the private or preshared key.** |
| `PUT /api/admin/vpn` | `{config: str, enabled=true}` | `parse_wg_conf(config)` first (400 with a message), then under the lock `set_vpn(cfg, enabled)`, bust |
| `POST /api/admin/vpn/enabled` | `{enabled}` | Under the lock: `set_vpn_enabled` (also ends an open sign-in window). 400 "No home VPN is set up yet." if none |
| `PUT /api/admin/vpn/signin` | `{enabled: bool}` | Decision 0033: sets `vpn_signin_off = not enabled` and saves. Off also closes an open window (under the lock). Busts the cache, returns `{ok, enabled}` |
| `DELETE /api/admin/vpn` | none | Under the lock: `remove_vpn()` |

### Mock-only (`ROUTER_BACKEND=mock`, `main.py:1391-1437`), no auth

| Method + path | Does |
|---|---|
| `GET /api/mock/portal` | HTML "Harbor Hotel" pretend sign-in page (a checkbox and a Connect button) |
| `POST /api/mock/portal` | `router.clear_portal()` (marks the current SSID signed in), bust, `303 → /?signed-in=1` (the landing page then refreshes the status) |
| `POST /api/mock/world` | `{ethernet?: bool, in_range?: [ssid], away?: [name or mac], country?: "JP", hdmi?: bool}`: simulates travel (`country` = where the pretend public IP is, default `PT`; `hdmi` = a TV on the pretend HDMI port; the mock always has the port, unplugged at start), runs one `supervisor.tick()`, `presence.track()` and `locator.check()` immediately, returns `{ethernet, in_range, away, offline_popup, tick, country, hdmi}` |

In mock mode `probe()` returns `router.internet()` and `login_url="/api/mock/portal"` when captive.

## Status cache

`_status_cache = {"at", "value"}`. `/api/status` recomputes when `refresh`, empty, or older
than 10 s. `_bust()` empties it and is called after joins, leaves, autojoin changes, VPN
changes, mock portal/world changes, and any supervisor tick that took an action.

## Logging

`logging.basicConfig(INFO)`, logger `airplanemode`. The supervisor logs actions
("auto-joining ...", "join of ... didn't come up (n/2)", "supervisor: offline popup on").
Tick exceptions are logged and swallowed (`_supervise_forever`). See them with
`docker compose logs -f admin`.

## Time zone from the phones (decision 0031)

- The landing page sends `Intl.DateTimeFormat().resolvedOptions().timeZone` as `?tz=` with every
  `/api/status` request. `note_tz(client_ip, zone)` ignores anything that doesn't match `TZ_RE`
  (`Area/City` or `Area/Region/City`, ≤ 64 chars: so not `UTC`) and keeps `phone_tz[ip] =
  (zone, time)`, at most 300 IPs (oldest dropped).
- `box_tz()`: the zone with the most phones in the last `TZ_KEEP` (6 h), ties to the most recent;
  with none, the last answer (`store.data["tz"]`), then `BOX_TZ`, then `UTC`. When the answer
  changes, `note_tz` logs it and saves it at once (rare).
- Only the kiosk uses it (via `GET /api/tv-out`'s `tz`; the TV's clock and quiet hours, decision 0036);
  phones' pages use their own zone.
