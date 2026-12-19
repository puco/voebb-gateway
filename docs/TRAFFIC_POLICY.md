# Traffic policy

**Goal: the gateway should never look different from one person using the website now and
then.** robots.txt disallows the session paths we need, VÖBB is public infrastructure, and if
anything gets blocked it is your library card / IP. These rules are enforced in code
(`voebb/throttle.py`, `gateway/service.py`) - not just documented.

## Enforced limits

| Rule | Default | Setting |
|---|---|---|
| Concurrency | 1 request at a time, globally; a person's request (not background) waiting for the slot goes before waiting background requests, and a background request still waiting out the gap gives way to it. The gap applies to whoever goes first. | – |
| Loan covers (exact-edition matching, background) | ≤ 20 requests/day; images never from voebb.de (docs/COVERS.md) | `VOEBB_COVERS_VOEBB_DAILY_REQUESTS` |
| Followed series shelf poll (background) | ≤ 30 HTTP requests/day, including redirects and retries, within the background share | `VOEBB_SERIES_POLL_DAILY_REQUESTS` |
| Gap between requests | 2.5 s + 0–1 s jitter | `VOEBB_MIN_INTERVAL_SECONDS`, `VOEBB_JITTER_SECONDS` |
| Daily budget (Berlin midnight reset) | 300 HTTP hits. Each redirect uses its own slot and gap. | `VOEBB_DAILY_BUDGET` |
| Background share (poller, wishlist) | 70 % of budget | `VOEBB_BACKGROUND_SHARE` |
| Circuit breaker | 3 consecutive failures → pause 5 min, doubling up to 6 h; `Retry-After` honoured | – |
| Auto-retry | only idempotent navigation, max 2, never login/renew/reserve | – |
| 403 / other 4xx | never retried, counts as failure | – |
| Refresh guard | `refresh=true` within 2 min of a live fetch serves cache | `MIN_REFRESH_SECONDS` |
| Budget/breaker state | persisted, survives restarts | `data/throttle.json` |

When limited, the gateway serves **stale cache with a warning** (up to 7 days) instead of failing.

## Cache TTLs

| Data | TTL | Why |
|---|---|---|
| Account (loans, counters) | 12 h, expired after a renew | changes mostly when *you* act |
| Search results | 1 h | catalogue changes slowly |
| Followed volume with no catalogue match | 7 days (`VOEBB_SERIES_NO_MATCH_DAYS`) | catalogue misses recheck less often than holdings |
| Item availability | 30 min | changes on check-in |

## Expected daily footprint (estimate - measure via `/api/v1/status`)

Per-flow costs measured live on 2026-12-11 (`pytest -m live -s`): search 3, item 2,
fresh login + loans 9. Every aDIS form step is a POST plus a redirect.

| Source | Requests/day |
|---|---|
| Account poll 2×/day (fresh login + loans = 9) | ~18 |
| Wishlist: 20 items × 1 check/day (opening hours only, ≥ 24 h apart) × 2, plus "Check now" on the visit page | ~40 |
| Interactive: 10 searches (3) + 10 item lookups (2) | ~50 |
| Branch directory, weekly (3) | < 1 |
| **Total** | **~150** |

**Watching the real numbers:** the throttle keeps the last 30 days (total and background share)
in its state file. `/web/status` draws them as bars (interactive vs. background, full width =
daily budget); `/api/v1/status` and the MCP `gateway_status` tool return `requests_today`,
`background_today` and `requests_by_day`; `/healthz` has today's count for an uptime monitor.
Response times: `AdisSession._exchange` reports every answered request's duration to
`Throttle.record_latency()`; the last 200 stay in memory (not in the state file) and come out as
`latency_ms` (median, p95) next to `uptime_seconds` on the same endpoints and on `/web/status`.

**Daily canary** (`poller._canary_loop`, `service.canary`): at `VOEBB_CANARY_TIME` (06:50) one
search (`VOEBB_CANARY_QUERY`) and one item page (`VOEBB_CANARY_ITEM`) are read live - about 5
background requests - and checked for ids, titles and copies with a branch. A parse failure
becomes a `canary_failed` event plus a notification (ntfy / HA webhook) and shows on
`/web/status` (with a "Check now" button); traffic limits and network errors count as skipped.
**Opt-in** (`VOEBB_CANARY_ENABLED=true`): it is meant for whoever maintains the parsers. Other
installs rely on a new release when VÖBB changes and don't need to ping VÖBB daily; the
"Check now" button on `/web/status` works either way.

## Other services (discovery)

DNB, Open Library and Google Books are separate APIs with their own published limits. Each has
its own limiter (≥ 1 s between requests, daily cap 2000) and a 30-day cache, and they never use
the VÖBB budget. Discovery may trigger at most `VOEBB_DISCOVERY_VOEBB_CHECKS` (3) VÖBB searches
per call. Open Library asks for an identifying User-Agent with contact → set `VOEBB_CONTACT`.

## Be a good citizen

- Set `VOEBB_CONTACT` so the User-Agent carries a way to reach you.
- Live tests (`pytest -m live`) by hand only; CI never touches voebb.de.
- Consider writing to VÖBB once about what you're doing, and ask whether an official API exists
  or is planned. If they object, stop.
- Prefer other sources for metadata (DNB, Open Library) over extra VÖBB detail pages.
