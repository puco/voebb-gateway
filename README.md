# voebb-gateway

Self-hosted gateway for your **VÖBB** library account (Verbund der Öffentlichen Bibliotheken
Berlins): an **MCP server** for Claude and a small **REST API** for Home Assistant, with
background checks for due dates, a wishlist that alerts you when a title is on the shelf,
a pickup planner for your preferred branches, and book discovery via open bibliographic
data (German National Library, Open Library).

VÖBB has no public API. The gateway drives the aDIS/BMS web catalogue over plain HTTP (no
browser) through a strict traffic guard: one request at a time, a few seconds apart, a daily
budget, a circuit breaker, and an aggressive cache.

> Unofficial, personal-use project. Not affiliated with VÖBB or a|S|tec.

```
Claude ──HTTPS/tunnel──┐
HA sensors / Assist ───┼─► voebb-gateway ─► cache ─► throttle ─► voebb.de
poller (due, wishlist) ┘        └─► HA webhook / ntfy alerts
```

## Status

Scaffold with working core: login, account & loans, renew (incl. dry-run check), catalogue
search (with ISBNs), wishlist, pickup planner, discovery (DNB / Open Library), reading history,
followed authors, MCP + REST + poller – 87 offline tests. **Next:** item detail parsing (M1),
then multiple named accounts (M2.5) – see [docs/ROADMAP.md](docs/ROADMAP.md).

## Quick start (development)

```bash
uv sync
uv run pytest -q
cp .env.example .env    # card number, password, VOEBB_API_TOKEN=$(openssl rand -hex 32)
uv run python -m gateway
curl -H "Authorization: Bearer $VOEBB_API_TOKEN" localhost:8080/api/v1/status
npx @modelcontextprotocol/inspector   # connect to http://localhost:8080/mcp with the header
```

## Deploy

Image: `ghcr.io/puco/voebb-gateway:latest` (public, amd64; rebuilt on every push to `main`).
**[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** is the single source for deploying - a
deployment contract (port, volume, health check, single instance, env, network) followed by a
runbook with verification steps; written so an infrastructure agent can follow it.
Home Assistant: [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md). Web app: [docs/WEB.md](docs/WEB.md).

## Docs

| | |
|---|---|
| [CLAUDE.md](CLAUDE.md) | rules & conventions for working on the code (humans and coding agents) |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components, request lifecycle, decisions |
| [docs/ADISWEB.md](docs/ADISWEB.md) | what we know about the aDIS protocol on voebb.de |
| [docs/TRAFFIC_POLICY.md](docs/TRAFFIC_POLICY.md) | limits, TTLs, expected footprint |
| [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md) | tool catalogue and rules for new tools |
| [docs/PICKUP.md](docs/PICKUP.md) | pickup planner, VÖBB fees, order safety |
| [docs/DISCOVERY.md](docs/DISCOVERY.md) | metadata providers, ISBN matching, followed authors |
| [docs/MULTI_ACCOUNT.md](docs/MULTI_ACCOUNT.md) | design for family cards (next milestone) |
| [docs/GAMES.md](docs/GAMES.md) | design for Switch games availability lists |
| [docs/ROADMAP.md](docs/ROADMAP.md) | milestones and open questions |

## Credits

Built on the protocol work of [voebb-sync](https://github.com/s-messing/voebb-sync) (MIT) and
[home-assistant-voebb](https://github.com/mrueg/home-assistant-voebb) (Apache-2.0), including
their anonymised page fixtures. See [NOTICE](NOTICE).

MIT licensed.
