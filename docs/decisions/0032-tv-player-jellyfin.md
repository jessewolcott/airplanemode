# 0032. Films on the hotel TV: a TV player in the kiosk, Cinema's remote, and Jellyfin's "Play on"

Date: 2026-12-06 · Status: accepted

## Context

The plan agreed on 2026-11-22 (`docs/app-ideas.md`) ends with "Jellyfin on the hotel TV": in
the hotel room, with the box online and a TV on its HDMI port (decision 0031), your home
Jellyfin library plays on the TV with a phone as the remote. Cinema's own films (Drop's files)
should go to the TV the same way, and every phone in Cinema should see what's on and steer it.

The questions:

- **What plays the video?** The kiosk's Chromium is busy showing TV Board and can't play most
  of what a Jellyfin library holds (MKV, HEVC, AC3, PGS subtitles).
- **How do phones reach it?** The official Jellyfin apps already have "Play on <device>". For
  Drop's films, Cinema needs a button and a remote.
- **How does the box sign in to Jellyfin?** The plan said "API key in admin settings". But
  Jellyfin lists cast targets per user: an API key's session belongs to nobody.

## Decision

- **A TV player in the kiosk container** (`kiosk/tvplayer.py`, Python + aiohttp, Alpine
  packages, run as the unprivileged `kiosk` user by `run.sh`, restarted if it dies):
  - Each title is an **mpv** process started as a **second window in cage's session**. cage
    shows it full screen on top of TV Board; when it exits, the board is back. mpv is steered
    over its JSON IPC socket and reports position, tracks, pause, volume and buffering.
  - Video output `gpu` (the Mali GPU through Mesa) with `wlshm` (software) as the fallback;
    decoding `--hwdec=auto-safe`, so software on the CPU unless a hardware decoder works.
  - Sound through ALSA: `/dev/snd` is bind-mounted (not a `devices:` entry, so a box without
    sound still starts) with a cgroup rule for ALSA's device numbers. `KIOSK_AUDIO_DEVICE`
    picks the HDMI card if ALSA's default isn't it.
- **One API for every phone, at `/api/tv/`** (Caddy routes it to the kiosk, before the admin
  service's `/api/`):
  - `GET /api/tv/state?since=N` (long-poll): `ready` (TV Board is on a plugged-in TV),
    `playing` (title, source, who started it, position, duration, paused, buffering, volume,
    mute, audio and subtitle tracks) and `jellyfin` (signed in and connected).
  - `POST /api/tv/play {path, title, start}`: **only Drop's files** (`/drop/api/files/<id>`),
    fetched from the box itself (`http://proxy`). The TV never opens an address a phone typed.
    Who started it comes from who's who (decision 0021).
  - `POST /api/tv/control {type, value}`: pause, resume, toggle, seek, skip, volume, mute,
    audio, sub, stop.
  - Anyone on the hotspot can play and steer, like Sync Watch (decision 0023). The phones ask
    first before replacing or stopping someone else's film; the server doesn't enforce it.
- **Cinema** gets *On the TV* in the player bar (sends the film from where the phone is) and a
  *Now on the TV* bar on every screen while something plays: position, play/pause, −10/+30,
  volume, sound and subtitle tracks, stop, and who started it. Cinema 0.3.0.
- **Jellyfin: a cast target signed in as a user.** The admin panel's TV card signs in with
  the server address, user name and password (`PUT /api/tv/jellyfin`, admin only, checked
  through the admin service's session like Drop does, decision 0013). The box keeps **only
  the access token** (`kiosk-data` volume, mode 600) and never stores the password; *Sign out*
  revokes the token on the server.
  - The player keeps a websocket open, reports its capabilities **before and after** opening
    it (otherwise Jellyfin left the box off the cast list after a restart: found by testing),
    and answers `Play` (with start position, tracks, queues), `Playstate` (pause, seek, stop,
    next) and `GeneralCommand` (volume, mute, audio and subtitle track). It reports
    started/progress (every 10 s)/stopped in order, so the Jellyfin app shows what's on and where.
  - **Direct stream** when the film fits the limits, else Jellyfin **transcodes** to H.264 in
    HLS. The limits: the admin's *highest bitrate* (default 8 Mbit/s, for hotel lines and
    home uploads) and 1080p (the box decodes on its CPU). Track changes in a transcode
    restart the stream at the same place with the new track.
  - The box reaches home through the home VPN (decision 0010) or any address that works from
    the hotel. Nothing new in the router: no ubus calls, no ACL change.
- `KIOSK_MEM` goes from 768 MB to 1 GB: TV Board plus a 1080p film measured ~580 MB on a PC.

## Consequences

- Jellyfin's remote only steers what Jellyfin started; a film from a phone in Cinema is steered
  from Cinema. A new "Play on" replaces whatever is on (the Jellyfin app doesn't ask first).
- mpv adds ~70 MB to the kiosk image and ~250-300 MB of memory while a film plays. Chromium
  stays loaded underneath (the board is back instantly).
- **Tested**: unit tests with a fake mpv and a fake Jellyfin (`kiosk/tests/test_tvplayer.py`,
  in CI). In the dev stack, with the kiosk's headless backend: films from Drop played full
  screen over TV Board, the remote from Cinema at phone size, and a **real Jellyfin 10.10.7
  server** in Docker. Its "Play on" list showed the box, and playback started at the asked
  position. Pause, seek, sound and subtitle tracks, volume and mute worked and were reported
  back. Transcoding at a 1 Mbit/s limit worked, a queue moved on to the next item, and sign-out
  revoked the token.
- **Untested**:
  - everything on the R6S: sound over HDMI (which ALSA card), the GPU video output, whether
    any hardware decoder works through mpv on FriendlyWrt (Rockchip's own decoder needs a
    patched ffmpeg that Alpine doesn't have), and CPU use of 1080p HEVC in software;
  - the official Jellyfin apps on real phones (tested with the same API calls they make);
  - Jellyfin through the home VPN from a hotel line.
