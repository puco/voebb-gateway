# CLAUDE.md – working on voebb-gateway

Self-hosted gateway that gives Claude (MCP) and Home Assistant (REST) access to one or
more VÖBB library cards (a household) and the public catalogue. VÖBB has no API: we drive the aDIS/BMS
web app over plain HTTP (no browser). Read `docs/ARCHITECTURE.md` once, then this file
is the day-to-day reference.

## Commands

```bash
uv sync                                  # install (Python ≥ 3.13; container uses 3.14)
uv run pytest -q                         # offline tests (live tests are excluded)
uv run ruff check . && uv run ruff format .
uv run python -m gateway                 # run locally (needs .env, see .env.example)
uv run uvicorn gateway.app:create_app --factory --reload --port 8080   # dev server (docs/WEB.md)
uv run python scripts/trace.py search "Kafka" --out /tmp/trace   # capture live pages
uv run pytest -m live                    # ~10 real requests - by hand only
```

## Layout

| Path | What | May import |
|---|---|---|
| `src/voebb/` | Library: aDIS protocol, parsers, models, **Throttle** | httpx, bs4, lxml only |
| `src/voebb/throttle.py` | Rate limit, daily budget, circuit breaker | stdlib |
| `src/voebb/session.py` | Form state machine, `Page`, the *only* HTTP call site | |
| `src/voebb/parsers.py` | **All** VÖBB selectors | |
| `src/voebb/client.py` | Flows: search, get_item, account, renew | |
| `src/books/` | Book metadata: ISBN utils, DNB/Open Library/Google providers, merging; IGDB game covers (`igdb.py`) | httpx, lxml only |
| `src/gateway/service.py` | Cache, single-flight, stale fallback, wishlist, orders, history | voebb |
| `src/gateway/pickup.py` | Pickup planner (pure) | voebb models |
| `src/gateway/discovery.py` | Discovery: metadata cache, VÖBB matching, followed authors | books, service |
| `src/gateway/series_follow.py` | Followed series per reader: in-order next/after, watch window, alerts (data only, docs/DISCOVERY.md) | discovery |
| `src/gateway/mcp_server.py` | MCP tools (thin) | service |
| `src/gateway/mcp_auth.py` | Optional OAuth for `/mcp`: FastMCP OIDC proxy → Pocket ID, group check (docs/DEPLOYMENT.md §6) | config |
| `src/gateway/api.py` | REST for HA (thin) | service |
| `src/gateway/web.py`, `templates/` | Household web app, OIDC login (docs/WEB.md) | service |
| `src/gateway/jobs.py`, `events.py` | Persistent jobs + JobRunner (one at a time), event bus for SSE (docs/SPA_API.md) | service |
| `src/gateway/spa_api.py`, `viewmodels.py` | JSON API for the SPA under `/web/api` (session + CSRF header); shared page view models | service |
| `src/gateway/visit.py`, `return_check.py` | Visit data below the service: bag, Find rows (checked_at, recent returns, shelf misses), return check job | voebb models |
| `src/gateway/games.py` | Games index: branch-scoped scans, `list_games` (docs/GAMES.md) | service |
| `src/gateway/readlog.py` | "Read before" notices: loan history + read marks, matched by record/ISBN/title (docs/WEB.md) | covers |
| `src/gateway/covers.py` | Loan covers: metadata ISBN + exact VÖBB match, IGDB game covers, image cache (docs/COVERS.md) | service, discovery, books |
| `src/gateway/poller.py` | Background polling (marked BACKGROUND) | service |
| `tests/fixtures/adis/` | Real, anonymised VÖBB pages | |

`src/voebb` and `src/books` must never import from `gateway` (or each other) - they are reusable.

## Hard rules (do not break - see docs/TRAFFIC_POLICY.md)

1. **Every request to voebb.de goes through `AdisSession._request` → `Throttle.slot()`.**
   No other httpx client, no `requests`, no browser, no "quick test" bypass.
2. **Never auto-retry non-idempotent POSTs** (login, renew, reserve). Pass `idempotent=False`.
3. **Never loop on errors.** Failures feed the circuit breaker; respect `TrafficLimited`.
4. Before a multi-step flow, call `throttle.check(n)` so it cannot die halfway.
5. Reads in MCP/REST go through `VoebbService._cached()`. New data types get a TTL.
6. Background work runs with `BACKGROUND.set(True)` (limited to `background_share`).
7. **No personal data in the repo.** Account pages must be anonymised before they become fixtures.
8. Credentials only from env/secrets; never log them, never return them from a tool.
9. **Money:** orders/reservations never happen without `dry_run=False` + `VOEBB_ALLOW_ORDER`,
   respect fee/daily caps, the final POST is never retried, and nothing in the poller orders.
10. Metadata providers have their own limiters; discovery may call VÖBB at most
    `discovery_voebb_checks` times per call.

## Conventions

- Parsers: header-driven column lookup, raise `ParseError` when the screen is right but
  content unreadable. Every parser gets a fixture test. Identify screens via
  `Page.screen_name` (the `<h1>Aktuelle Seite: …</h1>`), not `<title>`.
- Library models are frozen dataclasses (no pydantic in `src/voebb`).
- Errors: raise the most specific `voebb.errors` class; the MCP layer turns them into
  actionable `ToolError` text, the REST layer into status codes (`api.install_error_handlers`).
- Web UI text: always `_()` / `ngettext()` + entries in `locales/de.json` and `sk.json`
  (tests/test_i18n.py enforces it). English source text is the key.
- MCP tools: return `as_of`, accept `refresh`, set `ToolAnnotations`; writes default to dry-run.
  Checklist in `docs/MCP_TOOLS.md`.
- Tests: `respx` for HTTP, fixtures for HTML, `FakeClient` (tests/test_gateway.py) for the service.
- Readers vs cards (docs/READERS.md): wishlist, read marks and followed authors belong to
  readers (`service.resolve_reader()`, ids = card names for the seeded ones, branches via
  `service.reader_branches()`); loans, renewals and orders belong to cards.
- Accounts (docs/MULTI_ACCOUNT.md): per-person service methods take `account=""` (= default
  card) and call `service.resolve()`; per-person cache keys are `<kind>:<account>`; per-person
  tables key on `account`. Catalogue data (search, items) is shared. All cards share one Throttle.

## How to add support for a new VÖBB screen (e.g. reservations)

1. `scripts/trace.py account` → find the link (`page.find_link("Vormerkungen")`), extend the
   script to click it, save the page.
2. Anonymise → `tests/fixtures/adis/reservations.html`, add a row to the fixture README.
3. Model in `models.py`, parser in `parsers.py` + test, flow in `client.py` + respx test
   (note its request cost in the client docstring).
4. Service method with cache key + TTL setting in `config.py`.
5. MCP tool + REST route + docs (`MCP_TOOLS.md`, `HOME_ASSISTANT.md`).

## Current state / next up

See `docs/ROADMAP.md`. Order of work:

1. **M2 deploy** – image published to ghcr on every push to main; homelab runbook in docs/DEPLOYMENT.md (ROADMAP M2).
2. M4 order flow (docs/PICKUP.md), M6 discovery live verification (docs/DISCOVERY.md).
   M7 games index is built (docs/GAMES.md "As built"); game covers come from IGDB
   (optional, docs/COVERS.md "Game covers"), live matching not verified yet.

Stubs that raise `NotSupportedYet` (→ HTTP 501 / friendly ToolError): `VoebbClient.reservations`.
`VoebbClient.order` walks the live order form (fixture `order_form.html`); the page after the
final "Weiter" is not captured yet, so `placed` is inferred and verified via account counters.

## Gotchas

- FastMCP's session manager only starts if our lifespan enters `mcp_app.lifespan` (done in `app.py`).
- MCP host guard is forced on (`host_origin_protection=True`); new public hostnames go in
  `VOEBB_PUBLIC_HOSTS`, otherwise clients get HTTP 421.
- httpx: we url-encode form bodies ourselves (`content=`) to keep repeated fields ordered.
- aDIS signals an expired session by serving the start page (no error) → `SessionExpired`.
- Redirects are followed by hand in `AdisSession._request`: every hop takes its own
  `Throttle.slot()` (budget and gap); a 307/308 on a non-idempotent POST is refused, not replayed.
