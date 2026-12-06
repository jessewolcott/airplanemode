# 0030. First aid: hand-checked emergency data, and guessing the country from the time zone and the IP

Date: 2026-12-06 · Status: accepted

## Context

The plan agreed on 2026-11-22 (`docs/app-ideas.md`) put "First aid & emergency" next: WikiMed
offline, plus a page per country with emergency numbers, embassies and "I need a doctor" in the
local language. Two questions decided how it's built.

**Where does the content come from?** The box has a language model, but a wrong emergency number
or a made-up first-aid step can hurt someone. Small models are confidently wrong.

**Which country is the traveller in?** The box doesn't know where it is. Jesse asked to guess
from the IP as well. Each clue fails somewhere:

- **The public IP** says where the uplink exits. That's wrong through the home VPN (it's home),
  on in-flight Wi-Fi (usually the US), on some hotel and cruise networks (another country), and
  there's no answer at all before the box has been online.
- **The phone's time zone** is set by the cell network when the phone lands, so it moves with
  the traveller, and the browser reports it without the internet. But some zones (UTC, a
  manually set zone) name no country.

## Decision

- **A new app, First aid** (`airplanemode-firstaid`, `/firstaid/`), with **no model, on purpose**.
- **Hand-checked data in the app's repo** (`data/countries.json`), starting with 15 countries:
  US, Canada, Mexico, UK, Ireland, France, Germany, Italy, Spain, Portugal, Netherlands, Japan,
  Vietnam, Thailand, Australia.
  - For each: emergency numbers (big call buttons for the main ones), warnings (Vietnam's lines
    answer in Vietnamese only), and the US and British embassies.
  - Each value comes from an official page: GOV.UK travel advice, the embassies' own sites,
    NHS, FCC, and the Dutch, Queensland and Australian services. Each country lists its sources
    and the date they were read (`checked`).
  - Anything not confirmed is left empty and listed as *not checked yet*, and the page shows
    that. **Nothing is filled from memory.**
  - A country without a checked page shows no numbers: a wrong number is worse than none.
    EU countries get 112, which EU law guarantees.
- **Phrases to show someone**: seven sentences in nine languages, full screen at a tap, with a
  pronunciation for Japanese and Thai. They're machine-translated and say so until a native
  speaker checks them.
- **WikiMed** (Kiwix `wikipedia_en_medicine_mini`, introductions only, ~175 MB) downloads in
  the background, read with the Travel Guide's sanitizing ZIM reader. There are links to 18
  first-aid topics. The nopic edition (~1 GB, whole articles) is one `ZIM_URL` away.
  `update.sh` waits for it like it waits for the Guide.
- **The country guess combines both clues**:
  - **The IP side is the platform's**, because only the admin service knows when the box is
    online. While there's an uplink, its supervisor fetches `https://1.1.1.1/cdn-cgi/trace`
    (Cloudflare: plain text, no key, no database to ship) and keeps the `loc=` country with
    the time. It checks every 30 minutes, and at once when the uplink comes back (a new country
    after a flight). It never checks while a full-tunnel home VPN is on, and keeps the last
    answer. `GET /api/where` is public: `{enabled, country, age_s, vpn}`.
  - **The admin can turn the lookup off** (*Apps on the menu* → *Guess the country from the
    internet connection*, `PUT /api/admin/where`). Off also forgets the answer. The request
    only tells Cloudflare the box's public IP, which every website sees.
  - **The app weighs the two clues**:
    - if they agree, it shows that country;
    - if they disagree, **the time zone wins** and the IP's country is offered as one tap
      (*I'm in Portugal*);
    - with no time-zone country, it uses the IP, and calls it out if the answer is older
      than 12 hours.
  - **The page always says why** ("From your phone's time zone (Asia/Tokyo). The box's internet
    connection says Portugal: …"). A country picked by hand is kept on that phone.
- The time-zone table is generated from the IANA tz database (`tools/build_zones.py`). It
  includes old names browsers still report (Asia/Saigon).

## Consequences

- **The data has to be kept up to date by hand.** Re-check a country when its sources change.
  The test enforces sources, dates and the *not checked yet* list, not the facts themselves.
- **US embassy details are still missing for 8 of the 15 countries.** The embassy sites and
  travel.state.gov refused automated requests when the data was collected, so those fields are
  empty. Copy them from each embassy's Contact page by hand. GOV.UK's embassy pages no longer
  list phone numbers, so most British embassies show an address, the FCDO's 24-hour line
  (+44 20 7008 5000) and a link.
- The admin service makes one new outside request while online. The Locator never touches the
  router: no new ubus calls, no ACL change.
- **Untested**:
  - on the R6S (~65 MB of memory measured on a PC; limit 128 MB);
  - with real phones abroad: does the time zone change on landing, as expected?
  - behind real hotel sign-in pages (the trace request should fail there and retry in 5 minutes).
