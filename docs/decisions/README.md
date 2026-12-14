# Decisions

One short file per significant decision: the context, what we decided, and what it costs.
When a decision changes, add a new record that supersedes the old one rather than
rewriting history.

| # | Decision |
|---|---|
| [0001](0001-repo-layout.md) | One platform repo, one repo per app, joined by images |
| [0002](0002-hardware-targets.md) | NanoPi R6S first, GL.iNet as a lite profile, arm64 only |
| [0003](0003-shared-model-service.md) | One shared language model, served by llama.cpp |
| [0004](0004-offline-first.md) | Download while online, run without |
| [0005](0005-front-door.md) | Caddy on 8080, apps under path prefixes |
| [0006](0006-router-control-via-ubus.md) | Control the router through its own API (ubus), not a privileged container |
| [0007](0007-shared-captive-portal-sign-in.md) | One sign-in for everyone: NAT plus captive-portal detection |
| [0008](0008-least-privilege-router-login.md) | A Wi-Fi-only router login for the admin service |
| [0009](0009-connectivity-supervisor.md) | Staying connected: auto-join, Ethernet first, rebind off, offline popup |
| [0010](0010-home-vpn-devices-data-use.md) | Home VPN (WireGuard), connected devices with pause, data use per network |
| [0011](0011-install-site.md) | A homepage and one-line installer in their own repo (`airplanemode-site`) |
| [0012](0012-site-own-server.md) | The homepage goes on its own server, not GitHub Pages (superseded by 0019) |
| [0013](0013-cinema-drop-folders-app-switches.md) | Cinema, Drop folders and "downloads off" (admin), app switches on the menu |
| [0014](0014-quickshot.md) | QuickShot: a swipe feed over a Drop folder, with comments in its own volume |
| [0015](0015-doom.md) | Doom: PrBoom+ in the browser with touch controls, Freedoom, and the Layover airport episode made in code |
| [0016](0016-games-and-couch.md) | Gate Change and Passport (card games with rooms and bots), Wayfarer (trivia from Wikivoyage), The Couch (therapist simulator) |
| [0017](0017-no-model-apps-on-lite.md) | No model apps (Dark Light, Travel Guide, The Couch) on the GL.iNet lite profile |
| [0018](0018-gemma-4-e2b.md) | Shared model: Gemma 4 E2B instead of Qwen2.5-1.5B |
| [0019](0019-site-on-pages-own-domain.md) | The homepage on GitHub Pages under its own domain, airplanemode.xin (supersedes 0012) |
| [0020](0020-prompts-on-gemma-4-e2b.md) | The model apps' prompts and checks retuned for Gemma 4 E2B, with an eval per app |
| [0021](0021-whos-who.md) | Who's who: a name and a picture per device (MAC + cookie), kept by the admin service |
| [0022](0022-rooms-sdk.md) | A shared Rooms SDK (`sdk/rooms`, `amrooms`) for multiplayer apps; Gate Change and Passport use it |
| [0023](0023-sync-watch.md) | Sync Watch: watch parties in Cinema, every phone in step, anyone controls |
| [0024](0024-performance-pass.md) | Performance pass: model on the fast cores, Caddy sends Drop's files, zstd |
| [0025](0025-lost-and-found.md) | Lost & found: when each device was last on the hotspot (admin only) |
| [0026](0026-drop-read-only.md) | Drop is read-only for everyone but the admin, unless the admin opens it up |
| [0027](0027-tv-board.md) | TV Board: who's home, notes, reservations and a photo slideshow on any screen |
| [0028](0028-default-hotspot-name.md) | Hotspots start as `airplane.mode-XXXXXX` with a generated password |
| [0029](0029-known-networks.md) | Known public networks: labelled in scans, one-tap join, auto-join only when ticked |
| [0030](0030-first-aid.md) | First aid: hand-checked emergency data, no model; the country from the phone's time zone and the box's public IP |
| [0031](0031-hdmi-kiosk.md) | TV mode: TV Board on the box's HDMI port, with the time zone from the phones |
| [0032](0032-tv-player-jellyfin.md) | Films on the hotel TV: a TV player in the kiosk, Cinema's remote, and Jellyfin's "Play on" |
| [0033](0033-signin-window-and-router-helper.md) | The home VPN pauses itself (web only) for hotel sign-in pages; network/firewall changes only through a router helper |
| [0034](0034-party-quiz.md) | Party Quiz: phones as buzzers, a shared screen as the board, Wayfarer's bank |
| [0035](0035-trip-kit.md) | Trip kit: the group's plans, packing and money, and outside calendars kept for offline use |
| [0036](0036-tv-shell-apps-photos-remote.md) | More for the TV: a shell page that never reloads, apps' boards, photos from phones, today's plans, the TV's own remote, quiet hours |
