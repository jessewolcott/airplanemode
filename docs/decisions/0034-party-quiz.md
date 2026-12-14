# 0034. Party Quiz: phones as buzzers, a shared screen as the board

Date: 2026-12-13 · Status: accepted

## Context

Wayfarer (decision 0016) is trivia for one person on one phone. A group in a holiday flat or a
hotel room wants a quiz night: everyone answers at once, one screen shows the question and the
scores. The box already has the pieces: a bank of ~5,400 questions made from the Travel Guide
for Wayfarer, rooms with seats and long-poll in the `amrooms` SDK (decision 0022), and a TV that
can show any page (TV Board, the kiosk; decisions 0027, 0031).

## Decision

- **A new app, Party Quiz** (`airplanemode-quiz`, `/quiz/`), for 2 to 10 players. No model.
- **Phones are the buzzers; `/quiz/screen` is the board** (lobby with the join code, countdown,
  question, reveal, scores, podium) on a TV, a laptop or the kiosk. It finds the newest game by
  itself. The phones show the question and answers as well, so the board is optional.
- **The bank is Wayfarer's**, copied from the pinned Wayfarer image at build time
  (`COPY --from=ghcr.io/jessewolcott/airplanemode-wayfarer:0.2.2`), not a second copy in git.
  Only questions with exactly three wrong answers are used; categories with at least 30.
- **The server keeps the answer** until the reveal and times every answer with its own clock,
  so a phone can't read ahead or claim a faster time. Faster right answers score more.
- **Built on `amrooms` 0.1.1**: seats with who's who names and emoji, rejoin from another
  browser, rooms forgotten after 2 h idle. People who arrive mid-game watch and play the next.
- Games live in memory only (no volume): a restart ends a quiz night, nothing else is lost.
- No profile: it runs on the GL.iNet lite profile too (`QUIZ_MEM`, 64 MB; ~41 MB measured).

## Consequences

- A Wayfarer release that changes the bank's format needs a Party Quiz release after it; the
  Wayfarer pin in Party Quiz's `Dockerfile` is bumped by hand.
- Tested by the app's tests and with three phones and the 1080p board in headless Chromium.
  Not yet on real phones, a hotel TV or the R6S's HDMI kiosk.
