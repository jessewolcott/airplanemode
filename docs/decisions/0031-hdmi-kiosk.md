# 0031. TV mode: TV Board on the box's HDMI port, with the time zone from the phones

Date: 2026-12-06 · Status: accepted

## Context

The plan agreed on 2026-11-22 (`docs/app-ideas.md`) put "TV mode" after TV Board (decision
0027): plug a TV into the NanoPi R6S's HDMI port and the box shows `/tv/screen` on it, with
nothing to set up. GL.iNet boxes have no HDMI, so it's R6S only. Phones and laptops can open
the same page anywhere.

Three things needed deciding:

- **How to draw on the TV without giving a container the keys to the box.** A browser needs a
  display server, and the usual way to run one in Docker is a privileged container.
- **What clock the TV shows.** The box's own clock runs in UTC (FriendlyWrt's default), and
  TV Board's clock runs in the browser's time zone. On a phone that's the phone's zone. In a
  browser on the box it's the box's UTC, which is wrong everywhere a traveller goes.
- **What address the TV shows.** TV Board shows "post from your phone at `<address>/tv/`". In
  the kiosk the browser reaches the box as `proxy` (Docker's network name), which phones can't
  open.

## Decision

- **A kiosk container** (`kiosk/`, built on the box like the admin service, image
  `airplanemode-kiosk:local`), in compose's new **`hdmi` profile**, which only the R6S profile
  turns on:
  - **cage** (a Wayland compositor that shows one app full screen) running **Chromium** in
    kiosk/app mode;
  - **not privileged**: it gets `/dev/dri` (the display and render devices) and nothing else.
    **seatd** inside the container hands cage the display; cage and Chromium run as an
    unprivileged `kiosk` user. Only `run.sh` (the supervisor) is root, to start seatd and to
    join the render device's group;
  - a **Chromium policy** blocks every address except the box (`proxy`), and turns off
    downloads, printing, devtools, sign-in, sync, passwords, translate, notifications,
    geolocation and the camera/microphone. Chromium's own sandbox is off (`--no-sandbox`): it
    needs user namespaces the container doesn't get, and the container plus the policy are
    the fence instead;
  - the output is set to 1920×1080 (`KIOSK_MODE`), so a 4K TV doesn't make the board slow or
    tiny.
- **The admin service decides, the kiosk follows.** `GET /api/tv-out` (public, read-only)
  reads the HDMI connectors from sysfs (`/sys/class/drm/card*-HDMI-A-*/status`) and answers
  `{available, connected, outputs, enabled, board, kiosk, page, tz, show}`. `show` = a TV is
  plugged in, the admin didn't switch it off, and TV Board is installed and on the menu. The
  kiosk polls it every 5 s and starts or stops the browser. Unplugging the TV stops it, and a
  crashed browser starts again (after 5 quick crashes in a row it waits a minute).
- **The admin panel** gets a *TV on the HDMI port* card, shown only on a box with HDMI
  connectors, with the state and an on/off switch (`PUT /api/admin/tv-out`).
- **The time zone comes from the phones.** The landing page already asks `/api/status` every
  few seconds; it now sends the phone's time zone with it (`?tz=`, from `Intl`). Phones set
  their zone from the cell network when they land (decision 0030 relies on the same thing).
  The admin service keeps one zone per client IP, and the TV uses the one most phones
  reported in the last 6 hours (ties: the latest). It remembers the last answer
  (`store.data["tz"]`), and falls back to `TZ` from `.env`, then UTC. The kiosk restarts
  Chromium in the new zone when the answer changes. Zones are checked against a strict
  pattern (`Area/City`) before they're used.
- **The address comes from the admin too.** `page` is `/tv/screen?addr=<LAN_IP:HTTP_PORT>`.
  TV Board 0.1.1 shows `addr` (checked against a strict pattern) instead of the page's own
  host. The IP, not `airplane.mode`, because phones using Private DNS can't resolve local names.
- **Caddy lets `proxy` in.** The front door redirects unknown host names to the landing page (the
  offline popup). `proxy` is now on its list of the box's own names, since the kiosk uses it.
- **`update.sh` skips the kiosk on a box without `/dev/dri`**, with a warning, because compose
  refuses to start anything when a listed device is missing.

## Consequences

- **The image is big:** ~880 MB on arm64, ~930 MB on a PC (Chromium ~320 MB, Mesa's GPU drivers pull in LLVM ~150 MB).
  The plan guessed ~400 MB. The R6S has room (32 GB eMMC), and removing `hdmi` from
  `COMPOSE_PROFILES` skips it. A smaller browser (WPE WebKit's `cog`) could replace Chromium
  later if size matters; it isn't packaged for Alpine today.
- **Memory:** about 200–250 MB while a TV is plugged in (measured on a PC with software
  rendering), nothing while unplugged (only the shell loop runs). Limit: `KIOSK_MEM`, 768 MB.
- The admin service makes no new router calls: no ubus, no ACL change. The kiosk talks only to
  the admin service and the front door.
- The arm64 image builds (checked under emulation); CI builds the PC one on every push.
- TV Board needs 0.1.1 for the address on the TV. On 0.1.0 the hint says `proxy/tv/`.
- **Tested** in the dev stack with cage's headless backend (`KIOSK_BACKEND=headless`, with
  `/kiosk/screenshot.sh` saving what the TV would show): full screen at 1080p, emoji, the
  address, Tokyo/New York/Paris clocks, plug/unplug through `/api/mock/world {"hdmi": …}`,
  and a time-zone change restarting the browser.
- **Untested** (nothing has run on the R6S yet):
  - whether FriendlyWrt's kernel exposes `/dev/dri` and the HDMI connectors in sysfs, and
    their names;
  - seatd and cage on the real display (the DRM path), and whether Chromium uses the Mali GPU
    (Mesa's panfrost) or falls back to software;
  - real TVs: overscan, 4K TVs taking the 1080p mode, HDMI-CEC (not used), the screen
    sleeping;
  - CPU use of the slideshow on the R6S.
