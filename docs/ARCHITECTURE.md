# Architecture

## Goals and constraints

- Use the household's VÖBB cards from **anywhere**: Claude (web, desktop, phone) via MCP,
  Home Assistant via REST, a web app for the family (docs/WEB.md), plus background alerts
  (due dates, wishlist).
- **No official API.** We emulate the aDIS/BMS web UI over plain HTTP. No headless browser:
  small image, fast start, runs on a Pi.
- **Minimal traffic to voebb.de** is a first-class requirement (robots.txt disallows the
  session paths; it is public infrastructure; your card is what gets blocked).
- One household, self-hosted (homelab preferred: residential IP, next to HA, credentials stay
  home). Several cards share one throttle and one budget (docs/MULTI_ACCOUNT.md).

## Components

```mermaid
flowchart LR
  subgraph Clients
    C[Claude custom connector]
    HAS[HA RESTful sensors / rest_command]
    HAA[HA Assist via MCP Client]
  end
  subgraph Gateway["voebb-gateway (1 container)"]
    AUTH[BearerAuthMiddleware]
    MCP["/mcp  FastMCP tools"]
    API["/api/v1  FastAPI"]
    POLL[Poller]
    SVC[VoebbService<br/>cache · single-flight · stale fallback]
    DB[(SQLite<br/>cache · wishlist · events)]
    CLI[VoebbClient<br/>public + account session]
    DISC[DiscoveryService]
    BL[BookLookup<br/>DNB · Open Library · Google]
    THR[Throttle<br/>gap · budget · breaker]
    NOTE[Notifier]
  end
  V[(voebb.de aDIS)]
  HAW[HA webhook / ntfy]

  C -->|HTTPS via tunnel| AUTH
  HAS --> AUTH
  HAA --> AUTH
  AUTH --> MCP & API
  MCP --> SVC
  API --> SVC
  POLL --> SVC
  SVC <--> DB
  SVC --> CLI --> THR --> V
  MCP --> DISC
  API --> DISC
  POLL --> DISC
  DISC --> SVC
  DISC --> BL --> META[(open metadata APIs)]
  SVC --> NOTE --> HAW
```

### Layers

| Layer | Responsibility | Knows about |
|---|---|---|
| `voebb.throttle` | concurrency 1, min gap + jitter, daily budget, background share, circuit breaker, persisted state | nothing else |
| `voebb.session` | aDIS form protocol, `Page` helpers, the only HTTP call site, retry policy | throttle |
| `voebb.parsers` | HTML → models; all selectors | models |
| `voebb.client` | flows (search, item, account, renew), login & session reuse, per-session locks | session, parsers |
| `gateway.service` | caching, TTLs, refresh guard, stale fallback, wishlist logic, alerts | voebb, store, notifier |
| `gateway.mcp_server` / `gateway.api` | protocol adapters, error mapping | service |
| `gateway.poller` | scheduled background work | service |

## Request lifecycle (read)

1. Client calls tool / endpoint → `VoebbService._cached(key, ttl, fetch)`.
2. Fresh cache entry → return (`source="cache"`). **No request.**
3. `refresh=True` within 2 min of the last live fetch → return cache (agent-loop guard).
4. Otherwise acquire the per-key lock (single-flight), re-check cache, call the client.
5. Client takes its session lock, checks the budget for the whole flow, runs the flow.
   Each HTTP exchange: `Throttle.slot()` → wait for gap → send → record success/failure.
6. On `VoebbError`: log + event (+ alert for parse/auth errors). If a cache entry younger
   than `stale_grace` exists, return it with `source="stale"` and a warning; else raise.

**Stale-while-revalidate (opt-in, `swr=True`; the SPA's JSON API, docs/SPA_API.md):** an
expired entry younger than `stale_grace` is returned at once (`source="stale"`,
`refreshing=True`) and one background refresh of that key is started (single-flight,
`BACKGROUND` budget, through the normal path above). A failed refresh is only logged (and
feeds the breaker); that key is not revalidated again for `SWR_RETRY_SECONDS` (5 min).
Every live write of a key (and every expiry after a renewal or an order) is announced to
`VoebbService.listeners`, which turns it into an `invalidate` event for the SPA.

## Sessions

- **Public session** (search, item pages): no login, reused while < `session_reuse_seconds` idle.
- **Account session**: lazy login, reused for follow-up calls (2 requests instead of ~6),
  politely logged out by the poller/housekeeping when idle.
- aDIS expiry is detected (start page / login form instead of the expected screen) →
  one transparent re-login.

## State

| What | Where | Notes |
|---|---|---|
| Throttle counters, breaker | `data/throttle.json` | survives restarts on purpose |
| Cache, wishlist, events | `data/gateway.sqlite3` | WAL mode; back up the `data/` dir |
| Secrets | env / `.env` | never in the DB |

## Decisions (short ADRs)

1. **Python, httpx + bs4/lxml, no browser.** Prior art (voebb-sync, home-assistant-voebb) proved
   plain HTTP works; HA is Python, so `src/voebb` can be reused there.
2. **One container, three faces (MCP, REST, poller) over one service.** One cache, one throttle,
   one budget - no way for HA and Claude to double the traffic.
3. **FastMCP Streamable HTTP, stateless.** Survives restarts and proxies; tools need no
   server→client push.
4. **Static bearer token first, OAuth later.** Claude custom connectors accept static request
   headers; OAuth only matters when other people use the gateway.
5. **Wishlist tracking lives in the gateway, not in an agent.** Deterministic polling + diffing
   is cheap and reliable; the agent curates the list and acts on alerts.
6. **SQLite.** Single user, tiny data, zero ops.
7. **Write actions default to dry-run**; orders are opt-in (`VOEBB_ALLOW_ORDER`) with fee and
   daily caps because they cost money even when not collected.
8. **Discovery uses open metadata, VÖBB only for availability** (docs/DISCOVERY.md). `src/books`
   is a separate package with its own limiters; the VÖBB budget is never spent on enrichment.
9. **Multi-account = many clients, one Throttle** (docs/MULTI_ACCOUNT.md).
