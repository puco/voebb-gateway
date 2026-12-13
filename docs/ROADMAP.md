# Roadmap

Status legend: ✅ done in the scaffold · ⬜ to do

## M0 – Scaffold ✅

- ✅ `voebb` library: throttle (gap, budget, background share, breaker, persisted), async aDIS
  session, parsers for start/login/account/loans/search, client flows (search, account, renew),
  respx flow tests against real anonymised pages
- ✅ Gateway: config, bearer auth, SQLite cache/wishlist/events, service (single-flight, stale
  fallback, refresh guard), MCP tools, REST API, poller, notifier
- ✅ Docker, compose (+ cloudflared), HA package, CI, docs
- ✅ Pickup planner (pure logic + tests), order/reservation tools with dry-run and guards
  (VÖBB flow still stubbed → M4) – docs/PICKUP.md
- ✅ Discovery: `src/books` (ISBN utils, DNB SRU, Open Library, Google Books, merging),
  ISBN from VÖBB search results, find_in_voebb, discover_books, reading history,
  followed authors + weekly new-release alerts – docs/DISCOVERY.md

## M1 – Make it work against the live site ✅ (2026-12-11)

- ✅ `uv run python scripts/trace.py search "Kafka"` – live result list parses (2026-12-11)
- ✅ `scripts/trace.py item AK03318824` (+ `AK34395705`) → `item.html`, `item_lent.html`
- ✅ `parsers.parse_item_detail` (bibliographic rows + holdings table, header-driven); an item
  page costs 2 requests (permalink + redirect)
- ✅ `scripts/trace.py account` – live overview and loans match the fixtures (no new fixtures)
- ✅ `pytest -m live -s` – costs measured, `client.py` table and `throttle.check` sizes corrected
- ✅ User-Agent stays honest: `voebb-gateway/0.1 (personal use; <VOEBB_CONTACT>)` - served
  without problems in the first live runs

## M2 – Deploy ✅ (2026-12-11)

- ✅ Dockerfile builds and runs: trixie, root-owned code, health check on `VOEBB_PORT`; CI
  (`ci.yml`) tests 3.13–3.15, then builds, smoke-tests and pushes the image
- ✅ Repo on GitHub; every push to main publishes `ghcr.io/puco/voebb-gateway:latest`
- ✅ Running on the homelab behind Pocket ID (web login)
- ⬜ Add as Claude custom connector (needs MCP auth, M5); try the example conversations in `MCP_TOOLS.md`
- ✅ Per-day request history (30 days) on `/web/status`, `/api/v1/status`, `gateway_status`
- ⬜ Watch VÖBB traffic for a week; tune TTLs / poll times

## M2.5 – Multiple named accounts (family cards) ✅ (2026-12-11)

docs/MULTI_ACCOUNT.md ("As built").

- ✅ `Settings.accounts` (env `VOEBB_ACCOUNTS` + per-account vars, back-compat single card)
- ✅ one VoebbClient per account, one shared Throttle; account-scoped cache keys
- ✅ store schema v3: `account` column on wishlist / loan_history / followed_authors + migration
- ✅ `account` parameter on account-scoped MCP tools + `list_accounts`, `account="all"` views
- ✅ REST `/api/v1/accounts/{name}/…`, `/api/v1/family/due`; HA per person documented
- ✅ staggered account polls; per-person notifications
- ✅ two family cards configured; each login checked live (9 requests + logout)

## M2.6 – Web app with Pocket ID login ✅ (2026-12-11, docs/WEB.md)

- ✅ `/web`: loans of every card, renew check + confirm, search, item + pickup plan, wishlists, status
- ✅ OIDC (Authlib, PKCE), `groups` claim gate, signed session cookie, CSRF on every form
- ✅ Pocket ID client + `voebb` group; first real login on the homelab
- ✅ English / German / Slovak with switcher + Accept-Language; phone layout; `VOEBB_WEB_NO_LOGIN` for the LAN
- ✅ Discover page: DNB / Open Library search, book page with "Check VÖBB", similar books, followed authors
- ✅ Cover thumbnails for loans (docs/COVERS.md): metadata ISBN (free) + exact edition via VÖBB (≤ 20 req/day)
- ✅ Trip to the library: still-to-find list, bag with undo, shelf marks, sorting, service desk notices,
  keep at home + renew all (failures go back to be packed); bag / stays-home tags on Loans
- ✅ In the library: ready for pickup per card, wishes on a shelf by branch
- ✅ Series page + `series_overview` MCP tool, wishlist by ISBN/title
- ✅ Search/Wishlist cards view, bulk add to wishlist, "read before" notices (loan history +
  ✓ Read marks, `mark_read` MCP tool; store schema v5)
- ✅ Readers apart from cards and logins (docs/READERS.md): wishlists, read marks and followed
  authors per reader, login → own reader, Household page, "who read it?" for returned loans,
  ✓ Read on Loans and Trip, Reading page, MCP `reader` parameter with OAuth identity (store schema v6)
- ✅ Mobile: bottom tab bar + More sheet, Loans filters in a sheet
- ✅ Service desk hours: one schedule per branch, staffed hours only where they differ
- ✅ Hours, service hours, special hours and notices for every branch from VÖBB's directory
  (weekly, ~3 requests); public holidays only where VÖBB announces special hours

## M3 – Home Assistant ⏸ (postponed: HA on the homelab is a later project)

- ⬜ Install `deploy/homeassistant/voebb.yaml`, fix entity ids, test webhook alerts
- ⬜ Verify whether HA's MCP Client integration supports static header auth (see HOME_ASSISTANT.md)
- ⬜ Dashboard card (loans list from `sensor.vobb_loans` attributes)

## M4 – Orders, reservations, fees ⬜ (docs/PICKUP.md)

- ⬜ Trace the "Bestellen/Vormerken" flow up to (not including) the final confirmation;
  fixtures for each step; does a confirmation step exist at all?
- ⬜ Implement `VoebbClient.order()` (confirm=False → `OrderPreview`; confirm=True → one
  non-retried POST, verify via reservations) and `parse_order_preview`
- ⬜ `Vormerkungen`/`Bestellungen` page → `parse_reservations` → `VoebbClient.reservations()`
- ⬜ Default pickup location ("Ausgabeort") from the account settings page
- ⬜ Fees page (`Gebührenkonto`) → `get_fees` tool
- ⬜ Wishlist alert "available at Mitte – order to your branch for 2 €?" (HA actionable notification)
- ⬜ Check for an account "Merkliste" and optionally sync it into the wishlist

## M6 – Discovery, live verification ⬜ (docs/DISCOVERY.md) – in progress

- ✅ Real DNB / Open Library responses as fixtures (Google Books needs a key: still hand-made)
- ✅ DNB CQL index names verified via `operation=explain`
- ✅ VÖBB: an ISBN in the search box (ISBN-13 or hyphenated ISBN-10) returns exactly the records
  of that edition (checked live 2026-12-11, 3 requests)
- ✅ `find_in_voebb`: title search, plus an ISBN search when the scanned edition is not among the hits
- ✅ Series overview: volumes from metadata, status per volume (2026-12-11)
- ✅ Series volumes from DNB series links (800/830 `$w` → `partof`) fill gaps of the title search
- ✖ "New in the library" feed – traced (options in docs/DISCOVERY.md), not wanted for now
- ⏸ HA barcode scan (postponed with M3)

## M7 – Console games (Nintendo Switch) ✅ (docs/GAMES.md "As built")

- ✅ Traced the branch-scoped search + Konsolenspiel facet + "nächster" paging → fixtures
  (`games_switch*.html`, `item_game.html`)
- ✅ `VoebbClient.search(scope=…, max_pages=…)`, `search_scopes()`; platform parsing (Switch vs. Switch 2)
- ✅ `games` / `game_scans` tables (schema v4) + weekly background scans (one branch per tick, background budget)
- ✅ `list_games` / `refresh_games` tools, `GET /api/v1/games`, `/web/games` with ♡ wishlist
- ✅ Games can be ordered ("Bestellwunsch möglich"), 4-week loan; no special case in `plan_pickup`
- ✅ Game covers from IGDB (optional Twitch app credentials, docs/COVERS.md "Game covers");
  VÖBB's `/vlb/cover/<ean>` refused direct requests (403/404) and stays off by default
- ⬜ Game covers: verify IGDB matching against the live index (built and tested offline only)
- ⬜ HA package sensor for `/api/v1/games` (example in docs/HOME_ASSISTANT.md)

## M5 – Hardening & sharing ⬜

- ✅ OAuth for `/mcp` (FastMCP OIDC proxy in front of Pocket ID, group check, DCR for Claude
  connectors); static token still accepted - docs/DEPLOYMENT.md §6. Real claude.ai handshake still to verify.
- ✅ Daily canary (opt-in, `VOEBB_CANARY_ENABLED`): one known search + item page (~5 req), `canary_failed` event + notification,
  shown on `/web/status` (docs/TRAFFIC_POLICY.md)
- ⏸ HA add-on packaging / custom integration on top of the REST API (with M3)
- ⏸ Write to VÖBB about the project; ask about an official API (once polished)

## Open questions

- aDIS session idle timeout? (tune `VOEBB_SESSION_REUSE_SECONDS`)
- Does VÖBB treat datacenter IPs or non-browser User-Agents differently?
- Exact availability labels in result lists beyond "Verfügbar" / "siehe Vollanzeige"
- E-media (Onleihe / other "Digitale Angebote") – in scope at all?
