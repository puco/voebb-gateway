# SPA API (`/web/api`)

Backend for the coming React SPA (Vite + TanStack Router + TanStack Query, TypeScript), to be
served at `/app`. The server-rendered pages under `/web` keep working during the migration;
both use the same service, view models (`gateway/viewmodels.py`) and jobs.

Code: `src/gateway/spa_api.py` (routes, Pydantic models), `src/gateway/jobs.py` (jobs),
`src/gateway/events.py` (event bus), `src/gateway/viewmodels.py` (what the pages show).

## Why it looks like this

The server renders in 6-29 ms. What is slow is VÖBB: 2.5-3.5 s between requests, ~9 requests
to read one card. So:

1. **Reads never wait for VÖBB when there is something to show.** `GET` routes read through
   the stale-while-revalidate path of `VoebbService._cached(swr=True)`: an expired entry
   (younger than `stale_grace`) is answered at once with `source: "stale"`,
   `refreshing: true`, and one background refresh runs (BACKGROUND budget, single-flight, a
   failure pauses that key for 5 minutes - never a loop). When it lands, an `invalidate`
   event tells the SPA to refetch. Only data that was never read (or is older than
   `stale_grace`) is read live inside the request.
2. **Everything a click asks of VÖBB is a job.** The POST answers `202` with the job at once;
   progress comes over the event stream. Jobs persist (`jobs` table), so the job buttons
   survive view changes and reloads.
3. **Clicks go first.** The throttle serves a person's request before waiting background
   requests (docs/TRAFFIC_POLICY.md), and the job runner runs interactive jobs before
   background ones.

## Auth and CSRF

- Same login as the web app: the session cookie `voebb_web` (path `/web`, so it covers
  `/web/api`) from OIDC, or the home-network no-login mode (docs/WEB.md). Without it every
  route answers **401** `{"detail": "login required"}` with `X-Login-Url:
  /web/login?next=/app/` - the SPA sends the browser there (no redirect from the API).
  Outside the allowed group: **403**.
- `/web/api` never accepts the bearer token, and `/api/v1` / `/mcp` never accept the
  cookie (auth.py: `/web/...` is session-authenticated, everything else bearer).
- **CSRF:** every POST/PUT/DELETE needs the session's token in an `X-CSRF-Token` header
  (`GET /web/api/session` returns it as `csrf_token`); missing or wrong: **403**. The
  cookie is also SameSite=Lax.
- Errors are JSON: `HTTPException`s as `{"detail": ...}`; gateway errors as
  `{"error", "detail"}` with the same codes as `/api/v1` (`traffic_limited` 503 with
  `Retry-After`, `not_allowed` 403, `unknown_account` 404, `invalid_input` 422,
  `voebb_error` 502, ...).

## Routes

| Route | What | VÖBB |
|---|---|---|
| `GET /web/api/session` | user (+ linked reader), readers, cards (with `allow_renew`, `allow_order`, preferred branches), `language`, `languages`, `csrf_token`, `features` (`allow_renew`, `allow_order` = on for any card, `covers`, `games`, order caps), `version`, `event_id` | 0 |
| `GET /web/api/events` | the event stream (below) | 0 |
| `GET /web/api/jobs?active=1&limit=50` | jobs, newest first; `active=1`: queued + running in run order | 0 |
| `GET /web/api/jobs/{id}` | one job (404 if unknown or pruned) | 0 |
| `POST /web/api/jobs/{id}/cancel` | cancel a **queued** job; 409 once it runs | 0 |
| `GET /web/api/loans` | every card's loans (by due date) with `due_group`, `renewal_blocked`, `renewable` (not blocked and allowed for the card), `cover` (key for `GET /web/cover/{cover}`), `in_bag` (branch of the visit bag it is packed in), `stays_home`; per card `as_of`, `source`, `refreshing`, `warning`/`error`, summary (counters, pickup code, validity); `counts` (overdue, week, bag), `next_due` | SWR |
| `POST /web/api/loans/refresh` | job `refresh_loans`: read every card again (~9 requests each). Body optional `{"origin": "/app/loans"}`. Joins a running refresh (also the web page's) | ~9/card |
| `GET /web/api/visit?branch=` | the Visit page: `return` (loans to bring back, `kept` = stay home, `extra` = other libraries' loans packed anyway, `bag` in packing order, `renew_results`, packed/total/percent, fees), `find` (everyone's wishes at this site: shelf by shelf mark, magazin, lent, unknown, `elsewhere`, `oldest`, the site's "Check now" `job`), `pickup` (cards with items ready + pickup code, orders placed here, waiting reservations). Without `branch`: `sites` to choose from (loans, overdue, wishes on the shelf, km) | SWR |
| `POST /web/api/renew` | job `renew`. Body `{"card": "anna", "barcodes": ["…"] \| null, "dry_run": true}`; `null` = every loan, `[]` = 422. `dry_run=false` needs `VOEBB_ALLOW_RENEW` for the card (403 before any job). Never retried; the same request while queued/running joins it. Result: `{dry_run, renewed, results: [{barcode, title, success, due_date, message}]}` | open the loans + renew (login if the session expired) |
| `GET /web/api/visit/sites?reader=` | the libraries to choose from with opening state, today's hours, service desk now/next, notice, address + lat/lon, loans/overdue/wishes on the shelf, km; `fee` (return-transport fee) | 0 |
| `GET /web/api/visit/more?branch=&reader=` | the rest of the old trip page: `library` (hours, desk, notice, address), `choices` (site picker), `other` (every loan from other libraries), `needs_service`, `service_loans`, `expired_cards`, `sections`, `short_names`, `orders` (Magazin orders placed for this site), `renew_pending`, `fee` | 0 |
| `POST /web/api/visit/renew` | job `renew` (`args.visit`): renew everything that stays home at `branch`, once per card (`VOEBB_ALLOW_RENEW` per card; others come back with the reason). Renewed loans stay home, refused ones go back to "to pack" (the old `/web/trip/renew`). 409 if nothing stays home | ~4/card |
| `GET /web/api/order?item_id=&account=&branch=` | the Magazin order **preview**: `order_magazin(dry_run=True)` from the cache (item, Magazin copy, pickup branch, expected fee, cards with `allowed`/`orders_today`/`max_orders`). 409 with the reason if it cannot be ordered | 0 |
| `POST /web/api/order` | job `order`. Body `{item_id, account, branch, dry_run: false}`; `dry_run` true (the default) = 422. 403 before any job when ordering is off for the card (`VOEBB_ALLOW_ORDER`) or the daily cap is reached. The final POST is sent once, never retried; result `{verified, title, pickup, account, text}` | ~12 |
| `GET /web/api/games/index?platform=&q=&branch=&all=` | the games index (docs/GAMES.md): cards with copies by library, cover/IGDB cover, wished_by; scanned branches (`scanned_at`, `games`, `error`); platforms; counts | 0 |
| `GET /web/api/games/live?q=` | "Missing a game?": live catalogue search for games (cached like `/search`) | 1-2 |
| `POST /web/api/games/refresh` | job `scan_games` for `branch` (`""` = the stalest), once a day per branch; refused scans fail with "Not rescanned: …" | ~1/page |
| `GET /web/api/shell` | the rail's footer: today's VÖBB requests (`used`, `budget`, `remaining`, `circuit_open`) and the build (`version`, `short`, `label`) | 0 |
| `POST /web/api/language` | `{"code": "de"}`: the web app's language cookie (path `/web`, like `/web/lang/{code}`), so `/web` and `/app` stay in one language; 422 for an unknown code | 0 |
| `GET /web/api/loans/extras` | per loan (`card` + `key`): `branch_short`, `branch_preferred` (★), `readable` (not a game), `read_before`, `marked` (reader id → read mark key), `isbn`; `returned`: returned loans waiting for "who read it?" (the same rows as `GET /web/api/reading`'s `pending`). The ✓ and the answers write through the reading routes below | 0 (cache) |
| `GET /web/api/openapi.json` | OpenAPI of these routes only (session auth) | 0 |

The bag and "stays home" toggles, "Check now" and the rest stay on the form routes of the web
app (`POST /web/trip/bag`, `/web/trip/check`, ...) until they get JSON routes here.

### Reading and read marks (`spa_api_reading.py`)

One set of routes for every ✓ Read in the app (Loans and its loan sheet, Search, item, book,
Discover, ticked results) and the "Returned - who read it?" answers on Loans and Reading.
Local data only. `reader` is a reader id or name; `""` = the default reader (unknown: 404).
After a write the SPA refetches every view that shows marks (`afterReadMark` in
`frontend/src/api/reading.ts`: Loans extras, Reading, item/book, Search, Discover, Series,
Wishlist).

| Route | Body → answer | VÖBB |
|---|---|---|
| `GET /web/api/reading?reader=` | returned loans waiting for "who read it?" (`pending`, with the card's `readers`), the reader's `marks` (newest read first, `read_on` + `read_on_text`), `borrowed` (what went back from their cards); without `reader` the "For" person | 0 |
| `POST /web/api/reading/mark` | `{reader, item_id, isbn, title, author}` (one of id / ISBN / title, else 422) → `{reader, key, added}` (`added` false if it already was) | 0 |
| `POST /web/api/reading/mark-many` | ticked results `{reader, books: [{item_id, isbn, title, author}]}` (≤ 200; ones without id / ISBN / title are skipped) → `{marked}` (newly marked) | 0 |
| `POST /web/api/reading/unmark` | `{reader, key}` → `{removed}` | 0 |
| `POST /web/api/reading/date` | `{reader, key, read_on}`: YYYY-MM-DD, YYYY-MM, YYYY, 12.3.2026, 3.2026 (the web app's parser); `""` clears → the mark (`MarkOut`). 422 with a translated message for what is not a date or lies in the future; 404 for an unknown key | 0 |
| `POST /web/api/reading/returned` | `{card, key, reader}`: who read a returned loan (becomes their read mark); `reader: ""` = nobody → `{reader, key}` (the mark's key, `""` for nobody); 404 for an unknown loan | 0 |
| `POST /web/api/reading/returned/skip-all` | nobody read any of the waiting ones → `{skipped}` | 0 |

`/web/api/wishlist/bulk` (Search, Discover and the wishlist's typed list) only adds wishes; ticked results are marked
as read with `mark-many`.

### Household pages (`spa_api_household.py`)

Household, Cards, Libraries and Status (SPA `/readers`, `/cards`, `/libraries`, `/status`).
Local data only, except the two jobs.

| Route | What | VÖBB |
|---|---|---|
| `GET /web/api/readers`, `POST /web/api/readers` | the household (readers with cards, login, `me`, libraries, wishes, follows, `deletable`; `cards`, `can_link`); add `{name, cards}` | 0 |
| `POST /web/api/readers/{id}` · `/{id}/me` · `/{id}/unlink` · `/{id}/delete` | save `{name, cards}`; link to this login; unlink; delete (not a card's own reader: 422) - each answers the household | 0 |
| `GET /web/api/cards` | each card: validity, counters, pickup code, `allow_renew` / `allow_order`, `stale`, `orders_today` / `max_orders`; never a card number or password | SWR |
| `POST /web/api/cards/{card}/refresh` | job `refresh_loans` for one card (key `loans:<card>`) | ~9 |
| `GET /web/api/libraries?reader=` | every branch nearest first: open now / `state`, today, desk hours, the week, announced special hours, notices, features, ★ for the reader's libraries, `home` | 0 |
| `GET /web/api/status` | budget today and 14 days, breaker, latency, daily page check, card cache ages, background work, recent events, build, `canary_job` | 0 |
| `POST /web/api/status/canary` | job `canary` (key `canary`): the daily page check now | ~5 |

### TypeScript types

Every route has a Pydantic response model. Generate the SPA's types from
`/web/api/openapi.json` (logged in; e.g. `openapi-typescript`). The routes are also in the
app's main `/openapi.json` (bearer token). Note `VisitOut.return` (Python field `return_`).

## Jobs

A job is one action on VÖBB for someone, tracked from click to result:

| Field | |
|---|---|
| `id` | time-sortable (microseconds since 1970, 16 digits) |
| `kind`, `icon` | see below; `icon` is the suggested button icon (lucide) |
| `key` | jobs with the same key are joined: a second click / tab / phone gets the running job |
| `args` | for the label: `branch`, `site`, `reader`, `card`, `display_name`, `count`, `dry_run` |
| `account` | the card or reader it is for (`""` = several) |
| `state` | `queued` → `running` → `done` \| `failed`; `queued` → `cancelled` |
| `done` / `total` | progress (titles checked, cards read); `total` 0 = unknown |
| `result`, `error` | per kind; `error` set = `failed` |
| `origin` | the SPA route that started it (body `origin` or header `X-Origin`) |
| `created_at`, `started_at`, `finished_at` | Unix seconds |

**Kinds**

| kind | started by | key | result | icon |
|---|---|---|---|---|
| `refresh_loans` | `POST /web/api/loans/refresh`, web "Refresh" | `loans` | `returned[]`, `new[]` (`title`, `who`, `card`), `errors[]` | `rotate-cw` |
| `check_wishes` | web Visit / Wishlist "Check now" | `wish:<site>` / `wishlist:<reader\|all>` | `new`, `errors`, `wanted`, `limited` (`budget` \| `paused` \| `batch`) | `search-check` |
| `renew` | `POST /web/api/renew` | `renew:<card>:<check\|renew>:<hash>` | see Routes | `refresh-ccw` |
| `order` | planned (Magazin orders) | – | – | `package` |
| `scan_games` | planned (games rescan) | – | – | `gamepad-2` |
| `canary` | `POST /web/api/status/canary` | `canary` | `ok`, `skipped`, `error`, `at` (a failed check fails the job) | `activity` |
| `renew` | `POST /web/api/renew`; `POST /web/api/visit/renew` | `renew:<card>:<check\|renew>:<hash>`; `visit-renew:<site>` | see Routes (visit: + `text`) | `refresh-ccw` |
| `order` | `POST /web/api/order` | `order:<card>:<item_id>` | `verified`, `title`, `pickup`, `account`, `text` | `package` |
| `scan_games` | `POST /web/api/games/refresh` | `games:<branch>` | `branch`, `games`, `removed`, `text` | `gamepad-2` |

**Rules (gateway.jobs.JobRunner)**

- One job at a time, in the order asked for; interactive jobs before background ones
  (background jobs run with `BACKGROUND` set: the poller's budget share). VÖBB access is
  serial anyway (one throttle).
- Only `queued` jobs can be cancelled. A running VÖBB flow is never stopped halfway.
- **Restart:** jobs a previous process left `queued` or `running` are marked `failed` with
  `error: "gateway restarted"` and never run again - a renewal or an order must not repeat
  (hard rules 2 and 9). The SPA shows them as failed; the person decides.
- Finished jobs are kept 3 days (`KEEP_DAYS`), then pruned.
- A job runs in a copy of the submitting request's context: messages in its result use that
  request's language.

**Job buttons (FAB):** one small round button per active or recently finished job: the
kind's icon inside a circular progress ring (`done / total`; indeterminate while `total` is
0 or the job is queued). The running job shows progress, queued ones wait beside it (tap:
cancel). Finished: ✓ (`done`) or ✗ (`failed`, `cancelled`) with the result on tap. On load,
take `GET /web/api/jobs?active=1` plus the recently finished ones from `GET /web/api/jobs`.

## Event stream

`GET /web/api/events` - Server-Sent Events (`text/event-stream`, FastAPI's native
`EventSourceResponse`; headers `Cache-Control: no-cache`, `X-Accel-Buffering: no` so proxies
don't buffer). Open it with `new EventSource("/web/api/events")` (same origin: the cookie goes
along).

| event | data | |
|---|---|---|
| `hello` | `{"last_id", "boot_id"}` | first, on every connect; `retry: 3000`. Has an `id` only on a fresh connect (no Last-Event-ID), so a reconnect resumes from there |
| `job` | the job (all fields above) | on every change: queued, started, each step, finished, cancelled |
| `invalidate` | `{"keys": ["account:anna", "wishlist:anna", "item:AK123", ...]}` | cached data changed: refetch queries that show it. Keys follow the cache: `account:<card>`, `wishlist:<reader>`, `item:<id>`, `search:...`, `reservations:<card>` |
| `reset` | `{}` | missed events cannot be replayed: refetch everything |

- **Ids** are integers, increasing; they start at the boot time in milliseconds, so ids
  from an earlier process are always lower.
- **Resume:** the browser sends `Last-Event-ID` on reconnect (or pass `?last=<id>`). The
  last 500 events are kept in memory: missed ones are replayed in order; an id older than
  that, or from before a restart, gets one `reset`. A client that falls more than 1000
  events behind also gets a `reset`.
- **Keep-alive:** FastAPI writes a `: ping` comment after 15 s without events, so idle
  connections survive proxies (Cloudflare tunnel) - the SPA needs nothing for it.
- **Suggested client mapping (TanStack Query):** `job` → `setQueryData(["job", id])` and
  update the jobs list; `invalidate` → `invalidateQueries` for the views that show those
  keys (`account:*` → loans, visit; `wishlist:*` → wishlist, visit); `reset` → invalidate
  everything. Connect first, then fetch: nothing falls between.

## Migration notes

- `/web` pages and `/web/api` share the session, the CSRF token (header vs. form field),
  the jobs (a refresh started on the old Loans page shows as a job in the SPA and the other
  way round) and the view models. Move a page by building its view in the SPA on the
  matching route, then retire the Jinja template.
- The old pages' JSON status endpoints (`GET /web/loans/refresh`, `/web/trip/check`,
  `/web/wishlist/check`) keep their shape (`running`, `done`, `total`, `result`, `error`,
  `started_at` = when it was asked for) plus `id` and `state`.
- The old renew pages (`/web/renew/check`, `/web/renew`) stay synchronous; the SPA's
  `/app/renew` uses `POST /web/api/renew` (first `dry_run: true` on a click, then the ticked
  barcodes with `dry_run: false`, posted once: no retry, not queued offline). The jobs' ids
  are in the URL (`?job=` the check, `?done=` the renewal), so a reload never posts again.
- `/app` installs on its own (`frontend/public/manifest.webmanifest`, scope `/app/`) and has
  its own service worker (`/app/sw.js`): the app shell network-first with a 4 s timeout,
  built files, fonts and covers cache-first, `/app/offline.html` for a first visit without a
  connection. It never caches `/web/api` (the app keeps its data in IndexedDB) or `/web`
  pages (the web app's worker has those). Logging out from the app deletes both.
- Next routes to add, same pattern: wishlist (read: SWR item pages; "Check now" → job
  `check_wishes`), bag / stays home / renew-all of the visit, order (job `order`, the
  existing guards of `order_magazin`), games rescan (job `scan_games`, background), search.
- Serving the SPA at `/app` (static files + history fallback) is not built yet.
