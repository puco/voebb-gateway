# Roadmap

Status legend: ✅ done in the scaffold · ⬜ to do

## M0 – Scaffold ✅

- ✅ `voebb` library: throttle (gap, budget, background share, breaker, persisted), async aDIS
  session, parsers for start/login/account/loans/search, client flows (search, account, renew),
  respx flow tests against real anonymised pages
- ✅ Gateway: config, bearer auth, SQLite cache/wishlist/events, service (single-flight, stale
  fallback, refresh guard), MCP tools, REST API, poller, notifier
- ✅ Docker, compose (+ cloudflared), HA package, CI, docs

## M1 – Make it work against the live site ⬜ (start here)

- ⬜ `uv run python scripts/trace.py search "Kafka"` – confirm search still matches fixtures
- ⬜ `scripts/trace.py item AK03318824` → save as `tests/fixtures/adis/item.html`
- ⬜ Implement `parsers.parse_item_detail` (bibliographic data + holdings table, header-driven)
  and replace `test_item_detail_not_implemented_yet` with real tests
- ⬜ Run `scripts/trace.py account` with your card; compare with fixtures; anonymise and add any
  differences as new fixtures
- ⬜ `pytest -m live` once; check `requests sent` matches the cost table in `client.py`
- ⬜ Decide User-Agent (honest default vs. browser UA) after first live runs

## M2 – Deploy ⬜

- ⬜ Push repo to GitHub, let `docker.yml` build the image (verify the Dockerfile builds - it was
  written but not built in the scaffold environment)
- ⬜ Compose on the homelab, tunnel, `VOEBB_PUBLIC_HOSTS`
- ⬜ Add as Claude custom connector; try the three example conversations in `MCP_TOOLS.md`
- ⬜ Watch `requests_today` for a week; tune TTLs / poll times

## M3 – Home Assistant ⬜

- ⬜ Install `deploy/homeassistant/voebb.yaml`, fix entity ids, test webhook alerts
- ⬜ Verify whether HA's MCP Client integration supports static header auth (see HOME_ASSISTANT.md)
- ⬜ Dashboard card (loans list from `sensor.vobb_loans` attributes)

## M4 – More account features ⬜

- ⬜ Reservations list (`Vormerkungen`) + fees (`Gebührenkonto`): trace → fixture → parser → tool
- ⬜ Check for an account "Merkliste" and optionally sync it into the wishlist
- ⬜ `reserve_item` (opt-in, dry-run first, show fee)
- ⬜ Use the wishlist's `available_since` for "still available?" hints

## M5 – Hardening & sharing ⬜

- ⬜ OAuth (FastMCP auth provider) instead of static token
- ⬜ Multiple cards (family): per-account credentials, one shared throttle
- ⬜ HA add-on packaging / custom integration on top of the REST API
- ⬜ Daily "canary" parse of a known catalogue page → `parse_error` alert before you notice
- ⬜ Metadata enrichment from DNB / Open Library instead of extra VÖBB requests
- ⬜ Write to VÖBB about the project; ask about an official API

## Open questions

- aDIS session idle timeout? (tune `VOEBB_SESSION_REUSE_SECONDS`)
- Does VÖBB treat datacenter IPs or non-browser User-Agents differently?
- Exact availability labels in result lists beyond "Verfügbar" / "siehe Vollanzeige"
- E-media (Onleihe / other "Digitale Angebote") – in scope at all?
