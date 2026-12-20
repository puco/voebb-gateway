# Changelog

All notable changes to voebb-gateway. Versions follow [Semantic Versioning](https://semver.org/);
while the version is below 1.0, a minor release may change behaviour. Each release is a git tag
`vX.Y.Z` and publishes the container image `ghcr.io/puco/voebb-gateway:X.Y.Z` (and `:latest`),
see [docs/RELEASING.md](docs/RELEASING.md).

## [Unreleased]

### Where to fetch it, and when

When a title is only at other libraries, the item page's **Ways to get it** now says how far
each library is, whether it is open now and its hours today, and puts those libraries on a
map. Games, Tonies and other special items only go over the service desk, so for them the
desk hours lead ("No service now - next Mon 13:00") and a library that is open without staff
is flagged instead of sending you there for nothing. The section opens by itself when none of
the reader's libraries has a copy. The item API gains `needs_service`, `places` and `home`.

## [0.4.0] - 2026-12-20

### The new app

0.4.0 replaces the household's web app. **`/` now opens a new app at `/app`** that does
everything the old pages did, on the phone and on a big screen: a sidebar with a "/" palette
on the desktop, a tab bar and rows to swipe on the phone (right into the bag, left to renew).
Longer VÖBB work such as refreshing every card, checking renewals or the wishlist, rescanning
games or placing an order now runs as a job you can watch, leave and come back to: it
survives a reload, and the person's click always goes before the background checks. The old
pages stay at `/web` for now.

**Series and games get followed, not just listed.** A reader can follow a series and is told
when the next volume is on the shelf of their libraries, or when a new one appears, using only
the series data in the VÖBB and DNB records. A short watch list does the same for the few console and board
games the household is after. Home Assistant gets sensors for both, and alerts go to the
phone of the person they are for. After a library visit, the **return check** makes sure the
return machine really booked every book.

### Added

- Home Assistant package: sensors for followed series and watched games, a return-check command, alerts routed to each person's phone with "Open in VÖBB" and "Check again" buttons.
- Readers can follow a series through MCP and REST, with edition language, reading progress, in-order watch windows, and pickup runs. The poller reports shelf availability and newly discovered DNB volumes. Subscriptions are stored in schema v10.
- Visit return check reconciles the return bag or branch loan list and follows up after the branch next opens.
- Visit Find data includes the catalogue location, shelf mark, last check, and possible recent returns. A shelf miss checks the record and looks for another branch.
- Games watch list for console and board games, with checked shelf marks, due dates and per-reader availability alerts.
- Series: "Wish all unread volumes" puts every volume the reader has not read, borrowed or wished yet on their wishlist in one click, in reading order. Volumes not checked in VÖBB yet are looked up in the background, at most 20 per click ("Wish the next 20 unread volumes").
- Wishlist: wishes of a series stay together in volume order, where the first of them was added, so the next volume to read comes first. A wish shows its series and number ("Woodwalkers · vol. 5") and links to the Series page.
- Search and book pages: a volume shows its own title with "Woodwalkers · vol. 5" under it, linking to the series; a series' own record ("Mehrteiliges Werk") gets "All volumes" instead of a wish button.
- MCP: `wishlist_add` takes `series` and `series_number`; `series_overview` returns each volume's series.
- Returned books: when the gateway reads a card and books have disappeared from it, the library has registered them as returned. Home Assistant and ntfy now get one `loans_returned` notice per card read, with the titles and whose card it is, so nobody has to check whether the return machine really booked them.
- Games: the index remembers how many titles VÖBB itself lists for each library. When a library has more games than the scan reads (`VOEBB_GAME_MAX_PAGES`), Claude and Home Assistant now see that the list is incomplete ("VÖBB lists 2131, index has 220") instead of taking it as everything.
- The new web app at `/app`: every page of the old one (Loans, Renew, Visit, Order, Search, item and book pages, Discover, Wishlist, Series, Games, Reading, Household, Cards, Libraries, Status) on phones and big screens. Desktop has the sidebar with a "/" palette to search or jump to a page, list and card views and the old filters; phones get a tab bar, rows that swipe right into the bag or left to renew, and pull to refresh. Without a connection it shows the last data it loaded. VÖBB work such as refreshing cards, checking renewals or the wishlist, rescans and orders runs as jobs that survive a reload. The order page shows what was already ordered today. The old web app stays at `/web` for now.
- Demo (`scripts/demo.py`): `--allow-order` lets the order button place fake orders; games rescans work offline. `scripts/touch_check.py` drives real touch swipes on a phone-sized screen against the demo.
- A JSON API with a live event stream for the new web app (docs/SPA_API.md). Refreshing all cards, "Check now" on the Visit and Wishlist pages and renewals through it are tracked as jobs that survive a reload; one runs at a time, in the order they were asked for.

### Changed
- `/` opens the new app at `/app` instead of `/web`; the old pages stay at `/web`. A phone that installed the old app keeps opening `/web` until the app is installed again from `/app`.
- VÖBB item details include the catalogue's series statements, audience and language labels.
- Series: a continuation such as "Woodwalkers - die Rückkehr", numbered from 1 again, is shown as its own group after the main series instead of being mixed into it, and a volume no longer shows up twice when one record repeats the series name in its title. Volume numbers missing from the metadata are taken from VÖBB's titles.
- A click no longer waits behind the background checks: when both wait for the next request to VÖBB, the person's request goes first. The pause between requests and the daily budget stay as they were.

### Fixed
- Series follows require catalogue or metadata evidence of membership. Numbered continuations retain their own order, and unnumbered and on-loan volumes stay out of shelf polling and alerts. The series poll has a daily request cap, caches catalogue misses and backs off after metadata failures.
- Return checks can reuse recent card reads and report loan-count warnings. Unverified loans get up to three scheduled attempts, cancelled follow-ups stay cancelled, and manual checks use their own bag snapshot.
- Shelf miss reports validate the branch, share the item refresh guard, and can be retried after a failed fetch. REST series follows and unfollows default to dry runs.
- Wishes added from Home Assistant (`POST /api/v1/wishlist`) without a list of libraries alerted when a copy was on the shelf anywhere in Berlin. They now alert for the person's own libraries, like wishes added in the web app or by Claude; an empty list still means any library.

## [0.3.1] - 2026-12-15

### The steady visit

A fix release for two things that got in the way right after 0.3.0. **Visit stays still**:
ticking a loan into the bag, "stays home" and renewing no longer make the page flash, on the
phone or on a big screen. **Status opens again**: the page failed with an error as soon as the
gateway had talked to VÖBB, which with polling on is always.

### Fixed
- Visit: ticking a loan into the bag, "stays home", "return it after all", "Renew all" and "Empty the bag" no longer make the page blink. The page's entrance fade played again when a row finished moving, and for every panel updated in place; on phones the dark backdrop behind an open sheet faded in again. Long lists also no longer stretch the header while they shrink.
- Status: the page failed with an internal server error once the gateway had asked VÖBB anything since its start (the time of the last request). Times on the Status, Wishlist and other pages are now always Berlin time; the container runs on UTC and showed them an hour early.

## [0.3.0] - 2026-12-13

### The visit release

0.2.0 made the app look like paper. 0.3.0 makes it work where it is used most: in the
library, phone in one hand, bag on the other shoulder. **Visit** shows the bag and the "stays
home" pile as badges on top that open as bottom sheets, newest first, so nothing needs
scrolling to the end. Ticking, "stays home", renewing and emptying the bag update in place
instead of reloading the page, ticks made without signal are sent again by themselves, and a
thin loading bar shows that a slow tap is on its way.

**Finding things got more direct.** Search loads the next 22 hits when asked and can show
only what is on the shelf at your own libraries. The wishlist's "Check now" asks VÖBB about
the wishes with live progress and says so when the day's budget runs short. Discover puts an
author's own books first. **Covers**: console games get their box art from IGDB (optional),
loan cards have a real design, and books without a cover get a cloth jacket with the title
instead of an empty box.

**Underneath**, orders got safer before the first real one: the household's daily limit is
reserved before submitting, an uncertain outcome is recorded and shown as one, and the
account counters confirm an order of any kind. Every redirect from voebb.de takes its own
slot in the traffic budget. The image is about 25 MB smaller, and Status shows uptime and how
fast voebb.de answers.

### Added
- Search: "Show more results" at the end of the list loads the next 22 hits (usually 2 VÖBB requests; pages already loaded are free and survive a reload).
- Search: an "At my libraries" chip shows only titles on the shelf at your preferred libraries, and says how many hits were checked and which libraries were not.
- Wishlist: "Check now" asks VÖBB about the wishes shown (per reader), oldest checks first, with live progress ("Checking 3 of 8…") and a result like "2 newly on the shelf". When the day's budget runs short it says so instead of failing.
- **Game covers**: console games show their box art from IGDB on the games page, in loans and on the wishlist. Optional: set `VOEBB_IGDB_CLIENT_ID` / `VOEBB_IGDB_CLIENT_SECRET` from a free Twitch app (docs/COVERS.md); without them games keep their platform tiles. Matched carefully (same platform, same title - no cover rather than a wrong one) and stored on the gateway, so family devices never contact IGDB.
- Renew loans: a "Select all" checkbox (half-ticked when only some are chosen); "Renew selected" is disabled while nothing is ticked.
- Wishlist: every wish shows when it was last checked, on phones and in the cards view too.
- Reading: each read book shows when it was read (day, month or year), the list is sorted by it, and the date can be set or changed inline.
- Status: how long the gateway has been running and how fast voebb.de answers (median and p95 of recent requests); also in `/api/v1/status` (`uptime_seconds`, `latency_ms`).
- Games: lent games show when they are due back ("lent until 18.12.") where VÖBB's item page is already cached, at no extra cost.

### Changed
- Loans → Cards follows a real design now (DESIGN.pen "Loans · Cards"): due date and media or console in the cover's corners, whose card at the bottom, a round read tick; titles without a cover get a plain cloth jacket with the title, games the console's colour. On phones three cards per row with "Ben · in 3 days" under the title. VÖBB's "[Musikinstrument]"-style suffixes are left out.
- A thin loading bar on top while the next page or an update is on its way - the app opened from the home screen has no browser progress indicator, so a slow tap no longer looks stuck.
- Visit on the phone: the bag and "stays home" are badges on top ("3/11 in the bag", "2 stay home") that open the list as a bottom sheet, newest first - no more scrolling to the end. Library notes and the service-desk notices are one line each (tap to read). The header shows the opening state and today's hours on one line under the name.
- Visit → Return: "stays home", "return it after all", "Renew all" and "Empty the bag" update the panel in place (htmx) with the row sliding to its new place, instead of reloading the page. Renew results appear as a message on top.
- Error page: "Try again" reloads the page, or after a failed form goes back to the form's page; VÖBB outages, a paused breaker or a used-up budget say when live lookups resume.
- Container image about 25 MB smaller: plain uvicorn (no uvloop/httptools/watchfiles - nothing to gain at one request every few seconds), no bundled test suites, stripped C extensions. Same memory use (~110 MiB).

### Fixed
- Orders of any kind (not only from closed stacks) count as placed when the account shows one more order or reservation than just before; until now a normal order always came back as "check your account".
- Renewing on the Visit page no longer blocks bag ticks for that library while VÖBB answers; a second renew click still waits and finds the loans already renewed.
- Dark mode: due-date chips on loan cards, the "sent" banner and the finished bag badge use dark text on the light status colours (white was hard to read).
- Loan cards show the library again, after the due date (and in the due chip's tooltip).
- Visit: ticking a loan into the bag no longer flashes the "waiting to be sent" banner and chip (the page jumped on every tap). Only ticks that really could not be sent count as waiting, and they are retried on their own instead of waiting for the next tap.
- Discover follows its design again: one line for author and year, Check VÖBB and the wish button in one row, cloth jackets with the title instead of empty boxes, compact rows on phones. The Followed authors note no longer shows as a stray bubble (a Visit style leaked in), and missing covers no longer lay a grey placeholder over the jacket.
- Discover lists the books that match first: a search for an author's name starts with their own books instead of the newest titles that merely mention the name.
- Orders keep the selected pickup site and share an atomic household limit. Uncertain submissions are recorded and shown separately from confirmed orders. Household renewals validate the selection and report each card's result.
- Visit saves concurrent bag changes and keeps the selected tab during partial updates. Offline replay reports refused changes, and slow first-time visits wait for the requested page.
- Each upstream redirect counts against the traffic budget and observes the configured request gap. Notifications support Unicode titles, and cover updates reuse successful account polls.
- Wishlist checks preserve the last known availability during an outage. Invalid ISBNs stop blocking the check rotation, and cache cleanup keeps entries that are still fresh.

## [0.2.0] - 2026-12-13

### The paper release

0.1.0 did everything a household needs, but looked like an admin panel: a busy top bar with
eleven links, blue buttons, tables. 0.2.0 redraws the whole web app as something you would
keep on the kitchen table: **paper and ink**. Lists sit on torn-edge sheets of paper with a
faint grain, statuses are rubber stamps in Oswald, tilted a little differently for every book
(IN THE BAG, CAN'T RENEW, ON THE SHELF, READ BY BEN), shelf marks look like the label on a
spine. The design was drawn first (docs/DESIGN.pen, with a binding style guide) and then
built page by page, in light and dark.

**On a phone it now feels like an app.** A bottom tab bar (Loans, Visit, Wishlist, Search,
More), a More sheet you swipe down to close, rows that use the whole width, 44 px tap
targets, and page transitions like a native app: detail pages slide in from the right and
back out again, tabs cross-fade. Main places start loading the moment your finger touches
them. **On a desktop** a collapsible rail replaces the top bar, and `/` (or Ctrl+K) opens a
palette to jump to any page or search the catalogue from anywhere.

What else changed, area by area:

- **Loans** are grouped into Overdue / This week / Later, with chips per card and for
  "overdue", "this week" and "in the bag". Renewing redirects after the post, so a reload
  never renews twice. Games show their console (SWITCH, PS5) on the cover and never offer
  "read".
- **Visit** (was Trip) starts with a chooser of libraries showing what you would return, find
  and pick up there. Return packs the bag with stamps and a meter, Find lists wishes on the
  shelf, in the Magazin (order sheet right there) and lent, Pick up shows the pickup code per
  card.
- **Find**: one big search box, format chips, dense result rows with availability dots, a
  heart that adds to the wishlist without reloading, an item page with "Plan a visit", book
  pages with all editions, Discover, and series with READ / ON LOAN / NEXT stamps.
- **Wishlist** is grouped by reader with status stamps and filter chips; **Games** get
  platform tiles and every copy; **Reading** shows what each reader read and a new
  **"Borrowed before"** strip of covers from the loan history.
- **Household, Libraries, Status**: reader sheets with inline editing; the library map is now
  paper too (OpenStreetMap tiles printed onto the grain, pins in the app's colours); Status
  shows the request budget as a ring, a 14-day chart and the breaker's real settings. The
  page footer moved to Status.
- **New app icon**: books on a shelf with an amber bookmark, for the browser tab and the home
  screen.

**For Claude (MCP)**: read marks can carry the date a book was read (`mark_read(read_on=…)`),
and `mark_read_bulk` saves up to 200 at once - made for photographing a child's paper reading
log (Leseausweis): Claude transcribes it, shows what it understood (new, date added, already
marked), and saves after you confirm.

### Added
- Paper design system (`static/css/app.css`): tokens for light and dark, grain, deckled sheets,
  stamps, chips, segmented controls; area styles in `static/css/<area>.css`.
- Collapsible desktop rail, phone tab bar with a swipe-down More sheet, `/` search palette,
  dark-mode switch (remembered per device).
- Typed cross-document page transitions (push / back / tab), reduced motion respected.
- Self-hosted fonts (Noto Sans, Oswald, JetBrains Mono), a Lucide icon sprite, htmx for partial
  updates (wishlist heart, order sheet), jinja2-fragments.
- "Borrowed before" on the Reading page; console badges on game covers.
- MCP: `read_on` on `mark_read`, new `mark_read_bulk`; `reading_history` returns `read_on`.
- Playwright checks of every main page on phone and desktop, light and dark (`pytest -m ui`).
- Release process: CHANGELOG, version tags, GitHub releases (docs/RELEASING.md).

### Changed
- Pushing to `main` no longer publishes `:latest`; only a version tag does (`:X.Y.Z`, `:X.Y`,
  `:latest`). `main` still publishes `:main` and `:sha-<commit>` for testing.
- Trip is called Visit; In the library merged into Visit's Pick up tab.
- Returned games are never asked "who read it?".
- Static files are cache-busted by content; the service worker cache moved to v2.

### Removed
- The site footer on every page (now on Status).

## [0.1.0] - 2026-12-12

First version running in the homelab: several cards, loans and renewals, catalogue search and
item pages, wishlist with availability alerts, trip planning with the bag, pickup planner,
Magazin orders, discovery and series, games index, PWA with offline mode, MCP server for
Claude and REST API for Home Assistant, all behind one polite throttle.

[Unreleased]: https://github.com/puco/voebb-gateway/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/puco/voebb-gateway/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/puco/voebb-gateway/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/puco/voebb-gateway/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/puco/voebb-gateway/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/puco/voebb-gateway/releases/tag/v0.1.0
