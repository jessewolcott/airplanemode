# Tests and CI

## 1. Admin API tests with the mock router: `admin/tests/test_admin.py`

Run: `.venv\Scripts\python admin\tests\test_admin.py` (Windows; the venv is from the VS Code task
"Setup: create .venv") or `python admin/tests/test_admin.py`. CI runs it on Python 3.12.
Locally it runs on Python 3.10.

How it works:
- Sets env **before importing `main`**: `ROUTER_BACKEND=mock`, `ADMIN_PASSWORD=test-pass`,
  `SUPERVISE_INTERVAL=0` (no background task), `DATA_DIR=<tempdir>`, `JOIN_GRACE=45`,
  `PORTAL_AFTER_TICKS=2`.
- Uses FastAPI's `TestClient(main.app)` (needs httpx, which is in requirements). The header dict `H =
  {"X-AirplaneMode": "1"}`.
- No pytest: `__main__` runs every `test_*` function **in definition order** and prints `ok`.
  The tests share one client (cookie session) and module state, so the order matters
  (`test_auth` logs in, `test_logout` comes last). `reset_world()` resets the mock router, the store
  and the supervisor between supervisor tests.
- `tick(now)` = `asyncio.run(main.supervisor.tick(now))` with a fake monotonic clock.

What each test covers:

| Test | Checks |
|---|---|
| `test_validation` | SSID/key/MAC validators, `scan_security` mapping |
| `test_auth` | 401 before login, wrong password, login, 403 without the header |
| `test_captive_flow` | offline → join the hotel → captive + login_url → mock portal POST 303 → online. Wrong key → offline. MAC clone stored. Upstream key never returned. Disconnect → offline |
| `test_hotspots` | Bad key 400, save, disable, lockout guard (400 "lock") on disable/delete, add a new one, then delete allowed. `/api/status` never contains "key" |
| `test_guard_ignores_hotspots_on_radios_that_are_off` | A hotspot on a disabled radio doesn't count for the guard |
| `test_manual_join_is_remembered` | Connect saves the network (`has_key`, no key exposed). An invalid key isn't saved. Written to `networks.json` |
| `test_autojoin_strongest_then_falls_back` | Nothing in range → popup after 2 ticks. The strongest saved network is tried, waits during grace, retried once, skipped after 2 fails, next one joins. Popup off on link. Unsaved networks are never joined |
| `test_known_networks` | Decision 0029: the list (unique ids, valid kinds), `known_for` matching, scan labels with known open networks first, a known name with a password isn't open; auto-join idles until an entry is ticked, uses it only while open and only with no saved network in range; 404 for an unknown id |
| `test_ethernet_wins` | Ethernet → online via ethernet. No Wi-Fi hunting or popup with a cable. Unplugging → auto-join |
| `test_disconnect_pauses_autojoin` | Disconnect pauses. Resume via `/api/admin/autojoin` |
| `test_forget` | Forget, 404 on a repeat, no auto-join afterwards. An SSID with `/` (URL-encoded) |
| `test_router_changes_are_serialized` | The supervisor tick waits for an admin change holding `router_lock` |
| `test_offline_popup_waits_during_join` | No popup inside grace periods. Popup only after both join attempts fail |
| `test_wireguard_config_parsing` | Parser happy path (IPv6 endpoint, DNS search domain dropped). 7 bad configs rejected |
| `test_vpn_api` | VPN CRUD. Keys never returned. `/api/status` vpn fields (incl. `signin`). VPN on behind a portal → offline. VPN off → captive. Enabling a missing VPN gives 400 |
| `test_signin_window` | Decision 0033 (fake clock via `signin_check(now)`): one stuck tick isn't enough, the second opens the window (`/api/status`: captive, `vpn.signin`, `enabled` still true); signing in closes it at once from `/api/status`'s probe; no sign-in page → closes and that network stays quiet for `SIGNIN_QUIET`; closes after `SIGNIN_MAX` and when the uplink goes; the admin switch (`PUT /api/admin/vpn/signin`) closes it and keeps it shut; a VPN that's off or a split tunnel is never touched |
| `test_devices_pause` | `you` from X-Forwarded-For, pause/resume, multicast MAC gives 400 |
| `test_lost_and_found` | `here` null before a sample; all here with `since`; one leaves → listed last with `last_seen`; a 1-minute blip keeps `since`, an 11-minute gap starts a new visit; expired lease still named from `host`; pruned after `SEEN_KEEP_DAYS`; refused station list keeps history and shows `here: null`; mock world `away` by name; clear history |
| `test_whos_home` | Decision 0027: `tracking: false` before a sample; named people whose phone is here, sorted; opting out (`on_tv: false`) sticks across renames; a phone leaving drops off |
| `test_whos_who` | Decision 0021: a cookie per browser, 403 without the header, bad names/avatars 400, a second browser on the same phone found by MAC, a new random MAC still known by cookie, another device is someone else, delete |
| `test_data_use` | Baseline then deltas, Ethernet becomes current, counter reset handling, reset endpoint |
| `test_apps_on_the_menu` | `/api/apps` filtering, 403 without the header, 404 for an unknown id, admin list, session endpoint with and without the cookie, a missing apps file gives `[]` |
| `test_model_apps_only_with_the_model` | Decision 0017: without `llm` in `COMPOSE_PROFILES` the model apps drop out of `/api/apps` and the admin list, and switching one gives 404 |
| `test_where` | Decision 0030: `parse_trace`, no lookup offline, every 30 min while online, at once when the uplink returns, skipped under a full-tunnel VPN, the answer kept offline, the admin switch (off forgets it) |
| `test_tv_out` | Decision 0031: no connectors → not available; DP connectors don't count; a connected HDMI-A shows TV Board; hiding TV Board or the admin switch turns `show` off; `page` carries `?addr=`; the mock's `HDMI-A-1` |
| `test_tv_apps_and_quiet_hours` | Decision 0036: `apps` lists only apps with a valid `tv` (not `../admin/`, not a URL); `PUT /api/tv-out/app` needs the header (403), 404 for an app without a TV page or unknown, stores `by` from who's who, `null` goes back; hiding the app or `TV_APP_MAX` drops it; 409 with TV Board switched off; quiet hours: bad `HH:MM` → 400, `quiet_now` over midnight, edges (`from` in, `to` out), in Asia/Tokyo (skipped without tzdata), daytime range, off |
| `test_time_zone_from_the_phones` | Decision 0031: bad zones ignored (incl. `UTC`), majority wins over the latest, a phone changing its zone, three-part zones, old votes expire and the last answer stays, `/api/status?tz=` reaches `/api/tv-out`'s `tz` |
| `test_panel_script_names_are_unique` | No top-level name declared twice in the admin panel's script (that's a SyntaxError that kills the whole panel) |
| `test_logout` | Logout → 401 |

## 2. Live test against real OpenWrt: `admin/tests/test_openwrt_live.py`

Drives `OpenWrtRouter` against the **real** ubus/rpcd/uhttpd of `openwrt/rootfs:x86-64-24.10.4`
in Docker. It isn't in CI. It's run manually (recipe in `docs/testing.md`):

```sh
docker run -d --name owrt-test --network airplanemode openwrt/rootfs:x86-64-24.10.4 /sbin/init
docker exec owrt-test sh -c 'printf "testpw\ntestpw\n" | passwd root'
# write a fake /etc/config/wireless: radio0 (2g) + radio1 (5g), default_radio0/1 APs
docker compose build admin
docker run --rm --network airplanemode -v "$PWD/admin:/app:ro" \
  -e ROUTER_URL=http://owrt-test/ubus -e ROUTER_PASSWORD=testpw \
  airplanemode-admin:local python tests/test_openwrt_live.py
```

The `airplanemode` network exists when the stack (dev or prod) is up. Use a throwaway
container, never a real router.

Since decision 0033 `network`/`firewall` changes go through the router helper even as root, so
the root run first installs `router/rpcd-airplanemode.sh` (with `@LAN_IP@`/`@HTTP_PORT@` filled
in) as `/usr/libexec/rpcd/airplanemode` and restarts rpcd (recipe in `docs/testing.md`).

The restricted-login variant uses a **fresh** container. It copies `scripts/router-setup.sh`,
the ACL, the helper and `hardware/nanopi-r6s.env` (as `.env`) into `/opt/airplanemode`, runs the
script (`SKIP_WIREGUARD=1`), reads `ROUTER_PASSWORD` from that `.env`, and runs the test with
`ROUTER_USER=airplanemode`.

Checks, in order: overview. Bad password → RouterError. Join an open network (STA + wwan
metric 20 + wan zone). Re-join with key + MAC, then without the MAC (option removed, zone not
duplicated). `upstream_status` returns in < 8 s (it doesn't hang). Leave. Save/add/disable/delete
hotspots + the lockout guard. Changes visible from a fresh session (committed). Scan fails cleanly
without radios. Ethernet status doesn't hang. Popup on (DNS + DNAT, idempotent) and off (other DNS entries kept).
Devices + pause rule. Counters don't hang. VPN set (interface/peer/zone/forwarding, `_vpn` pause rule,
keys hidden), PSK removed on re-save, disable, status. Sign-in window: a VPN that's off is never
paused; opening is idempotent; `amvpn` disabled + `airplanemode_signin`, the web/block rules
(TCP 80 443 ACCEPT, all REJECT to wan); a device paused meanwhile gets its rule *before* the
sign-in rules; closing restores the tunnel and drops the rules; `set_vpn_enabled(False)` ends a
window too. The helper refuses bad MACs (incl. `; reboot`), keys, addresses and hosts, and a
refused call changes nothing. Unpause removes both rules. Remove the VPN
(the `_vpn` rule removed, the wan rule kept). With a non-root user, **15 denied calls**:
`file exec`, `file read /etc/shadow`, `uci get system`, `uci get rpcd`, `uci set dropbear`,
`uci set system`, `system board`, `rc init`, `luci-rpc getBoardJSON`,
`luci.wireguard generateKeyPair`, `network.device set_state`, and direct `uci set`/`add` on
`firewall` and `uci set`/`delete` on `network`.

Last recorded run: 2026-12-13 (restricted login, decision 0033), all pass. `fw4 print` plus
`nft -c` accepted the ruleset with the VPN zone, a pause rule, the popup and an open window. In an unprivileged container **netifd hangs**, so live
link state, `network reload` and Wi-Fi reloads can't be verified there. That's an environment
limit, not a bug. To check generated firewall rulesets: `fw4 print`, then `nft -c -f` in a container
with `--cap-add NET_ADMIN`.

## 3. CI: `.github/workflows/check.yml` (runs on every push and PR)

| Job | Steps |
|---|---|
| `admin` | checkout@v7, setup-python@v7 (3.12), `pip install -r admin/requirements.txt`, `python admin/tests/test_admin.py` |
| `kiosk` | `shellcheck kiosk/*.sh scripts/update.sh`; `python kiosk/tests/test_tvplayer.py` (fake mpv, fake Jellyfin; see [tv-player.md](tv-player.md)); `docker build kiosk` (amd64; arm64 was checked once under emulation) |
| `compose` (matrix: `nanopi-r6s`, `glinet`) | `cp hardware/<hw>.env .env`. `docker compose config --quiet` + `--services`. **Caddyfile validate** with `caddy:2.8-alpine` for the profile's `LAN_IP` *and* `127.0.0.1`. **Every portal app has a route**: for each `path` in `apps.json`, it greps `handle_path /<name>/\*` in the Caddyfile and `^  <name>:` in compose.yaml. **Pinned images have arm64**: `docker compose --profile llm config --images`, skipping `*:local`, then `docker manifest inspect` must mention `"arm64"` |

CI doesn't check: `hardware/*.env` memory lines for new apps, the live OpenWrt test, the
front-ends (they were checked by hand in a browser on the dev stack, e.g. with Playwright).

## 4. Local equivalents

- VS Code tasks (`.vscode/tasks.json`): set up the venv, dev stack up/down/restart proxy/admin logs,
  run the tests, check compose + Caddyfile for both profiles and three LAN IPs.
- `docker compose --env-file hardware/nanopi-r6s.env config --quiet` (and glinet).

## 5. Manual dev flow (mock)

http://localhost:8080 → admin (`dev`) → Scan → `Harbor_Hotel_Guest` → Connect → the landing page shows
*Sign-in needed* → Open the sign-in page → accept → *Online*. Simulate travel:
```sh
curl -X POST localhost:8080/api/mock/world -H 'Content-Type: application/json' -d '{"in_range": []}'
# {"in_range": ["CoffeeCorner"]}   {"ethernet": true}
```
The mock reconnects to the configured network when it comes back in range, so switching between
saved networks is covered by the tests rather than the UI demo.

### The HDMI kiosk without a TV (decision 0031)

The dev stack doesn't run the kiosk (no `hdmi` profile, no `/dev/dri`). Run it by hand on the
stack's network with cage's headless backend, then save what the TV would show. Name the
container `kiosk`: Caddy sends `/api/tv/*` there (restart `proxy` if it started first).
```sh
docker build -t airplanemode-kiosk:local kiosk
MSYS_NO_PATHCONV=1 docker run -d --name kiosk --network airplanemode --shm-size 256m \
  --tmpfs /tmp --tmpfs /run -v kiosk-test-data:/data -e KIOSK_BACKEND=headless airplanemode-kiosk:local
curl -X POST localhost:8080/api/mock/world -H 'Content-Type: application/json' -d '{"hdmi": true}'
curl 'localhost:8080/api/status?tz=Asia/Tokyo'          # a "phone" reports its zone
MSYS_NO_PATHCONV=1 docker exec kiosk /kiosk/screenshot.sh > tv.png
docker logs kiosk          # kiosk: showing http://proxy/api/tv/screen (time zone Asia/Tokyo)
docker rm -f kiosk
```
`{"hdmi": false}` stops it; a different zone restarts Chromium in it (only while nothing is on
the TV, decision 0036). `MSYS_NO_PATHCONV=1` only
matters in Git Bash on Windows. Restarting `admin` resets the mock HDMI port to unplugged.
To try a new `tvplayer.py` without rebuilding: `docker cp kiosk/tvplayer.py kiosk:/kiosk/` and
`docker exec kiosk pkill -f tvplayer.py` (run.sh starts it again within 5 s). The same for
`kiosk/screen.html` (served fresh on every load; reload by restarting cage, e.g. `{"hdmi": false}`
then `true`).

### Apps, photos and quiet hours on the TV (decision 0036)

What worked in the dev stack:
- `PUT /api/tv-out/app` answers 409 unless admin's `GET /api/tv-out` says `kiosk: true`, which
  needs the `hdmi` profile. Give admin it with a throwaway override file passed as a third `-f`:
  ```yaml
  services:
    admin:
      environment:
        COMPOSE_PROFILES: "llm,hdmi"
  ```
  (`docker compose -f compose.yaml -f compose.dev.yaml -f <that file> up -d admin`). The kiosk
  itself still starts by hand as above.
- Add `-e KIOSK_QUIET_IDLE=10` to the kiosk's `docker run` to see quiet hours darken the screen
  after 10 s instead of 10 min (set quiet hours around the current time in the admin panel).
- Photos need Drop files: upload with the header `X-Drop: 1` (as the admin), then `POST
  /api/tv/photos {items: [{path: "/drop/api/files/<id>"}]}` with `X-AirplaneMode: 1`.
- An app: `PUT /api/tv-out/app {"app": "quiz"}` (header `X-AirplaneMode: 1`); the screenshot shows
  Party Quiz's board in the frame; `{"app": null}` goes back.
- HDMI-CEC can't be tried without a device; `t_cec` covers it with a fake `cec-ctl`.

### Films on the TV and Jellyfin

With the kiosk running as above: upload an MP4 to Drop (as the admin), open it in Cinema at
phone size, *On the TV*, then use the *Now on the TV* bar. Screenshots show mpv over the board.

A real Jellyfin server next to the stack (decision 0032 was tested with 10.10.7):
```sh
docker run -d --name jellyfin --network airplanemode -p 8096:8096 \
  -v jf-media:/media:ro -v jf-config:/config jellyfin/jellyfin:10.10.7
# a test film with two audio tracks + subtitles, made with Jellyfin's own ffmpeg:
#   docker run --rm -v jf-media:/media --entrypoint /usr/lib/jellyfin-ffmpeg/ffmpeg jellyfin/jellyfin:10.10.7 ...
# setup wizard over HTTP: POST /Startup/Configuration, GET+POST /Startup/User {Name, Password},
#   POST /Startup/RemoteAccess, POST /Startup/Complete; then /Library/VirtualFolders?paths=/media/...
```
Sign in from the admin panel's TV card with server `http://jellyfin:8096`. Then act as the
phone app with a user token: `GET /Sessions?controllableByUserId=<user>` must list
*AirplaneMode TV*; `POST /Sessions/<id>/Playing?playCommand=PlayNow&itemIds=<id>&startPositionTicks=...`
plays; `/Sessions/<id>/Playing/Pause|Unpause|Stop|Seek` and `POST /Sessions/<id>/Command
{"Name": "SetAudioStreamIndex", "Arguments": {"Index": "2"}}` are the remote. A highest
bitrate under the film's makes Jellyfin transcode (`PlayMethod: Transcode`).

## 6. On-device checklist (`docs/testing.md`)

**All items are still unchecked. The hardware build is in progress; nothing has been tested on it yet.** Items:
router-setup.sh on the real firmware (uhttpd), two radios, admin reaches ROUTER_URL, scan,
connect + wwan address, `uci apply` reloads radios, real captive portal + shared sign-in,
passthrough popup, admin DNS gives captive (not offline), offline popup on iPhone/Android +
`fw4 print`, auto-join between networks, Ethernet first (`ip route` metrics), MAC clone,
hotspot change survives reboot, **8080 not reachable from the upstream side**, a real VPN
(handshake, home IP, no leak, DNS, Docker traffic), VPN behind a sign-in page (the sign-in
window opens, only web gets out, the tunnel comes back after sign-in; how long netifd takes),
the router helper (`ubus -v list airplanemode` on FriendlyWrt and GL.iNet), devices +
pause (also with the VPN), data use accuracy, model tokens/s (update decision 0003),
temperature/power, TV Board on a real TV, TV mode (`/dev/dri`, HDMI), films + Jellyfin on the TV,
and decision 0036's apps/photos/music bar/quiet hours on the TV plus HDMI-CEC (`/dev/cec0` on
FriendlyWrt? `cec-ctl --monitor` in the container?). Keep this list current when behaviour changes.
