# 0035. Trip kit: the group's plans, packing and money, and outside calendars kept offline

Date: 2026-12-13 · Status: accepted

## Context

A group travelling together keeps its plans in a family calendar (Google, iCloud, Outlook), its
packing in someone's notes and its shared costs on paper. On the plane or abroad without data,
none of that is reachable. Jesse asked for a trip kit "with the ability to hang onto a shared
calendar".

## Decision

- **A new app, Trip kit** (`airplanemode-tripkit`, service `trip`, `/trip/`). No model.
- **Calendar**: plans with a day, time, time zone, place, notes and who's going. Anyone adds;
  the poster or the admin changes or removes. Times show in the phone's time zone. The trip's
  own events are exported as `calendar.ics` for phone calendar apps.
- **Outside calendars**: the admin pastes up to five `.ics` / `webcal://` links (Google's secret
  address, iCloud public calendars, Outlook's published ICS). The box fetches them while online,
  every 30 minutes, and **keeps the last good copy** for offline use. Everyone sees the events
  read-only, marked with the calendar's name and when it was saved; **only the admin sees the
  links** (they are secrets: anyone with Google's secret address can read that calendar).
- Fetching is careful: 4 MB cap, timeouts, the answer must be a calendar (a hotel's sign-in page
  is refused, and the last good copy stays), and only the trip's dates are parsed so a calendar
  with years of history fits in 128 MB.
- **Packing**: a shared list (anyone ticks) and a private one per person. **Money**: expenses in
  any currency, equal splits, and a settle-up per currency (or in one currency at typed rates).
- Who's who names (decision 0021) and the admin come from the admin service (`ADMIN_URL`).
- The container uses **`dns: LAN_IP`** like admin, because Docker's public-DNS fallback is
  blocked by hotels. Data in the `trip-data` volume. Runs on the lite profile too
  (`TRIP_MEM`, 128 MB).

## Consequences

- The box reaches the internet for calendars only when the admin adds a link; nothing else in
  the app goes online.
- Two-way sync with outside calendars is out of scope: they are read-only copies.
- Tested by the app's tests, real fetches of a public Google calendar, and at phone and desktop
  size in the dev stack. Not yet: subscribing to `calendar.ics` from iOS or Android, fetching
  through a hotel network, or the R6S.
