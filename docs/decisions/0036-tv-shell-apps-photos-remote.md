# 0036. More for the TV: apps on the screen, photos from phones, the TV's own remote, quiet hours

Date: 2026-12-14 · Status: accepted

## Context

TV mode (decisions 0031, 0032) shows TV Board on a TV plugged into the R6S, and plays films and
music from Cinema and Jellyfin over it. Four things were asked for next:

- **apps on the TV**: Party Quiz already has a board page (`/quiz/screen`), and other apps could
  have one;
- **today's plans** from Trip kit on TV Board;
- **photos from a phone** on the TV (today only TV Board's own `TV` folder slideshow);
- **the TV's own remote** (HDMI-CEC) and **quiet hours** at night.

The kiosk restarts cage and Chromium whenever its page changes. That takes seconds of black
screen and kills a film that's playing (mpv is a window in cage's session), so switching the
TV between TV Board and an app can't work that way.

## Decision

### A shell page that never reloads

- The kiosk's TV player serves **`/api/tv/screen`**, and Chromium opens only that. It holds:
  - a full-screen **frame** with the current page: TV Board (`/tv/screen?addr=…`) or an app's
    TV page (with `tv=1` added to its address, so the app knows it's on the box's TV);
  - a **photo layer** (below) and a **now-playing bar** for music (title, who started it,
    progress; films cover the screen in mpv anyway).
- It follows `GET /api/tv/state` (long-poll), which now carries the admin's TV answer too.
  Changing the page is a frame change: instant, and a film keeps playing.
- The browser restarts only for a new time zone (TV Board's clock), and never while a film,
  photos or an app is on the TV.
- Because the frame never reloads by itself, the shell fetches the framed page every 2 minutes
  and reloads the frame when it changed (an app update would otherwise leave its old page on
  the TV: found in the dev stack).

### Apps on the TV

- An app lists its TV page in `portal/apps.json`: `"tv": "screen"` (relative to its `path`;
  letters, digits, `/ _ . -` only, no `..`). Party Quiz is the first.
- `GET /api/tv-out` (admin, public) adds:
  - `app`: `null` or `{id, name, page, by: {name, avatar} | null, since}`: the app on the TV now;
  - `apps`: `[{id, name, page}]`: apps with a TV page that are installed and on the menu;
  - `quiet`: `{on, from, to, now}` (below).
- `PUT /api/tv-out/app {"app": "<id>" | null}` (header `X-AirplaneMode: 1`): **anyone on the
  hotspot** may put an app on the TV or go back to TV Board, like films (decision 0032). 404
  for an unknown, hidden or TV-less app; 409 when the TV isn't showing anything. Who did it
  comes from who's who. An app is dropped after 4 hours, or when it's hidden from the menu.
- **Back to TV Board by itself**: the app's TV page sends
  `parent.postMessage({type: "airplanemode:tv-done"}, location.origin)` when it has nothing
  left to show (Party Quiz: a while after the last game ended, or with no game at all); the
  shell then clears the app, if it is still the one in the frame.
- Phones: TV Board's phone page (`/tv/`) gets an *On the TV* section (what's on, the apps that
  can go on it, back to TV Board); Party Quiz's lobby gets *Show on the TV*.

### Today's plans on TV Board

- TV Board asks Trip kit (`TRIP_URL`, `GET /api/trip`) for its events and saved outside
  calendars (cached for a minute) and shows **today and tomorrow** next to the reservations.
  No Trip kit change is needed. Without Trip kit the section isn't there.

### Photos from a phone

- `POST /api/tv/photos {items: [{path, title?}], start?, interval?, title?}`: up to 500 of
  **Drop's files only** (`/drop/api/files/<id>`, like films), `interval` 3–60 s (default 8).
  The shell shows them itself (`<img>` from the box), not mpv. Starting photos stops a film;
  starting a film stops the photos.
- `POST /api/tv/photos/control {type}`: `next`, `prev`, `pause`, `resume`, `toggle`, `stop`.
- `/api/tv/state` carries `photos`: `null` or `{title, items, index, paused, interval, by}`.
- Drop gets *On the TV* for a photo and *Slideshow on the TV* for a folder, with a small remote
  while photos are on.

### The TV's own remote (HDMI-CEC)

- If the box has a CEC device (`/dev/cec0`), the TV player registers as a playback device
  (`cec-ctl`) and reads the remote's keys: OK = play/pause, left/right = back 10 s / forward
  30 s (photos: previous/next), up/down = volume, back/stop = stop (an app: back to TV Board).
- It turns the TV on (*image view on*) when something starts, and asks it to go to standby
  when quiet hours begin.
- Compose maps the device only when it exists: `update.sh` sets `KIOSK_CEC=/dev/cec0` if the
  box has one; otherwise `/dev/null` is mapped and CEC stays off. **Untested on the R6S**: the
  RK3588 has CEC, but whether FriendlyWrt's kernel exposes `/dev/cec0` isn't known.

### Quiet hours

- The admin panel's TV card sets them (`PUT /api/admin/tv-out {enabled, quiet: {on, from,
  to}}`, times `HH:MM` in the box's time zone, decision 0031; default off, 23:00–07:00).
- In quiet hours the screen goes dark (cage stops, CEC standby) once nothing has been on for
  10 minutes: no film, no photos, no app. Playing something wakes it: the TV player waits up
  to 20 s for the screen to come back before it starts mpv.

## Consequences

- New apps can use the TV without platform changes beyond one field in `apps.json`.
- Releases: TV Board 0.2.0 (plans, *On the TV*), Party Quiz 0.2.0 (*Show on the TV*, done
  message), Drop 0.4.0 (photos); the platform (admin, kiosk, admin panel) ships with `update.sh`.
- Tested in the dev stack with the kiosk's headless backend and a fake `cec-ctl`. **Untested on
  the R6S and a real TV**: CEC above all, then the GPU and sound as before.
