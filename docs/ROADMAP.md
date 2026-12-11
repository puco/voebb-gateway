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

## M2 – Deploy ⬜

- ✅ Dockerfile builds and runs (2026-12-11): trixie, root-owned code, health check on
  `VOEBB_PORT`; CI (`ci.yml`) tests 3.13–3.15, then builds, smoke-tests and pushes the image
- ⬜ Push repo to GitHub; first CI run pushes `ghcr.io/puco/voebb-gateway`
- ⬜ Compose on the homelab, tunnel, `VOEBB_PUBLIC_HOSTS`
- ⬜ Add as Claude custom connector; try the three example conversations in `MCP_TOOLS.md`
- ⬜ Watch `requests_today` for a week; tune TTLs / poll times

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
- ⬜ Pocket ID client + `voebb` group; set `VOEBB_OIDC_*` / `VOEBB_WEB_*`; first real login
- ⬜ Cover images for loans (see "Open questions": the loans page carries no ISBN)

## M3 – Home Assistant ⬜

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

## M6 – Discovery, live verification ⬜ (docs/DISCOVERY.md)

- ⬜ Capture real DNB / Open Library / Google Books responses → replace hand-made fixtures
- ⬜ DNB: verify CQL index names via `operation=explain` and `jhr` behaviour
- ✅ VÖBB: an ISBN in the search box (ISBN-13 or hyphenated ISBN-10) returns exactly the records
  of that edition (checked live 2026-12-11, 3 requests)
- ⬜ ISBN-first `find_in_voebb`: search the scanned ISBN, fall back to title + author for other editions
- ⬜ VÖBB "Neuerwerbungen" as a "new in the library" feed?
- ⬜ HA: barcode scan (companion app) → `/api/v1/lookup?isbn=` → notification
- ⬜ Series tracking ("volume 4 is at Wasserturm") from DNB 490/800 fields

## M7 – Console games (Nintendo Switch) ⬜ (docs/GAMES.md)

- ⬜ Trace `search "Nintendo Switch"` with the Konsolenspiel facet and a branch scope → fixtures
- ⬜ Branch-scoped search in `VoebbClient.search(scope=…)`; platform parsing (Switch vs. Switch 2)
- ⬜ `games` table + weekly background seed queries (background budget, spread out)
- ⬜ `list_games` / `refresh_games` tools, `GET /api/v1/games`, HA sensor
- ⬜ Check whether games can be ordered/transported or only borrowed at the owning branch

## M5 – Hardening & sharing ⬜

- ⬜ OAuth (FastMCP auth provider) instead of static token
- ⬜ HA add-on packaging / custom integration on top of the REST API
- ⬜ Daily "canary" parse of a known catalogue page → `parse_error` alert before you notice
- ⬜ Write to VÖBB about the project; ask about an official API

## Open questions

- Covers for loans: the loans page has title, shelf mark, branch and barcode - no ISBN, no
  link, no image. VÖBB search finds nothing by barcode (checked 2026-12-11) and the advanced
  search has no barcode/shelf-mark field. Exact edition = title search + item pages matched by
  branch + shelf mark (expensive, once per loan); cheap = DNB/Open Library by title + author
  (no VÖBB cost, may show another edition's cover).

- aDIS session idle timeout? (tune `VOEBB_SESSION_REUSE_SECONDS`)
- Does VÖBB treat datacenter IPs or non-browser User-Agents differently?
- Exact availability labels in result lists beyond "Verfügbar" / "siehe Vollanzeige"
- E-media (Onleihe / other "Digitale Angebote") – in scope at all?
