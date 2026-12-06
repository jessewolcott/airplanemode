# 0029. Known public networks: labelled in scans, auto-joined only when ticked

Date: 2026-12-05 · Status: accepted

## Context

On a trip the box meets the same public networks again and again: hotel chains, airports,
trains, planes. Until now each one had to be picked from a scan by its raw name, then joined
with Connect. Auto-join only used networks the admin had joined before. Jesse asked for a way
to make well-known networks easy to join.

The risk is the classic evil twin. Anyone can broadcast an open network called "Hilton
Honors". A box that joins every network with a familiar name would route every phone on its
hotspot through whoever set that up.

## Decision

- **A hand-curated list in the repo** (`admin/known_networks.json`, baked into the admin
  image): an id, a label ("Hilton hotels"), a kind (hotel, cafe, airport, train, plane,
  hotspot), exact names (`ssids`) and/or name starts (`prefixes`), and an optional note
  ("usually paid"). **Only open networks with a sign-in page** are listed. It starts short,
  with names we're fairly sure of, and is **not yet checked in the field**: fix or remove an
  entry when a real network differs.
- **Scans label and sort them.** `POST /api/admin/scan` adds `known: {id, name, kind, note,
  open}` to matching networks and puts the open ones first. A network whose name matches but
  has a password gets the label with "has a password, so it isn't the public network" and is
  treated like any other network.
- **One tap joins a known open network**: a *Join* button in the scan row does the same as
  Connect (so the network is saved like any manual join).
- **Auto-join is off per entry until the admin ticks it** (*Known public networks* in the
  admin panel, `PUT /api/admin/known/{id} {autojoin}`, kept as `known_autojoin` in the
  admin's settings file). The supervisor uses a ticked entry only when:
  - no saved network is in range (a saved network always wins, even a weaker one),
  - the network is open right now (a password network is joined only once it's saved),
  - and it isn't being skipped after failed joins (the same rule as saved networks).
  An auto-joined known network is not added to the saved list.
- **The panel says why it's opt-in**: anyone can broadcast these names, so tick only the ones
  you'll use, and turn on the home VPN while on one.

## Consequences

- The list goes stale as chains rename networks. It's a JSON file with a test (unique ids,
  valid names, known kinds), so fixing it is a one-line change and a new admin image.
- The box still needs a person for the sign-in page; auto-join only gets it as far as the
  "Sign-in needed" state the landing page already handles.
- Prefix entries (`Marriott_`) also match staff or conference networks of the same chain.
  Those usually have a password, and a password network is never auto-joined.
- **Untested on hardware** and against real networks: checked by the admin tests (labels,
  order, opt-in, open-only, saved first) and in the dev stack at phone size.
