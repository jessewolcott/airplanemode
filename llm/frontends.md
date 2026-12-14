# Front-ends

Both are single static HTML files with inline CSS and vanilla JS. No build step, no
frameworks, no external assets (offline-first). They share a dark palette (`--bg #0d0f12`,
accent `#f2b34b`) and an `esc()` HTML-escaping helper used for every interpolated value.

## Landing page: `portal/index.html`

Served by Caddy's fallback `file_server` from `/srv/portal` (bind mount of `portal/`). It's
the page everyone sees, including the offline-popup "sign-in" sheet. Assets: `icon.svg`,
`apple-touch-icon.png`, `apps.json`.

### App menu

`fetch("/api/apps")`. If that fails (admin down), it falls back to the static `/apps.json`, so the menu
still shows everything. Each app renders as a card link to `a.path`, with a monogram icon on
`a.color`, plus name and description. Apps with `uses_llm` get the tag "uses the on-board model".

### Who's who

`loadMe()` fetches `/api/me` once. The header chip (`#who`) shows the avatar and name (only a
👤 until a name is set). The "Who's this?" card (`#hello`, below the sign-in panels) shows
while there's no name, unless *Not now* stored `am-who-skip` in `localStorage`. The dialog
(`#whoDlg`) has the name input, the 24 avatars from the response, the *Show me on the TV's
"who's home"* box (`#whoTv`, checked unless `on_tv === false`; decision 0027), Save
(`PUT /api/me {name, avatar, on_tv}` with `X-AirplaneMode: 1`) and *Forget me on this device*
(`DELETE /api/me`). Errors show the
server's `detail`. If the admin service is down the chip stays hidden.

### Status

`check(refresh)` fetches `/api/status?tz=<the phone's time zone>` (plus `&refresh=1` when refreshing) on load
and every 10 s. The zone (`Intl`) sets TV Board's clock on the HDMI TV (decision 0031).
On load it refreshes when the URL has `?signed-in` (the mock portal redirects to `/?signed-in=1`).

`describe(d)` picks the title and detail, in this order:
1. `internet == online`: "Online" / "Online via Ethernet", adding ", through your home VPN" when
   `vpn.enabled && vpn.connected`.
2. `vpn.signin && internet == captive`: "Sign-in needed", saying the home VPN is paused so you can
   sign in (only web pages get through) and comes back on by itself (decision 0033).
3. `vpn.enabled && via && internet == offline`: "Waiting for the home VPN" (if this Wi-Fi has a
   sign-in page, the box pauses the VPN for it within a minute or so).
4. `captive`: "Sign-in needed".
5. `joining`: "Connecting…" (joining a saved network).
5. `via` but offline: "No internet". Connected to the network, but it isn't reaching the internet.
6. Else: "No internet". Not connected to any network.

The dot's state is `captive` (amber) while joining-and-offline, else `d.internet`.

Panels:
- **"This Wi-Fi needs a sign-in"** (`#signin`), shown when captive. *Open the sign-in page*
  links to `login_url` (new tab). *I've signed in* calls `check(true)`.
- **"Get online"** (`#getonline`), shown when offline with no `via` and not joining. It links to
  `/admin/#internet`. The text varies: saved networks with auto-join on, auto-join paused, or no saved networks.
  It also suggests plugging a cable into WAN.
- Footer: "demo mode (mock router)" when `backend == mock`. Top right: an `admin` link.

## Admin panel: `admin/static/index.html`

Served by FastAPI at `/admin/` (`StaticFiles(html=True)`). It has a login card and the panel
(`#panel`, hidden until `GET /api/admin/wifi` succeeds).

### Plumbing

- `api(method, url, body)` sends JSON with header **`X-AirplaneMode: 1`** (required for
  non-GET by `require_admin`). A 401 (except on login) → `showLogin()`. An error shows
  `detail` if it's a string, else "Check the fields and try again." (422s).
- `busy(btn, fn)` disables the button during a call. `msg(el, text, ok)` shows status.
- `[data-show]` buttons toggle password visibility.
- Start-up: `load().catch(showLogin)`. `load()` = `GET /api/admin/wifi`, then fill the radio selects,
  render hotspots, prefill the join form from the current upstream, `refreshNet()`, `loadExtras()`,
  `loadApps()`.
- `setInterval(loadExtras, 15000)` while the panel is visible (VPN, devices, usage).

### Sections (top to bottom)

1. **Internet source** (`#internet`, the target of the landing page's link)
   - Status line from `/api/status?refresh=1` plus `state.upstream_status` / `state.ethernet`:
     online through X / needs a sign-in / auto-connecting / connected but no internet / trying /
     not connected. Shows the IP, and the Ethernet plugged/unplugged note.
   - Captive row with an *Open the sign-in page* link.
   - Radio select + **Scan** → `POST /api/admin/scan` → a table with signal bars (≥-55 gives 4 bars,
     -65 gives 3, -75 gives 2, else 1), security label, channel. Clicking a row fills the join form. An
     enterprise network (`security: null`) shows an "802.1X isn't supported" message.
   - Join form: SSID, security select (open/WPA2/WPA2-3/WPA3/WPA-WPA2/WPA), password (hidden
     for open), *Advanced: MAC clone* field. **Connect** → `POST /api/admin/upstream`, then a
     re-poll after 8 s. **Disconnect** → `DELETE /api/admin/upstream`.
   - Scan rows of known-list networks (decision 0029) show `knownLine()`: the label, "sign-in page
     expected" or "has a password, so it isn't the public network", the note; open ones get a
     **Join** button → `joinNet({ssid, encryption: "none"})`, the same `POST /api/admin/upstream`
     the form's Connect uses. On phones (≤480 px) the channel moves under the signal.
   - Saved networks list with *forget* (`DELETE /api/admin/networks/<urlencoded ssid>`). The auto-join
     line shows: off (AUTOJOIN=0) / **paused** with a *Resume* button
     (`POST /api/admin/autojoin {enabled:true}`) / the normal explanation.
   - *Known public networks* (`<details id="knownWrap">`, `renderKnown()`): the evil-twin warning
     with a link to the home VPN, then entries grouped by kind (`KINDS`), each with an auto-join
     checkbox → `PUT /api/admin/known/<id> {autojoin}` (reverts on error). The summary counts
     how many are ticked.
2. **Home VPN** (`#vpn`): the status dot/text from `GET /api/admin/vpn` (off / connected with
   handshake age and ↓↑ bytes / unknown state because luci-proto-wireguard is missing / on but not
   connected, with the sign-in hint / paused for a sign-in page, from `signin`). The on-but-not-connected
   hint says the box pauses the VPN for a sign-in page when `signin_window && full_tunnel`, else to turn
   it off, sign in, and turn it back on. Shows a note when it isn't a full tunnel. Toggle → `POST /api/admin/vpn/enabled` (reverts on
   error). *Pause it for hotel sign-in pages* (`#vpnSignin`, shown only for a full tunnel, checked from
   `signin_window`) → `PUT /api/admin/vpn/signin {enabled}` (reverts on error; decision 0033). *Remove* → `DELETE`. A setup `<details>` with a textarea + file input → `PUT /api/admin/vpn
   {config, enabled:true}`. The private key is never shown again.
3. **Devices** (`#devices`): `GET /api/admin/devices`. Tags *this device* and *paused*; "here
   since" for devices on the hotspot. A pause/resume button → `POST /api/admin/devices/<mac>/pause`
   (also on devices that left). Pausing your own device asks for confirmation. **Lost & found**
   (`#lostList`, decision 0025): devices with `here === false`, "last seen 14:32 (2 h ago)" via
   `when()`/`since()` (`since()` reuses the VPN card's `ago()`). *Clear history* (asks first) →
   `DELETE /api/admin/devices/history`.
4. **Data use** (`#usage`): the current session (since time, total, ↓/↑) and a per-network list.
   *Reset counters* → `DELETE /api/admin/usage`.
5. **Your hotspots**: one form per hotspot (SSID, security from `HOTSPOT_SEC`, plus the current value
   if it's non-standard, password prefilled since the admin API returns hotspot keys, an *On* checkbox).
   Small *default name* (only when `state.default_ssid` is set and differs) and *new password*
   (`newPassword()`: 12 chars, no look-alikes, `xxxx-xxxx-xxxx`, like router-setup.sh) buttons
   only fill the form (decision 0028). Save → `PUT /api/admin/hotspots/<id>`. Remove → `DELETE`. *Add a hotspot* → `POST`.
6. **Apps on the menu**: `GET /api/admin/apps`. A checkbox per app → `PUT /api/admin/apps/<id>`
   (reverts on error). Hidden apps are greyed out. Below the list, *Guess the country from the
   internet connection* (`#whereOn`, decision 0030): `loadWhere()` (called from `loadApps()`) reads
   `GET /api/where` and prefixes the note with "Last answer: Portugal, 7 s ago" (name from
   `Intl.DisplayNames`, age from `since()`); the box → `PUT /api/admin/where {enabled}`.
7. **TV on the HDMI port** (`#tvOut`, decision 0031): hidden unless `GET /api/tv-out` says
   `available` (the box has an HDMI connector). `loadTv()` (called from `loadApps()`) writes the state:
   kiosk not installed (no `hdmi` profile) / TV Board off on the menu / showing / switched off / no TV.
   The checkbox → `PUT /api/admin/tv-out {enabled}` (reverts on error).
   Decision 0036: `loadTv()` also reads the TV player's `GET /api/tv/state?since=0` (ignored when
   there's no kiosk). *Now on the TV* (`#tvNowRow`/`#tvNow`): quiet hours with a dark screen, else
   the film, photos or app on it with who sent it; *Back to TV Board* (`#tvBoard`, only while an app
   is on) → `PUT /api/tv-out/app {app: null}`. *Quiet hours* (`#tvQuiet` + `#tvFrom`/`#tvTo` time
   inputs, row hidden while off; `#tvZone` shows `tz`): any change → `saveQuiet()` → `PUT
   /api/admin/tv-out {quiet: {on, from, to}}` (empty times fall back to 23:00 / 07:00); the inputs
   aren't overwritten while focused. `#tvCec`: whether the TV's own remote (HDMI-CEC) works, from
   the state's `cec`.
   *Jellyfin on the TV* (`#jfWrap`, decision 0032): `loadJellyfin()` (from `loadTv()`) reads
   `GET /api/tv/jellyfin` (the kiosk's TV player); hidden when that fails (no kiosk). Server, user,
   password, highest bitrate → `PUT /api/tv/jellyfin` (the password field is cleared after);
   *Sign out* → `DELETE`. The state line says whether it's connected, and the last error.

## Screenshots

`docs/screenshots/` (`landing-online.png`, `landing-signin.png`, `admin-vpn-devices.png`,
`guide-ask.png`, `drop.png`, `gatechange-table.png`, `couch-chat.png`) were taken from the dev
stack with the mock router (last retaken 2026-12-06, with the apps' own shots). Retake them from
the dev stack when the UI changes; the homepage (`../airplanemode-site/assets/`) has copies of
the landing and guide shots. Tips:
- Drop's items expire after 7 days, so seed fresh demo media first (ffmpeg `lavfi` test sources
  such as `mandelbrot` or `smptebars`, uploaded as the admin into folders like *Coastal Life* /
  *Season 1* with `Show.S01E01.Title.mp4` names). Cinema's resume positions are localStorage
  `cinema.p.<id>` = `{t, d, at}`.
- Every browser on the dev stack is the same device to who's who (same address). To seat a second
  person in a room, call the app's container directly with `X-Forwarded-For` set to a mock lease
  (`192.168.2.140` is Kim's iPhone).
- The admin's VPN card shows *connected* only while the mock is online (sign in at
  `POST /api/mock/portal` first); `DELETE /api/admin/usage` resets data use.
