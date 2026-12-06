# The TV player: films on the HDMI TV, Cinema's remote, Jellyfin "Play on"

Decision 0032 (builds on 0031, the kiosk). Code: `kiosk/tvplayer.py` (one file, aiohttp),
started by `kiosk/run.sh`. Tests: `kiosk/tests/test_tvplayer.py`.

## Processes in the kiosk container

```
tini → run.sh (root)
        ├─ seatd                         (drm mode only)
        ├─ su-exec kiosk python3 tvplayer.py   ← restarted by run.sh's loop if it dies
        │     └─ mpv ... <url>           one process per title, while something plays
        └─ su-exec kiosk cage -d -- session.sh <TV Board url>
              └─ chromium --app=...      TV Board
```

mpv connects to cage's Wayland socket (`/run/kiosk/wayland-0`) as a **second toplevel**: cage
shows it full screen on top of Chromium. When mpv exits (end, Stop, a new title), Chromium is
visible again. Checked in the headless backend with grim screenshots.

`tvplayer.py` env: `ADMIN_URL`, `BOX_URL` (`http://proxy`), `DATA_DIR` (`/data` = the
`kiosk-data` volume), `XDG_RUNTIME_DIR`, `KIOSK_VO` (`gpu,wlshm`; headless: `wlshm`),
`KIOSK_HWDEC` (`auto-safe`), `KIOSK_AO` (`alsa`; headless: `null`), `KIOSK_AUDIO_DEVICE`,
`JELLYFIN_DEVICE_NAME` (`AirplaneMode TV`), `TVPLAYER_PORT` (8000).

## Classes

| Class | Job |
|---|---|
| `Hub` | The shared state `{v, ready, playing, jellyfin}` and the long-poll (`bump()` sets an `asyncio.Event` and makes a new one; `wait(since)` returns at once if `since != v`). |
| `Mpv` | Starts mpv (`--fs --idle=no --keep-open=no --input-ipc-server=/run/kiosk/mpv.sock --cache ... --input-default-bindings=no`, `--start`, `--volume`, extra args), connects to the socket (retries for 10 s), `observe_property` on `time-pos, duration, pause, volume, mute, track-list, aid, sid, paused-for-cache`. `send(command)` waits up to 3 s for the matching `request_id`. The read task calls back `prop`, `seek`, `playback-restart`, `end-file`, and `exit` when the process ends by itself (not after `stop()`). |
| `Player` | What's on: `now = {id, title, source: drop|jellyfin, by, pos, at, duration, paused, started, buffering, volume, muted, audio, subs, aid, sid, item, meta, url, announced}`. `public()` extrapolates `pos` from `at` while playing. `play()` (under a lock) notifies `stopped` for the old one, starts mpv (keeps the volume), then `started`. Progress notifications only after `announced` (so Jellyfin hears `started` first). `control(kind, value)` maps to mpv commands and validates (numbers finite, track ids from the current track list, `sub` 0 = off). |
| `Admin` | `whois()` = admin `GET /api/me` with the phone's `X-Forwarded-For` and `am_who` cookie (cached 30 s per pair); `is_admin()` = `/api/admin/session` with the `am_admin` cookie (format checked first); `tv_showing()` = `/api/tv-out`'s `show`. |
| `Jellyfin` | Sign-in, the websocket session, commands from the server, reports back (below). |

`watch()` (every 3 s): `ready = tv_showing() and /run/kiosk/wayland-0 exists`. Going not ready
stops playback (cage is about to go, and mpv with it).

## HTTP API (Caddy: `handle /api/tv/*` → `kiosk:8000`, path kept)

| Method + path | Who | Does |
|---|---|---|
| `GET /api/tv/state?since=N` | anyone | Long-poll 25 s. `{v, ready, playing, jellyfin}`; `playing` = `Player.public()`: `{id, title, source, by: {id, name, avatar}, pos, duration, paused, buffering, volume, muted, audio: [{id, title, lang, codec, external}], subs, aid, sid, item}` |
| `POST /api/tv/play {path, title?, start?}` | anyone, `X-AirplaneMode: 1` | `path` must match `^/drop/api/files/[0-9a-f]{16}$` (400 otherwise); 409 when not `ready`; plays `BOX_URL + path`. `by` from `whois()` (else "Someone"). 503 if mpv didn't start |
| `POST /api/tv/control {type, value?}` | anyone, header | 409 when nothing plays; 400 for an unknown type or bad value. Waits up to 0.6 s for mpv to confirm, then answers with the new state |
| `GET /api/tv/jellyfin` | admin | `{server, user, connected, error, max_mbps, device}` |
| `PUT /api/tv/jellyfin {server, user, password, max_mbps?}` | admin, header | Validates (`SERVER_RE`: http(s), host, port, path; user 1-100 chars; max_mbps 1-100), `POST /Users/AuthenticateByName`, saves `{server, user, user_id, token, device_id, max_mbps}` to `/data/jellyfin.json` (tmp + rename, 0600). 400 with a human message on a wrong password, an unreachable server or a timeout |
| `DELETE /api/tv/jellyfin` | admin, header | Stops Jellyfin playback, `POST /Sessions/Logout`, deletes the file (keeps the device id in memory) |
| `GET /health` | (not routed by Caddy) | `{ok: true}` |

## Jellyfin

- `Authorization` / `X-Emby-Authorization`: `MediaBrowser Client="AirplaneMode", Device="AirplaneMode
  TV", DeviceId="airplanemode-<hex>", Version="0.1"[, Token="..."]`.
- `_run()` loops `_session_once()` with backoff 5 s → 300 s; `error` holds the last failure
  for the panel.
- `_session_once()`: **`POST /Sessions/Capabilities/Full` first** (creates the session with the
  box's name), websocket `ws(s)://server/socket?api_key=TOKEN&deviceId=ID`, wait 0.5 s,
  **capabilities again**. Without the first call the box dropped off the cast list after a
  restart (`SupportsRemoteControl: false`). Then reads messages: `ForceKeepAlive` (sends
  `KeepAlive` every half of it), `Play`, `Playstate`, `GeneralCommand`. A 10 s ticker reports
  progress while a Jellyfin title plays.
- `Play`: item ids checked against `JF_ID_RE`; `PlayNow` with `StartIndex` and the rest as
  `queue`; `PlayNext`/`PlayLast` add to the queue when Jellyfin is already playing.
- `play_item()`: `GET /Items?ids=&userId=&fields=MediaSources` (title; series as
  `Show · S1E2 · Name`), `POST /Items/{id}/PlaybackInfo` with `device_profile(max_bps)`
  (direct play h264/hevc/vp9/av1/... in mp4/mkv/webm/..., ≤1920×1080; transcode to H.264 + AAC
  in HLS `ts`). If the source has a `TranscodingUrl` and no direct stream: play
  `server + TranscodingUrl` (+ `api_key` if missing), else
  `/{Videos|Audio}/{id}/stream?static=true&mediaSourceId=&api_key=`. In both cases mpv gets
  `--start` (the HLS playlist covers the whole film). Direct streams map Jellyfin's stream
  indexes to mpv's per-type ids (`jf_track_map`: embedded streams of that type, sorted by
  `Index`, numbered from 1) for `--aid`/`--sid`, and add external subtitles with
  `--sub-file=server + DeliveryUrl + api_key`.
- `Playstate` (`PlayPause, Pause, Unpause, Stop, Seek, NextTrack, Rewind, FastForward`) and
  `GeneralCommand` (`SetVolume, VolumeUp/Down, Mute, Unmute, ToggleMute, SetAudioStreamIndex,
  SetSubtitleStreamIndex`) act **only on a Jellyfin title**; a phone's film isn't steered from
  Jellyfin. In a transcode, a track change restarts `play_item` at the current position.
- Reports (`_report`, serialized by `_report_lock` so the server sees them in order):
  `/Sessions/Playing` (started), `/Sessions/Playing/Progress`, `/Sessions/Playing/Stopped`
  with `ItemId, MediaSourceId, PlaySessionId, PositionTicks, IsPaused, IsMuted, VolumeLevel,
  PlayMethod, AudioStreamIndex, SubtitleStreamIndex`. After `stopped` of a transcode:
  `DELETE /Videos/ActiveEncodings`. If the title ended (within 2 s of the duration) and the
  queue isn't empty, the next item starts.

## Front ends

- Cinema (`../airplanemode-cinema`, 0.3.0): `tvLoop()` long-polls `../api/tv/state`, backs off
  60 s on errors (no kiosk); *On the TV* (`#toTv`, in the player bar while `ready`) →
  `POST ../api/tv/play` with `new URL(src(current), location.href).pathname` and the phone's
  position, then pauses the phone. The *Now on the TV* bar (`#nowTv`, every screen) is
  re-rendered on each state; it asks before replacing or stopping someone else's film (`by.id`
  vs the phone's own `GET ../api/me` id).
- Admin panel: the TV card's *Jellyfin on the TV* section (see [frontends.md](frontends.md)).

## Testing

- `python kiosk/tests/test_tvplayer.py` (needs `aiohttp`): `FakeMpv` (answers like mpv's IPC),
  `FakeAdmin`, and a fake Jellyfin (aiohttp app with auth, capabilities, socket, items,
  PlaybackInfo with or without `TranscodingUrl`, the session reports, logout). CI runs it.
- Real Jellyfin in the dev stack: see [testing.md](testing.md#films-on-the-tv-and-jellyfin).
