# App ideas

Apps that would fit on the box, roughly in the order they'd be worth building. Each one
would be its own `airplanemode-<id>` repo following [the app contract](app-contract.md):
offline at runtime, usable without the model, small in memory.

**Size** is a rough build effort. **Storage** is what it adds to the box (the R6S has
32 GB of eMMC; GL.iNet boxes have whatever USB/SD card is plugged in).

## Shipped

| App | What it does | Model |
|---|---|---|
| [The Dark Light](https://github.com/jessewolcott/airplanemode-darklight) | Text adventures narrated by the on-board model | optional |
| [Drop](https://github.com/jessewolcott/airplanemode-drop) | Pass files and notes between every device on the hotspot; keep movies for the flight | no |
| [Travel Guide](https://github.com/jessewolcott/airplanemode-guide) | All of Wikivoyage offline, plus "ask the guide" | optional |
| [Cinema](https://github.com/jessewolcott/airplanemode-cinema) | Plays the films, shows and music on Drop, shelved by folder, resuming per device | no |
| [QuickShot](https://github.com/jessewolcott/airplanemode-quickshot) | An endless swipe feed of the clips in Drop's QuickShot folder, with shared likes and comments | no |
| [TV Board](https://github.com/jessewolcott/airplanemode-tv) | A screen for the room: who's home, notes and reservations from phones, a slideshow of Drop's TV folder | no |
| [Doom](https://github.com/jessewolcott/airplanemode-doom) | PrBoom+ in the browser with touch controls: Freedoom, the Layover airport episode, your own WADs from Drop | no |
| [Gate Change](https://github.com/jessewolcott/airplanemode-gatechange) | Colour-and-number card game for 2–8: tables on the hotspot, bots for empty seats | no |
| [Passport](https://github.com/jessewolcott/airplanemode-passport) | Travel deck-building card game for 2–4: tables on the hotspot, bots for empty seats | no |
| [Wayfarer](https://github.com/jessewolcott/airplanemode-wayfarer) | Solo travel trivia from a question bank built from the Travel Guide's Wikivoyage | no |
| [The Couch](https://github.com/jessewolcott/airplanemode-couch) | Therapist simulator: six therapists (Empath, Pragmatist, Stoic, Ho Chi Minh's ethics, playful Nihilist and Narcissist), voiced by the model, with an offline fallback | optional |

## Planned (agreed 2026-11-22)

In build order. Who's who and the Rooms SDK come first because the others lean on them.

| Item | What it is | Notes | Model | Size |
|---|---|---|---|---|
| ~~**Who's who**~~ (platform) | **Done** (decision 0021): name + emoji per device on the landing page, `GET /api/me` for apps | Not yet used by any app; the Rooms SDK is the first | no | small |
| ~~**Rooms SDK**~~ (platform) | **Done** (decision 0022): `amrooms` in `sdk/rooms`, installed from a pinned tag's tarball; Gate Change and Passport use it, with who's who names | Dark Light's party mode still has its own rooms | no | medium |
| ~~**Sync Watch**~~ (in Cinema) | **Done** (decision 0023): watch parties, anyone plays/pauses/skips, phones in step by nudging `playbackRate` | 4–6 streams of one file is the load to test on the R6S | no | small–medium |
| ~~**Lost & found**~~ (platform) | **Done** (decision 0025): "last seen 14:32" in the admin panel for every device that left the hotspot, with who's who names, kept 14 days | From the hotspots' Wi-Fi station lists (`iwinfo assoclist`). Admin only (location data about people) | no | small |
| ~~**First aid & emergency**~~ | **Done** (decision 0030): 15 hand-checked countries (numbers, US and British embassies, phrases), WikiMed's short edition, the country from the phone's time zone and the box's public IP | US embassy details for 8 countries still to copy by hand; phrases need a native speaker; more countries | no | small–medium |
| ~~**TV mode on the box's HDMI**~~ (platform) | **Done** (decision 0031): a TV plugged into the R6S shows TV Board full screen (kiosk container: cage + Chromium, `/dev/dri` only, not privileged), the clock in the time zone the phones report | **Untested on the R6S** (FriendlyWrt's `/dev/dri`, the GPU). ~880 MB image. Since decision 0036: apps' boards on the TV (Party Quiz first), photos from Drop, today's plans, quiet hours, the TV's remote over HDMI-CEC. Later: Sync Watch, Dark Light party and card-game boards | no | medium |
| ~~**Jellyfin on the hotel TV**~~ (platform + Cinema) | **Done** (decision 0032): a TV player in the kiosk (mpv over TV Board); the box is a Jellyfin cast target ("Play on", signed in as a user, token only); Cinema's *On the TV* and a *Now on the TV* remote on every phone | **Untested on the R6S**: HDMI sound, GPU output, hardware decoding; Jellyfin through the home VPN. Later: Jellyfin's library inside Cinema, downloads to Drop for the flight, Sync Watch and Party quiz boards on the TV | no | medium |

## Next up

| App | What it does | Why it fits | Model | Size | Storage |
|---|---|---|---|---|---|
| **Offline maps** | Pan and search a map of the trip's region; pin the hotel, share pins with the group | Maps are the first thing that breaks without data. Protomaps `.pmtiles` extracts (one file per region) plus MapLibre, all served locally | no | medium | 50 MB–2 GB per region |
| **Phrasebook & translator** | Translate typed text between common languages, plus a phrasebook per country | Real offline translation models (Bergamot / Argos, ~20–40 MB per language pair) run fine on the R6S's CPU. The shared model is too small to translate well, so it would only suggest phrases | optional | medium | ~30 MB per language pair |
| **Library** | Books from Project Gutenberg, plus Wikipedia subsets (medicine, history) | The Travel Guide already reads any Kiwix ZIM; this is mostly picking files and a reader view | no | small | 100 MB–10 GB |
| ~~**Trip kit**~~ | **Done** (decision 0035, `airplanemode-tripkit`, `/trip/`): the group's calendar with `calendar.ics`, outside calendars (Google, iCloud, Outlook links, admin only) fetched while online and kept for offline use, packing lists, expenses with settle-up | No model (yet): typing "Dinner 84 EUR, split 4" could be a later step. Not tested from iOS/Android calendar apps | no | medium | tiny |
| ~~**Party quiz**~~ | **Done** (decision 0034, `airplanemode-quiz`, `/quiz/`): phones as buzzers, `/quiz/screen` as the board, Wayfarer's ~5,400 questions, server-side timing, on the rooms SDK | Later: model-made questions about the destination; the board on the HDMI kiosk | no | medium | small |

## Later, or with care

| App | What it does | Watch out for |
|---|---|---|
| **Photo backup** | Phones back up the day's photos to the box over the hotspot | Storage and flash wear; needs a clear "copy them off when home" story |
| **Ask anything** | A plain chat with the on-board model | Easy to build, but a 2B model is confidently wrong; the Travel Guide's grounded answers are the better pattern |
| **Group chat / walkie-talkie** | Messages and push-to-talk between phones on the hotspot | Only useful when the group is in range of one box, e.g. a campsite or a ship cabin |
| **Currency & time zones** | Converter with rates saved while online, world clock, jet-lag planner | Rates go stale; show their date clearly |
| **News & podcasts to go** | Fetch chosen feeds while online, read and listen offline | Needs the "while online" sync step, like `scripts/update.sh` |
| **Kids' corner** | Simple games and stories, locked to a kids' hotspot | Pairs with the admin panel's device pause and a second hotspot |

## Platform features that would help apps

- **Per-app "while online" sync hook**, so apps like Maps, Library and News can download
  content during `scripts/update.sh` instead of each inventing its own downloader (the
  Travel Guide's `/health` + download progress is the pattern to generalise).
- **Shared storage quota** shown in the admin panel, since Drop, Cinema, Maps and Library
  all compete for the same flash.
- **Who's who** and the **Rooms SDK**: now planned, see above.
