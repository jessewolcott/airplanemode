# Home VPN, connected devices, data use, app switches

Decisions 0010 (VPN, devices, data use), 0013 (app switches, admin session for apps) and 0033
(sign-in window, router helper).

## Home VPN (WireGuard)

### Input: paste a standard `.conf`

The user pastes (or loads from a file) a wg-quick style config. `admin/vpn.py`
`parse_wg_conf(text)` validates it **before** anything touches the router
(`PUT /api/admin/vpn`, `main.py:1256-1262`):

- It must be a string ≤ 8000 chars. Comments (`#...`) are stripped. Every non-empty line is a
  `[Section]` header or `Key = value` inside a section, else "Line N ... isn't 'Key = value'".
  Keys are case-insensitive. Repeated `Address`, `DNS` or `AllowedIPs` lines are concatenated.
- Exactly one `[Interface]` and one `[Peer]`.
- `Address`: comma list, each `ipaddress.ip_interface`, at least one.
- `DNS`: IP entries kept. Non-IP entries (search domains) are silently dropped.
- `MTU`: optional, 1280-1500.
- `AllowedIPs`: default `0.0.0.0/0, ::/0`. Each entry goes through `ip_network(strict=False)`.
- `PersistentKeepalive`: default `25`, digits ≤ 65535.
- `Endpoint`: `host:port` or `[ipv6]:port`. The port is 1-65535. The host is an IP or matches
  `HOST_RE` (a DNS name), so injection like `bad host;rm -rf` is rejected.
- `PrivateKey`, the peer's `PublicKey` and optional `PresharedKey` must base64-decode to 32 bytes.

The result is `{private_key, addresses, dns, mtu, public_key, preshared_key, endpoint_host,
endpoint_port, allowed_ips, keepalive}`. `full_tunnel(allowed_ips)` is true if `0.0.0.0/0`
or `::/0` is present.

### Router layout (`OpenWrtRouter.set_vpn` → the router helper's `vpn_set`)

- `network.amvpn`: `proto wireguard`, `private_key`, `addresses`, `metric 5` (below
  Ethernet 10 and Wi-Fi 20), `disabled`, optional `dns`, `mtu`.
- `network.airplanemode_vpn_peer` (type `wireguard_amvpn`): `public_key`, `endpoint_host`,
  `endpoint_port`, `allowed_ips`, `route_allowed_ips 1`, `persistent_keepalive`, optional
  `preshared_key`. OpenWrt's handler adds a host route for the endpoint via the existing uplink,
  so tunnel packets don't loop.
- `firewall.airplanemode_vpn`: zone `vpn`, network `amvpn`, input/forward REJECT, output
  ACCEPT, `masq 1`, `mtu_fix 1`. `firewall.airplanemode_vpn_fwd`: forwarding lan → vpn.
- Pause rules are re-synced so paused devices are also blocked toward `vpn`.

The admin login can't write `network`/`firewall`, so all of this is done by the router helper
(see [router-control.md](router-control.md#the-router-helper-routerrpcd-airplanemodesh)).
`set_vpn_enabled` toggles `amvpn.disabled` (and ends a sign-in window). `remove_vpn` deletes
all four sections, the sign-in rules and the `_vpn` pause rules.

The private key lives only in the router's uci config. No API response contains it or the PSK
(`vpn_config()` leaves them out; tests assert this).

### Status

`vpn_summary()` (`main.py:610`) combines `vpn_config()` with `vpn_status()` (only when enabled):
- `handshake_age` = now - the latest handshake.
- `connected` = `None` if the status is unknown (`luci.wireguard` unavailable, i.e.
  luci-proto-wireguard not installed). Otherwise true when the handshake is younger than `VPN_FRESH` = 180 s.
- `signin_window` = not `store.data["vpn_signin_off"]` (the admin switch). `signin` (from
  `vpn_config()`) = a window is open right now; `enabled` stays true meanwhile.
- `/api/status` exposes only `{configured, enabled, connected, signin}`. `/api/admin/vpn` exposes the rest.

### Sign-in window (decision 0033)

A full tunnel can't come up behind a hotel sign-in page: the page needs the hotel's network,
the tunnel needs the page done. `SigninWindow` (`main.py:469-559`, instance `signin`) pauses
it. `signin.check(linked, uplink)` runs after every supervisor tick, under `router_lock`
(the supervisor's `last` now carries `uplink`: `"ethernet"` or the SSID).

- Only with a VPN that's on and a full tunnel (`full_tunnel(allowed_ips)`); a split tunnel is
  never touched. Not when the admin turned it off (`vpn_signin_off`), with no link, or while
  that uplink is in its quiet time.
- "Stuck" = `probe()` says `captive`, or it isn't `online` and `vpn_status()` shows no
  handshake within `VPN_FRESH` (180 s). Unknown tunnel state (`up: None`) never counts.
- After `SIGNIN_AFTER` (`SIGNIN_AFTER_TICKS`, default 2) stuck ticks: `router.set_signin(True)`.
  The helper disables `amvpn`, marks it `airplanemode_signin '1'` and adds
  `airplanemode_signin_web` (TCP 80/443 lan → wan) and `airplanemode_signin_block` (everything
  else refused), behind any pause rules. The mark lives on the router, so a restart of the
  admin service picks the window up again.
- While open, each tick probes. It closes (`set_signin(False)`, the tunnel comes back) when:
  the probe gets through; the uplink goes away; `SIGNIN_MAX` (900 s) passes; or
  `SIGNIN_GIVE_UP` (120 s) passes without a sign-in page ever seen. Closing without having seen
  a page (or after the 15 minutes) keeps that uplink quiet for `SIGNIN_QUIET` (600 s).
- `GET /api/status` closes it at once when its own probe says `online` (`signin.online_now()`
  in a background task), so the gap without the tunnel stays short.
- The admin's own switches end it too: `POST /api/admin/vpn/enabled` (helper `vpn_enabled`
  clears the mark), and `PUT /api/admin/vpn/signin {enabled: false}` (saves `vpn_signin_off`,
  closes an open window). The switch is on by default.
- While open, web traffic from the hotspot goes out around the VPN, unencrypted, and DNS comes
  from the hotel (`amvpn`'s `dns` goes down with it).
- Mock: `set_signin` flips `vpn["signin"]`; `internet()` then shows the hotel's page again.
  `test_signin_window` covers opening, closing on sign-in, the give-up + quiet time, the
  15-minute limit, losing the uplink, the admin switch, and VPNs that are off or split.
- *Untested on hardware:* whether the tunnel really comes back after the window, how long
  netifd takes, and how real hotel pages behave in the window.

### Known limits

- **A VPN can't get past a hotel sign-in page by itself.** With a full tunnel, everything goes into
  the tunnel, which can't come up before sign-in. The landing page says "Waiting for the home VPN"
  until the sign-in window opens (above), then "Sign-in needed". With the window switched off,
  or with a split tunnel, the admin panel says to turn the VPN off, sign in, turn it on.
- While on but not connected, nothing reaches the internet. Nothing leaks either, and that's intended.
- *Untested on hardware:* a real tunnel and handshake reporting, DNS behaviour (dnsmasq may still
  ask the hotel's resolver), whether Docker's own traffic goes through the tunnel.
- `router-setup.sh` installs `wireguard-tools` + `luci-proto-wireguard` (opkg or apk) while online.

## Connected devices and pause

- The list comes from `luci-rpc getDHCPLeases {family: 4}` (needs LuCI). Paused MACs without a
  lease are still listed (`ip: null`). `GET /api/admin/devices` adds `you` by matching the
  client IP from `X-Forwarded-For`.
- Pause = firewall rule(s) `airplanemode_block_<mac>` (dest `wan`) and
  `airplanemode_block_<mac>_vpn` (dest `vpn`, only if the VPN zone exists): `src lan`,
  `src_mac`, `proto all`, `target REJECT`. Only *forwarding* is blocked, not input, so a
  paused device still reaches the box's apps and admin panel.
- Kicking devices off Wi-Fi (hostapd) and per-device data use were rejected (decision 0010).
- The admin panel asks for confirmation before you pause your own device.
- *Untested on hardware:* real leases and real pause behaviour (including with the VPN on).

## Lost & found (decision 0025)

- `router.stations()`: `iwinfo devices` → `iwinfo info` per device, keeping mode `Master`/`ap`
  (never the upstream STA) → `iwinfo assoclist` → `[{mac, signal}]`. Raises `RouterError` when
  there are AP interfaces but none answered (e.g. the old ACL without `assoclist`), so a failure
  never reads as "everyone left". Mock: `devices_list` minus `router.away` (set by
  `POST /api/mock/world {"away": [name or MAC]}`).
- `Presence.track()` (`main.py`) runs after every supervisor tick (outside `router_lock`: reads
  only) and on each mock-world call. Store key `seen`: `{mac: {since, last, here, host}}`. Back
  within `SEEN_REJOIN` (120 s) keeps `since`. Pruned to `SEEN_KEEP_DAYS` (14) and `SEEN_MAX`
  (300) by `last`. Saved via `save_soon()` (≤ every 5 min). On error: `presence.ok = False`,
  history untouched.
- `GET /api/admin/devices` merges leases with `seen` (devices whose lease expired come back with
  `ip: null` and their remembered `host` name) and adds `here` (`null` until a sample worked),
  `since` (only while here) and `last_seen`; order: here (by name), left (latest first), rest.
  Also returns `tracking` and `keep_days`. `DELETE /api/admin/devices/history` clears `seen`.
- Admin only: nothing else exposes it (location data about people).

## Data use

See [supervisor.md](supervisor.md#data-use-counting-count_usage-mainpy243-270) for the counting.
API: `GET /api/admin/usage` returns `{current: session|null, linked, networks: [...]}`.
`DELETE /api/admin/usage` resets. The counters use `network.device status` statistics of the uplink
device, so they cover all devices on the hotspot. Totals are persisted in `networks.json` → `usage`.

## App switches and the admin session for apps

- `portal/apps.json` is bind-mounted read-only at `/config/apps.json`. The admin service reads
  it on every request (no cache), but the bind mount is a single file, so **restart admin after
  editing apps.json** (the compose comment says so).
- The admin hides ids in `store.data["hidden_apps"]` via `PUT /api/admin/apps/{id}`.
- `GET /api/apps` (public) = the installed apps minus the hidden ones. Used by the landing page menu and by
  Drop's "Play in ..." (the `opens` field). A hidden app keeps running and its URL still works.
  Stopping it would need Docker access, which the admin service deliberately lacks.
- `GET /api/admin/session`: apps learn whether the current user is the admin by forwarding the
  browser's `am_admin` cookie to `http://admin:8000/api/admin/session` (200 or 401). Drop
  caches the answer for 30 s. Uses: Drop's admin-only "downloads off", QuickShot deleting any
  comment. Apps must forward **only** that cookie, after checking its format (app contract).
