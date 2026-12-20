# Web app (household dashboard)

**Since 0.4.0 `https://<your-host>/` opens the new app at `/app/`** (React, built into the
image; source in `frontend/`, its JSON API in [SPA_API.md](SPA_API.md)). It has every page of
the app described below, on phones (tab bar, swipe rows) and big screens (sidebar, "/"
palette), and can be installed on a phone's home screen from `/app/`. It uses the same
login: the session cookie of `/web`, so nothing changes in Pocket ID. The old server-rendered
pages below stay at `/web/` for now; a phone that installed them keeps opening `/web/` until
the app is installed again from `/app/`.

## The server-rendered app at /web

`https://<your-host>/web/` (English / Deutsch / Slovenčina, works on phones) - loans of every card with cover thumbnails ([COVERS.md](COVERS.md)), renewals (check first, then confirm),
catalogue search with per-branch availability and pickup plan, **Discover** (book search in
DNB / Open Library with a per-book "Check VÖBB", similar books, followed authors), **Series**,
wishlists, **Visit** (one library visit: return, find, pick up), **Libraries** (hours
and map), cards, gateway status.
Server-rendered (Jinja2, no JavaScript build), served by the same container as `/mcp` and
`/api`. Code: `src/gateway/web.py`, templates in `src/gateway/templates/`.

## Login: OIDC with Pocket ID

Claude (MCP) and Home Assistant (REST) keep using the bearer token; only `/web/...` uses
OIDC + a session cookie. Anyone in the allowed group sees and manages **all** cards
(household model, like the shared token).

### In Pocket ID

1. *OIDC Clients → Add*: name `VÖBB`, callback URL `https://<your-host>/web/auth/callback`,
   PKCE on. Confidential client (keep the secret) or public client (no secret, PKCE only).
2. *User Groups*: create `voebb`, add the family members. Optionally restrict the client to
   that group too (*Allowed user groups*) - the gateway checks the `groups` claim anyway.

### In the gateway's `.env`

```env
VOEBB_OIDC_ISSUER=https://id.example.org        # Pocket ID's APP_URL
VOEBB_OIDC_CLIENT_ID=...
VOEBB_OIDC_CLIENT_SECRET=...                    # empty for a public client
VOEBB_OIDC_ALLOWED_GROUP=voebb                  # "" = anyone who can log in
VOEBB_WEB_PUBLIC_URL=https://voebb.example.org  # builds the callback URL
VOEBB_WEB_SESSION_SECRET=...                    # openssl rand -hex 32
VOEBB_WEB_SESSION_HOURS=168
```

The web app is on when issuer + client id are set; the gateway refuses to start if the public
URL or a session secret (>= 32 chars) is missing. The container must reach the issuer URL
itself (discovery, token exchange) - not only the browser.

## Security

- Authorization code flow + PKCE (S256), state and nonce checked by Authlib.
- Session: signed cookie `voebb_web`, path `/web`, HttpOnly, SameSite=Lax, Secure on https,
  expires after `VOEBB_WEB_SESSION_HOURS`. Holds name, email, groups and a CSRF token -
  no OIDC tokens, no VÖBB data. The session is renewed on login (no fixation).
- Every POST carries the CSRF token. `next=` after login only accepts local `/web` paths.
- A web session never opens `/api` or `/mcp` - those stay bearer-only.
- Writes keep the safety rules: renewals are checked with VÖBB first and confirmed per loan;
  `VOEBB_ALLOW_RENEW` (per card) is respected; ordering is not offered yet (ROADMAP M4).
- Logging out clears the gateway session; the Pocket ID session stays (single sign-on).

## Loans

One list for the whole household (each loan tagged with its card). "Check renewals" asks
VÖBB for one card (the filtered one, else the first); the renew page switches between cards.
Card details (validity, counters, pickup code, the renew/order switches, refresh, renew check)
are on the **Cards** page (`/web/cards`); Loans only shows a one-line alert when a card expired
or could not be loaded.

- **Sort:** due date (default; then the list is grouped Overdue / This week / Later), title,
  author - remembered for the browser session.
- **Filter:** chips for the card and for "overdue", "this week" (7 days) and "in the bag"
  (`card`, `due=overdue|week|bag`), selects for branch and media type (`branch`, `media`).
- **Status stamps:** In the bag / Stays home (link to the trip), Can't renew, Read before
  (someone in the household borrowed or marked it; never for games), else "renewed n×".
- **Views:** compact list or cards - covers with a due-date badge (red overdue, orange within
  3 days) and a console badge on games (`platform_of`). Phones show two cards per row.
  `/web/?view=list|cards`, remembered. Games have no ✓ Read button.

**Renewing:** `POST /web/renew/check` asks VÖBB (dry run) and lists every loan with VÖBB's
answer; ticked ones are renewed with `POST /web/renew`, which stores the outcome (cache key
`renewed:<card>`, 1 hour) and redirects to `GET /web/renew?account=<card>`: renewed (old and new
due date) and "Pack these" (with VÖBB's reason), plus "Next card". A reload never renews again.

## Your libraries vs. the rest of VÖBB

"Available" is split by the person's preferred branches (`VOEBB_PREFERRED_BRANCHES` or the
per-card override, same matching as the pickup planner):

- ★ green "On the shelf at your libraries: …" (other branches listed muted as "Also at")
- orange "Only at other VÖBB libraries: …"
- without preferred branches: neutral "On the shelf at: …"

Item page and wishlist use data they already have. The book page opens the item pages of up to
2 available matches (2 requests each, cached 30 min). Search results only use item pages
that are already cached - otherwise they keep VÖBB's plain "Verfügbar". The person is the one
picked in "Wishlist for" (session), else the default card.

## In the library (the visit page)

There is one page per library visit: `/web/trip?branch=…` ("Visit" in the nav). It has three
tabs, which switch without a reload and show as `?tab=return|find|pickup`. The chosen library
and tab are remembered for the session. `/web/pickup` (the old "In the library" page)
redirects to the Find tab.

**Sites.** AGB and KiJuBi are one building with the same return machines (`places.SITES`,
`site_of`, `same_site`, `site_key`). A trip to either one:

- lists the returns of both;
- shares one bag;
- charges no return-transport fee between them;
- shows the section (AGB / KiJuBi) on each wish.

**Return:** the bag (see "Trip to a library" below).

**Find:** everyone's wishlist at this site in one list, merged per VÖBB record and tagged with
whose wish it is. The data comes from the cached item pages, so opening the tab costs no VÖBB
request. Each row shows cover, shelf mark, section and location. The rows are in three groups:

- **🟢 On the shelf (Freihand):** sorted by shelf mark (natural order), so you find the shelf,
  then the book.
- **📦 In the Magazin:** order these to the pickup shelf before you go. Ordering is under
  "Orders" below.
- **⏳ Lent at the moment:** with the due date.

Titles never checked, and titles without a copy at this site, are counted below the groups.

"Check now" (`POST /web/trip/check`) runs in the background (`gateway.jobs`):

- It asks VÖBB about the titles that have, or may have, a copy at this site: about 2 requests
  each, at most 40, the oldest checks first.
- It stops when the daily budget says no.
- The page polls `GET /web/trip/check`, shows "Checking 3 of 12…" and swaps in the list
  (`?part=find`) as results arrive.

Apart from that, the poller checks every wish once a day (`VOEBB_WISHLIST_RECHECK_HOURS=24`).

**Pick up:** one sheet per card with something waiting ("Bereitstellungen"): its pickup
code (VÖBB gives one per card) and how many items are ready. Below, "Ordered · on the way":
Magazin orders placed here through the gateway in the last 10 days (the `ordered` events, title
and cover from the cached item page). Otherwise an empty state that points to the Magazin titles
in Find. Which titles are ready and where is not read yet: `VoebbClient.reservations` is still
a stub (so there is no per-title tick-off). Trace the page the next time something is ready.

**Choosing a library** (`/web/trip` without a branch): one card per site with loans or a
favourite library - today's hours, the service desk, how many loans to return there (and how
many are overdue) and how many wishes are on its shelves (cached item pages, no request).

**Ordering from Find:** "Order · free" opens the confirm sheet as a dialog (htmx loads
`/web/order`, which renders only its `sheet` block for `HX-Request`); without JS it is a page.

## Loans refresh

Loans shows "Refreshed 14:02" (the oldest card) on its refresh button
(`POST /web/loans/refresh`; the Cards page has "Refresh all", which comes back to `next`):

- It reads every card again in the background, about 9 requests per card.
- The page polls `GET /web/loans/refresh`, shows the cards read so far ("Anna ✓ · Ben …") with a
  meter, and reloads when done (`static/js/loans.js`).
- A "Loans refreshed" sheet then lists what disappeared since the last read as "Returned and
  registered", so you can check the library booked the returns, the new loans, and the cards
  that could not be read (with "Try again"). Closing it is remembered for that result.
- A refresh within 2 minutes of the last read returns the cache (`MIN_REFRESH_SECONDS`).

**Jobs:** "Refresh", the Visit page's and the Wishlist's "Check now" are tracked jobs
(`gateway.jobs.JobRunner`, docs/SPA_API.md): stored in the `jobs` table, run one at a time in
the order they were asked for, a second click joins the queued or running one. The status
endpoints (`GET /web/loans/refresh`, `/web/trip/check`, `/web/wishlist/check`) keep their
JSON (`running`, `done`, `total`, `result`, `error`, plus `id` and `state`). A job a restart
interrupted is marked failed ("gateway restarted"), never run again.

## Service desk hours

Many branches are open longer than they are staffed (Open Library), and some have no service
at all on some days (KiJuBi: no service on Sundays; Wasserturm: none on Saturdays). Without
service only the machines work: no board/console games, Tonies, laptops or other special items
(borrowing *and* returning), no new or renewed library cards, no fees paid
(`places.needs_service` matches the media types).

**Source: VÖBB's own branch directory** ("Kontakt und Standorte", `VoebbClient.branch_directory`,
~3 requests, cached a week, re-read by the poller): every branch with address, phone, e-mail,
a notice ("Hinweis", e.g. a one-off closure), opening hours per weekday with the service
situation in brackets, announced special hours ("ab 24.12.2026 gelten Sonderöffnungszeiten",
"ab dem 28.12. wieder die regulären"), the outside return box and features (WLAN, café,
step-free access, 24-hour return). `gateway/directory.py` reads the bracket notes
("Servicezeit 11.00 - 19.00 Uhr", "9 -11 Uhr ohne Service", "ab 14 Uhr ohne Service",
"servicefrei", "kein Bibliotheksservice") into service spans and lays everything over the
bundled data (`Places.apply_directory`); unknown notes keep the desk as staffed. Special hours
apply on their dates (`directory.week_on`), so Christmas closures show up on the day. The
bundled OSM hours and `data/branch_hours.json` remain the fallback until the first read
(and for tests). The app applies the last read copy at startup without a request.

Shown as one schedule everywhere: the opening hours, with the service desk in brackets only on
days where it differs ("08:00–22:00 (service 13:00–18:00)", "(no service desk)";
`hours.service_differs`, macro `_hours.html`). The trip page shows the branch's notice, warns
while the library is open without service and lists loans that need the desk and expired cards;
the Libraries page (full width, one line per branch) marks "self-service now", upcoming special
hours and the notice, with the week, special weeks, return box and phone in the details.

## Trip to a library

![Visit page (demo data): service-desk notice, still to find with shelf marks, the bag](screenshots/desktop-visit.webp)

`/web/trip` ("Visit" in the nav): pick the branch you are going to. "Still to pack"
lists every household loan borrowed there with its **shelf mark** as a spine label, sorted by
shelf mark (natural order: 1.2 < 1.10 < Mus …), title, author, due date or card. The ✓ on a row
packs it: it moves into "In the bag" (right column on desktop, below on phones; View Transitions
animation). Tap the cover for the lightbox. Every move shows a toast with **Undo** (also in the
bag's header); the filled ✓ in the bag takes an item out again. Ticks made offline are queued
(`offline.js`) and counted in the bag bar ("1 waiting to sync"). The bag is kept on the
server for 3 days (cache key `trip:<branch>`), so packing on one phone and checking on another
works. Below: loans from other libraries, which can be added too - with the notice that VÖBB
charges the return-transport fee (`VOEBB_FEE_RETURN_TRANSPORT`, 1,00 €) per item returned at a
library it does not belong to; the bag adds those fees up. `POST /web/trip/bag` takes
`put=in|out` (idempotent, used by the JS and Undo); without JS the forms post and redirect.
Packing costs no VÖBB requests.

The bag bar on top shows "5 of 9 in the bag · 2 stay home" with a meter, the return fees and
"Empty the bag".

**Keep at home.** The ⌂ button on a row (not shown when VÖBB already says it cannot be
renewed) moves it out of "Still to find" and the bag into **Stays home**; it no longer counts
towards the bag total. One button, "Renew all *n* items", renews them: one real VÖBB renewal per
card (`service.renew(dry_run=False)`, never retried, respects `VOEBB_ACCOUNT_<NAME>_ALLOW_RENEW`).
Renewed ones get a "Renewed · <new date>" stamp and stay home; the others go back to "Still to
pack" with "Not renewed - pack it." and VÖBB's reason. Already renewed items are not sent again.
State: cache key `keeptrip:<branch>` (`{"keep": [...], "results": {...}}`, 3 days).
`POST /web/trip/keep` (`put=in|out`), `POST /web/trip/renew`.

The Loans page (list and cards) stamps loans that are packed for a trip (In the bag, links to
that trip) or stay home (Stays home).

## Libraries page

`/web/libraries`: every branch nearest-first, as a list or a map (Leaflet, bundled under
`src/gateway/static/leaflet`, BSD-2; tiles are loaded by the browser from
tile.openstreetmap.org). Today's state ("Open until 19:00" / "Closed, opens Tue 10:00", Berlin
time), the week on click, and an "Open now" filter. Hours come from OpenStreetMap
(`opening_hours`, refreshed by `scripts/branch_coords.py`); public holidays and short-notice
closures are not in there. Service-desk hours (Open Library: enter with your card outside them)
come from `opening_hours:staffed` or `src/gateway/data/branch_hours.json`; the page then shows
a notice and "self-service now". OSM has no staffed hours for VÖBB branches yet.

## Branch names

Branches show a short name (`KiJuBi`, `AGB`, `Wasserturm`, `Helene-Nathan`, …) with the full
VÖBB name on hover, a ★ when the branch is one of the person's preferred branches, and the
distance from home. Short names: overrides in `places.SHORT`, otherwise `SHORT_RULES` strip
"Stadtteilbibliothek", "-Bibliothek", the district and so on.

## Distances

With `VOEBB_HOME_ADDRESS` (or `VOEBB_HOME_COORDS`) set, branch names carry their straight-line
distance from home - in the "on the shelf at" lines, the item page's copies table, and
`/web/libraries` (all branches, nearest first, ★ = the person's preferred ones; linked from the
item page). Other branches are listed nearest first. Branch locations are bundled in
`src/gateway/data/branches.json`, made from OpenStreetMap by `scripts/branch_coords.py`
(bookmobiles, school libraries and Adlershof - not in OSM yet - have no distance). The address
is sent to Nominatim once at startup and the result cached; coordinates avoid even that.

## Games

`/web/games` (menu "Games", on phones under "More"): the console games of your preferred
libraries from the games index (docs/GAMES.md) – by default only what is **on the shelf**
now, "All" adds the lent ones; a library picker when several are indexed. Each card shows the
platform, every indexed library with "on the shelf"/"lent", and ♡ Wishlist (the normal
wishlist of the person chosen in the picker; ♥ Watching when it is already on it). The page
costs no VÖBB request; the list is rebuilt weekly in the background, "Rescan" next to a
library refreshes it now (at most once a day). With IGDB credentials a card shows the game's
box art ([COVERS.md](COVERS.md) "Game covers"); without them, or when IGDB has no sure match,
a console tile. The title opens the item page (2 requests) with copies everywhere and the
pickup plan – most games can be ordered to another branch.

**Search:** the box filters the index by title (case and accents ignored: "pokemon" finds
"Pokémon"), together with library, platform and on the shelf / All - still 0 requests. When
nothing matches, "Search VÖBB for '…'" runs one live catalogue search for console games
(cached) and opens the item pages of the first 3 hits (2 requests each, cached) to show where
they stand.

**One card per game, every place:** VÖBB often has the same game as several records (one per
library or section). Records with the same title and platform become one card listing every
place; with a cached item page (any age - places do not move) each copy shows its section
(Freihand / Magazin) and shelf mark. Places of another record link to that record. ♡ watches
the record that is on a shelf.

## Read before

Search (list and cards), Discover and the book page show who in the household already has a
book: "📖 Laura has it now", "Katka borrowed it (returned 03.10.2026)", "Laura read it". Two
sources, both local (`gateway/readlog.py`, no request):

- **Loan history** (`loan_history`): every loan the gateway saw on a card, kept after return.
  Loans carry no ISBN or record id; the cover lookup's match (ISBN, exact VÖBB record) is
  copied onto the history row (`Store.history_link`, older rows from the cover cache on first
  use), so returned books are recognised after the cover cache is gone.
- **Read marks** (`read_marks`, per reader - docs/READERS.md): "✓ Read" on a result marks it
  for the reader in the "For" picker
  (pressed = marked, press again to undo); "✓ Mark as read" in the bulk bar marks every ticked
  result. For books read anywhere - own copy, a friend's. MCP: `mark_read`.

Returned loans ask "who read it?" (Loans page prompt, Reading page) - the answer becomes a
read mark. Readers, the Household page and the Reading page: docs/READERS.md.

Matching: VÖBB record id, then ISBN, then normalised title + author surname - the last one
also finds other editions and says "other edition?" for loans. One notice per person, the
strongest first (on loan now > borrowed > marked). Only what the gateway has seen since it
started reading the cards; VÖBB's own older loan history is not imported.

## Wishlist: Check now

The Wishlist page reads cached item pages only (0 requests). Each wish shows when it was last
checked: a column on desktop, "checked 3 hours ago" under the status on phones and in the cards.
The status sheet above the list shows the oldest check and how many wishes were never checked.

"Check now" (`POST /web/wishlist/check`) asks VÖBB about the wishes shown (the reader chip;
"Everyone" = all), in the background through `gateway.jobs` like the Visit page's check:

- One item page per VÖBB record (2 requests); other wishes for the same record read the fresh
  cache. Records checked longest ago go first, at most 40 (`WISH_CHECKS`) per click.
- The count is capped by what the daily budget has left (`throttle.stats().remaining`), and
  `throttle.check(2)` runs before every record. When the budget is short it stops and says
  "Checked 5 of 8, budget for today used." instead of failing; a paused circuit breaker says so
  too. Nothing is retried.
- One job per reader filter (`wishlist:<reader>` / `wishlist:all`): a second click, another tab
  or another phone joins the running job.
- `js/wishlist.js` polls `GET /web/wishlist/check?reader=…`, reloads the page and swaps its
  `#wl-live` part (status, filters, list) in whenever a record is done. Rows that turned "on the
  shelf" light up. It shows "Checking 3 of 8…" with a meter, at the end the result ("2 newly on
  the shelf.").
- Without JS the POST redirects back to the same filters, and while the check runs the page
  reloads itself every 4 s (`<noscript>` refresh).
- It runs on the normal (foreground) budget like the Visit page's check, because a person
  asked for it. Alerts for titles that became available go out as with the poller.

## Wishlist from Discover

"♡ Wishlist" on a Discover result or book page adds the book for the chosen person without
asking VÖBB first. The entry starts as a placeholder (`find:<isbn>`, or title + author);
a background task looks it up right away (one catalogue search, background budget), replaces it
with the VÖBB record and checks availability (one item page). If VÖBB does not have the book
yet, the entry says so and the poller's wishlist rotation tries again later - so it also works
as "tell me when the library gets it".

**The book, not the audiobook.** The lookup ranks VÖBB's hits like the Series page: a scanned
edition first, then **printed books**, then the work's ISBNs, then what is on the shelf
(`discovery.rank_matches`). A free audiobook CD no longer beats a lent printed copy; another
format is taken only when VÖBB has no printed edition. The versions found are cached
(`meta:editions:<item_id>`, 30 days). On the wishlist a wish that points to a CD, eBook, DVD …
shows its format and **Other editions** (media icon, link); with a printed one known,
"Switch to the book" (`POST /web/wishlist/switch`) moves the wish there and keeps the person,
note and libraries - never silently. Older wishes whose editions were never looked up get
"Look for the book" (`POST /web/wishlist/editions`, one catalogue search). The format comes
from the cached item page (0 requests).

**All versions on the book page.** `/web/book` lists every VÖBB record of the work grouped
"Books" / "Other formats" with media icons and a ♡ per version (watch the CD on purpose).
The Series page adds "Also at VÖBB: 🎧 CD ✓ …" under a checked volume, from the same search.

Ticked Discover results go in one go too (`kind=book`), at most 20 per click
(`BULK_DISCOVER_MAX`; each placeholder costs one background catalogue search). They are looked
up one after the other in a single background task, not all at once.

## Search

VÖBB catalogue search (3 requests per new query, cached). Each result has a ♡ button that
puts the exact catalogue record on the wishlist of the person picked in "Wishlist for" (alerts
only for that person's libraries; no extra request) and turns into a WATCHING stamp once it is
there. With JavaScript the ♡ posts with htmx and swaps itself (`HX-Request`: the routes answer
with `_wish_swap.html` instead of a redirect + flash). Formats are chips (common ones) plus a
"More formats" menu. List or Cards view, remembered for the browser session (`?view=cards`).
Cards show the cover, or the title on a tile when there is none
(`/web/cover/<isbn>?missing=404` lets the image drop out), a media chip and, for console games,
the system (`platform_of`). Games get no "✓ Read" and no READ stamps. "Select" switches to
select mode: tick results (or "Select all") and "Add to wishlist (N)" adds them in one go
(`POST /web/wishlist/bulk`, `kind=item`); titles already on the list are skipped. The checkboxes
sit outside the per-row ♡ forms and point at the bulk form with `form="bulk-wish"`.

**Show more results.** aDIS has no page jump: a result list is a session state, and its
toolbar's "nächster" image button (`$Toolbar_3.x/.y`, POST + redirect = 2 requests) moves it on
by 22 hits. `VoebbClient.search_page(query, formats, n)` returns only page *n*: 2 requests while
the public session still shows page *n − 1* of the same search (it remembers which list and
`Page` it shows; any other page, such as an item page, ends that), otherwise it searches again
and clicks through (3 (+2 with a format) + 2 per page). The service caches every page under its
own key (`search:<query>:<formats>[:@<scope>]:p<n>`, TTL `ttl_search`), checks the budget for
the whole step first (`search_cost`), and stops at a short page (the end). `?pages=N` (at most
`VOEBB_SEARCH_MAX_PAGES`, 10) renders N pages; the control at the end of the list is a plain link
to `pages=N+1#hit-<first new>` and, with htmx, fetches `part=more`: only the new rows plus a new
control (`_search_more.html`), the count and shelf note out of band, URL pushed so a reload is
free (all pages cached). It shows the worst-case cost ("about 2 VÖBB requests"). A failure
shows in place of the control instead of an error page.

**At my libraries** (`?shelf=1`, chip shown when the "For" person has preferred branches).
What the data offers: an unscoped result list has one availability icon per title meaning
"on the shelf somewhere in VÖBB" (or "siehe Vollanzeige" for eMedia and some records), which
cannot answer "at my libraries". Item pages can (2 requests each), but would be needed for every
hit. A *scoped* search (search box dropdown = one branch) answers it for the whole list: its
icons refer to that branch (docs/GAMES.md "As built"). So the filter runs the search once per
preferred branch (mapped to dropdown values with `games.match_scopes`, the dropdown cached 30
days), at most `VOEBB_SEARCH_SHELF_BRANCHES` (3) of them, and keeps titles that are on the shelf in
at least one, naming those libraries. Cost: 2-3 requests per branch (+2 with a format), cached 1 h
per branch; "Show more" adds one page per branch: 2 requests for the branch VÖBB's session still
shows, a search + clicks for the others. Titles without availability in the list count only
if a cached item page shows a copy there; the note above the list says how many hits were
checked, which branches were not (over the cap) and how many titles were left out unchecked.
A district or ZLB scope covers several houses, so "Pankow" means any Pankow branch.

The item page lists copies of the "For" person's libraries first (`?copies=all`: every copy,
nearest first) with section, shelf mark, status and today's hours, offers "Order from the
Magazin" when a Magazin copy is free and "Plan a visit" (the Visit page for the nearest library
with a copy on the shelf). The book page loads "More like this" lazily
(`/web/discover?similar=<isbn>&part=strip`, metadata only).
The Wishlist page has the same List/Cards switch (covers from the placeholder's ISBN or a cached
item page - no request).

## Traffic

Discover searches cost no VÖBB requests (metadata providers, cached 30 days). Opening a book
("Check VÖBB") is one catalogue search (3 requests, cached 1 h); no VÖBB checks happen
automatically while browsing results.

Pages read through the same cache as MCP/REST. Opening the overview with expired caches
logs in to each card (9 requests per card); "Refresh" forces one live read per card, at most
every 2 minutes.

## Languages

English, German and Slovak. The switcher (EN · DE · SK, top right) stores the choice in a
cookie `voebb_lang` for a year; without it the browser's `Accept-Language` decides (Czech
→ Slovak, anything else unknown → English). Catalogs: `src/gateway/locales/{de,sk}.json`, keyed
by the English text; code in `src/gateway/i18n.py`. Text that comes from VÖBB itself (copy
status, renewal messages, branch names) stays as VÖBB writes it.

New text in a template or in `web.py` must go through `_()` / `ngettext()` and get a German
and Slovak entry - `tests/test_i18n.py` fails otherwise (also on unused entries and on
placeholders that differ between languages).

## Phones

Tables turn into cards below 640 px (cover left, details stacked), the header menu becomes a
bottom tab bar (see [Mobile](#mobile)), buttons and inputs get finger-sized. Checked with
headless Chrome at 390 px width.

## App on the home screen and offline

The web app is installable (PWA): `GET /web/manifest.webmanifest` (name VÖBB, start `/web/`,
standalone, icons in `static/icon-*.png`) and a service worker `GET /web/sw.js` (scope `/web/`,
`Service-Worker-Allowed: /web/`, `no-cache`). Installing and the service worker need HTTPS (or
localhost).

- **Pages** (`/web/*` navigations): network first, but after 4 s without an answer the last copy
  saved on this device is shown (the library Wi-Fi is slow) - a late answer still refreshes the
  copy. The last 60 pages are kept. A saved copy carries `<body data-offline-at>`; `offline.js`
  then shows the banner "Offline - as of 14:02". Pages never opened online get `/web/offline`.
- **Covers and static files**: cache first (400 entries).
- **Never saved**: POSTs, login/logout/auth, language switch, JSON, `/api`, `/mcp`.
- **Bag ticks without a connection** (Trip): `voebbOffline.postBag()` queues them in
  `localStorage` (newest tick per item wins), the page shows them as done, a reload re-applies
  them (`voebbOffline.pendingBag(branch)`), and they are sent when the browser is online again
  (`put=in|out` is idempotent; refused ones, e.g. an expired session, are dropped). The bag
  counter catches up after sending. Everything else is read-only offline.
- **Logout** deletes every saved copy and the queue on that device.

## No login on the home network (`VOEBB_WEB_NO_LOGIN`)

For a kitchen tablet or local development: requests to the LAN address skip the login and
see every card ("Home network" instead of a name). Guards:

- At startup the gateway refuses `VOEBB_WEB_NO_LOGIN=true` unless `VOEBB_WEB_PUBLIC_URL` is
  `localhost`, a private/loopback IP or a `.lan` / `.local` / `.home.arpa` / `.internal` name
  that is not in `VOEBB_PUBLIC_HOSTS`.
- Per request: the `Host` must be that LAN name (or localhost), the client and every
  `X-Forwarded-For` address must be private (RFC 1918, loopback, link-local, ULA, 100.64/10),
  and Cloudflare headers (`cf-connecting-ip`, …) or `Forwarded` mean "not LAN".
- Anything else gets the normal Pocket ID login if OIDC is configured, otherwise 403. So the
  tunnel hostname keeps requiring Pocket ID even with no-login on.
- Forms still carry CSRF tokens. Anyone who can reach the LAN address can renew loans - only
  use it on a network you trust.

## Local development

```bash
# Option A - no login (fastest):
VOEBB_WEB_NO_LOGIN=true VOEBB_WEB_PUBLIC_URL=http://localhost:8080 \
VOEBB_WEB_SESSION_SECRET=$(openssl rand -hex 32) VOEBB_POLLER_ENABLED=false \
  uv run uvicorn gateway.app:create_app --factory --reload --port 8080

# Option B - real Pocket ID login: add http://localhost:8080/web/auth/callback as a second
# callback URL of the Pocket ID client, set VOEBB_OIDC_* and
# VOEBB_WEB_PUBLIC_URL=http://localhost:8080 in .env, then the same uvicorn command.
```

Open http://localhost:8080/web/. `--reload` restarts on code and template changes. The cards in
`.env` are real: the first dashboard view logs in to each card (9 VÖBB requests per card, then
cached for 12 h). Keep `VOEBB_POLLER_ENABLED=false` locally so the laptop and the homelab do not
both poll the same cards.

## Mobile

Loans: on phones sort and filters sit behind a "Filter" button (a bottom-sheet `<dialog>`; on desktop the same fields are inline via `display:contents`). "Check renewals" is one small ↻ button per card. Trip is a top-level menu item on desktop and in the tab bar.

Phones (≤ 640 px) get a bottom tab bar instead of the header pills: **Loans, Trip, In the
library, Search** - the things done on the way to or at the library - and **More**, a sheet with
Wishlist, Discover, Series, Cards, Libraries, Status, the language switch and log-out. "More" is
a `<details>` element, so it works without JS; a small script closes it on an outside tap or Esc.
The bar sits above the content (`--tabbar-h`, safe-area inset), below dialogs; the trip page's
bag bar and undo toast stack above it. Tables turn into stacked rows, toolbars wrap into
full-width controls, and no page scrolls sideways at 390 px (checked with Playwright).

## Demo and screenshots

`uv run python scripts/demo.py` serves the web app on http://localhost:8097/web/ with an
invented household (Anna, Ben, Lea), invented books and shelf marks, generated covers and no
login. VÖBB, DNB / Open Library and the cover services are replaced by in-memory fakes, so no
request leaves the machine (only the Libraries map loads OpenStreetMap tiles in the browser).
Use it for UI work without spending the VÖBB budget. With the demo running,
`uv run --no-project --with playwright --with pillow python scripts/screenshots.py` rewrites
`docs/screenshots/`. Never screenshot a gateway with real cards for the repository.
