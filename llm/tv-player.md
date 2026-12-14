# The TV player: the TV's shell page, films, photos, Jellyfin "Play on", HDMI-CEC, quiet hours

Decision 0032 (builds on 0031, the kiosk), extended by decision 0036. Code: `kiosk/tvplayer.py`
(one file, aiohttp) and `kiosk/screen.html` (the page Chromium shows), started by `kiosk/run.sh`.
Tests: `kiosk/tests/test_tvplayer.py`.

## Processes in the kiosk container

```
tini → run.sh (root)
        ├─ seatd                         (drm mode only)
        ├─ su-exec kiosk python3 tvplayer.py   ← restarted by run.sh's loop if it dies
        │     ├─ mpv ... <url>           one process per title, while something plays
        │     └─ cec-ctl --monitor       only with a real /dev/cec0 (decision 0036)
        └─ su-exec kiosk cage -d -- session.sh http://proxy/api/tv/screen
              └─ chromium --app=...      the shell page (screen.html): TV Board / an app in a frame
```

Since decision 0036 `run.sh` asks the **TV player**, not the admin service: every `KIOSK_POLL`
(5) s it reads `GET 127.0.0.1:8000/api/tv/display` (`{on, tz, busy}`; the `tz` re-checked by
pattern, else `UTC`). `on` and no browser → start cage on `/api/tv/screen`; a new `tz` → restart
only while `busy` is false; `on: false` → stop; no answer → keep what's on. `stop()` (and a cage
crash) removes `/run/kiosk/wayland-0{,.lock}`, which the TV player reads as "the screen is up".
The device-group loop also covers `/dev/cec*` and skips gid 0 (compose's `/dev/null` stand-in).

mpv connects to cage's Wayland socket (`/run/kiosk/wayland-0`) as a **second toplevel**: cage
shows it full screen on top of Chromium. When mpv exits (end, Stop, a new title), Chromium is
visible again. Checked in the headless backend with grim screenshots.

`tvplayer.py` env: `ADMIN_URL`, `BOX_URL` (`http://proxy`), `DATA_DIR` (`/data` = the
`kiosk-data` volume), `XDG_RUNTIME_DIR`, `KIOSK_VO` (`gpu,wlshm`; headless: `wlshm`),
`KIOSK_HWDEC` (`auto-safe`), `KIOSK_AO` (`alsa`; headless: `null`), `KIOSK_AUDIO_DEVICE`,
`JELLYFIN_DEVICE_NAME` (`AirplaneMode TV`), `TVPLAYER_PORT` (8000). Decision 0036:
`KIOSK_CEC_DEVICE` (`/dev/cec0`), `CEC_CTL` (`cec-ctl`, v4l-utils; the tests point it at a fake),
`KIOSK_QUIET_IDLE` (600 s with nothing on before quiet hours darken the screen),
`KIOSK_WAKE_WAIT` (20 s a play request waits for the screen). Constants: `MAX_PHOTOS = 500`,
`PAGE_RE` (the box's own paths: `/`, no `//`, no `..`, a plain query), `TZ_RE`.

## Classes

| Class | Job |
|---|---|
| `Hub` | The shared state and the long-poll (`bump()` sets an `asyncio.Event` and makes a new one; `wait(since)` returns at once if `since != v`). `public()` = `{v, ready, playing, photos, tv, jellyfin, cec}`. Internal: `show` (the admin's), `display` (cage should run), `last_busy` (monotonic), `on_photos_stop` / `wake` (set by `make_app`). `busy()` = a film, photos or an app is on. `tv` = `tv_view()` of the admin's answer |
| `Mpv` | Starts mpv (`--fs --idle=no --keep-open=no --input-ipc-server=/run/kiosk/mpv.sock --cache ... --input-default-bindings=no`, `--start`, `--volume`, extra args), connects to the socket (retries for 10 s), `observe_property` on `time-pos, duration, pause, volume, mute, track-list, aid, sid, paused-for-cache`. `send(command)` waits up to 3 s for the matching `request_id`. The read task calls back `prop`, `seek`, `playback-restart`, `end-file`, and `exit` when the process ends by itself (not after `stop()`). |
| `Player` | What's on: `now = {id, title, source: drop|jellyfin, by, pos, at, duration, paused, started, buffering, volume, muted, audio, subs, aid, sid, item, meta, url, announced}`. `public()` extrapolates `pos` from `at` while playing. `play()` (under a lock) notifies `stopped` for the old one, starts mpv (keeps the volume), then `started`. Progress notifications only after `announced` (so Jellyfin hears `started` first). `control(kind, value)` maps to mpv commands and validates (numbers finite, track ids from the current track list, `sub` 0 = off). Since 0036: `play()` first stops the photos (`hub.on_photos_stop`); `public()` has `video` (false when the track list has no non-album-art video: music, which the shell shows as a bar) |
| `Photos` | Decision 0036. `now = {id, title, items: [{path, title}], index, paused, interval, by}`; `show()` publishes and starts `_tick` (advances every `interval` while not paused, more than one item); `control(kind)`: `next`/`prev` (wrap), `pause`/`resume`/`toggle`, `stop`; 409 with nothing on, 400 for an unknown kind; each control restarts the timer. `photo_items(raw)` checks the list (1-500, every `path` matches `DROP_FILE_RE`) |
| `Cec` | Decision 0036, HDMI-CEC through `cec-ctl -d CEC_DEVICE`. `present()` = a character device whose major isn't 1 (so not `/dev/null`/`/dev/zero`). `_monitor()`: `--playback --osd-name AirplaneMode`, then `--monitor`, parsing `USER_CONTROL_PRESSED` + the next `ui-cmd: ... (0xNN)` line through `CEC_KEYS`; `hub.cec` true while it runs; restarts after 5 s, gives up after 5 quick failures. `wake_tv()` = `--to 0 --image-view-on`, `standby_tv()` = `--to 0 --standby` (only when `hub.cec`). **Untested on the R6S** |
| `Admin` | `whois()` = admin `GET /api/me` with the phone's `X-Forwarded-For` and `am_who` cookie (cached 30 s per pair); `is_admin()` = `/api/admin/session` with the `am_admin` cookie (format checked first); `tv_out()` = the whole `GET /api/tv-out` answer (`None` when it doesn't answer); `clear_app()` = `PUT /api/tv-out/app {app: null}` (the remote's back key while an app is on). |
| `Jellyfin` | Sign-in, the websocket session, commands from the server, reports back (below). |

`watch()` (every 3 s) calls `tv_tick(app, admin.tv_out(), wayland-0 exists)`. `tv_tick`: no
answer → change nothing; `hub.tv = tv_view(t)` (page and app page checked by `PAGE_RE`, names
cut, `tz` by `TZ_RE` else `UTC`, `quiet` = the admin's `quiet.now`); `busy()` refreshes
`last_busy`; `asleep = show and quiet and now - last_busy >= QUIET_IDLE` (then CEC standby);
`display = show and not asleep`; `ready = display and socket up`. Going not ready stops the film
and the photos (cage is about to go, and mpv with it).

`wake_screen(app)` (before `play`, `photos`, and a Jellyfin `play_item`): sets `last_busy`; if
not ready but `show`, sets `display` (run.sh starts cage), `wake_tv()`, and waits up to
`WAKE_WAIT` for `ready`; if ready, wakes the TV over CEC in the background. Returns `ready`
(the handlers answer 409 "The TV isn't on" when false).

`remote_key(app, key)` (the TV's remote): a film first (`ok` toggle, `play`/`pause`, left/right
skip -10/+30 s, up/down/vol ±5, `mute`, back/stop = stop), else photos (`ok` toggle,
left/right prev/next, back/stop), else an app on the TV (back/stop → `admin.clear_app()`).

## The shell page (`kiosk/screen.html`, decision 0036)

Served by `GET /api/tv/screen` (`Cache-Control: no-store`); Chromium opens only this, so changing
what's on is a DOM change, never a browser restart (a film in mpv keeps playing). It long-polls
`/api/tv/state` (2 s back-off on errors) and `apply()`s:
- `setFrame(tv)`: the iframe shows `tv.app.page` + `tv=1` (`withTv`), else `tv.page` (TV Board);
  `src` only changes when the address does.
- A `message` from the frame (same origin, `e.source` the frame) `{type: "airplanemode:tv-done"}`
  while an app is on → `PUT /api/tv-out/app {app: null}` with `X-AirplaneMode: 1`.
- `setPhotos(p)`: two `<img>`s cross-fade (`imgA`/`imgB`), the next photo is preloaded, a caption
  (title, "n of m", from whom) shows for 5 s, a *Paused* tag.
- `setMusic(p)`: a now-playing bar only when `playing.video === false` (title, who started it,
  progress extrapolated every second).

## HTTP API (Caddy: `handle /api/tv/*` → `kiosk:8000`, path kept)

| Method + path | Who | Does |
|---|---|---|
| `GET /api/tv/state?since=N` | anyone | Long-poll 25 s. `{v, ready, playing, photos, tv, jellyfin, cec}`; `playing` = `Player.public()`: `{id, title, source, by: {id, name, avatar}, pos, duration, paused, buffering, volume, muted, audio: [{id, title, lang, codec, external}], subs, aid, sid, item, video}`; `photos` = `Photos.public()` or `null`; `tv` = `{page, app: {id, name, page, by} \| null, quiet, tz}`; `cec` = the TV's remote works |
| `GET /api/tv/screen` | anyone (Chromium) | `screen.html` (decision 0036) |
| `GET /api/tv/display` | anyone (run.sh) | `{on: hub.display, tz: hub.tv.tz, busy: hub.busy()}` |
| `POST /api/tv/play {path, title?, start?}` | anyone, `X-AirplaneMode: 1` | `path` must match `^/drop/api/files/[0-9a-f]{16}$` (400 otherwise); `wake_screen()` first, 409 if the TV still isn't on; stops the photos; plays `BOX_URL + path`. `by` from `whois()` (else "Someone"). 503 if mpv didn't start |
| `POST /api/tv/photos {items: [{path, title?}], start?, interval?, title?}` | anyone, header | Decision 0036. `photo_items()` (400: empty, over 500, not a Drop file), `start` out of range → 0, `interval` clamped 3-60 (default 8), `wake_screen()` (409), stops a film, `Photos.show()`. Returns the state |
| `POST /api/tv/photos/control {type}` | anyone, header | `next`, `prev`, `pause`, `resume`, `toggle`, `stop`; 409 with no photos, 400 for an unknown type; refreshes `last_busy` |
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
- Admin panel: the TV card's *now on the TV*, quiet hours, CEC line and *Jellyfin on the TV*
  (see [frontends.md](frontends.md)).
- Decision 0036, other repos: TV Board 0.2.0's phone page (`/tv/`) has *On the TV* (what's on,
  the apps from `GET /api/tv-out`'s `apps`, back to TV Board) and today's/tomorrow's Trip kit
  plans (`TRIP_URL`); Party Quiz 0.2.0 has *Show on the TV* and posts `airplanemode:tv-done`;
  Drop 0.4.0 has *On the TV* for a photo and *Slideshow on the TV* for a folder
  (`/api/tv/photos`) with a small remote.

## Testing

- `python kiosk/tests/test_tvplayer.py` (needs `aiohttp`): `FakeMpv` (answers like mpv's IPC),
  `FakeAdmin`, and a fake Jellyfin (aiohttp app with auth, capabilities, socket, items,
  PlaybackInfo with or without `TranscodingUrl`, the session reports, logout). CI runs it.
  Decision 0036 adds `t_photos` (header, bad lists, photos replace a film and back, controls
  wrap, the timer, 409), `t_screen_and_display` (the shell page, `/api/tv/display`, `tv_view`
  refusing bad pages/zones), `t_quiet_hours` (`tv_tick` with a fake clock: dark after
  `QUIET_IDLE`, a play wakes it and sends `--image-view-on`, stays on while playing, unplugged =
  409) and `t_cec` (a fake `cec-ctl` printing monitor output: keys → mpv commands, photos
  stepping, back clears an app; `/dev/null`-like devices count as absent).
- Real Jellyfin in the dev stack: see [testing.md](testing.md#films-on-the-tv-and-jellyfin).
