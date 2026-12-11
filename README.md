# voebb-gateway

Self-hosted gateway for your **VÖBB** library account (Verbund der Öffentlichen Bibliotheken
Berlins): an **MCP server** for Claude and a small **REST API** for Home Assistant, with
background checks for due dates and a wishlist that alerts you when a title is on the shelf.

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
search, wishlist, MCP + REST + poller, 48 offline tests against real anonymised VÖBB pages.
**Item detail parsing (per-branch availability) is the next step** – see
[docs/ROADMAP.md](docs/ROADMAP.md) M1.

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

`docker compose --profile tunnel up -d` on your homelab, then add
`https://voebb.<your-domain>/mcp` as a custom connector in Claude with the header
`Authorization: Bearer <token>`. Details: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
Home Assistant: [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md).

## Docs

| | |
|---|---|
| [CLAUDE.md](CLAUDE.md) | rules & conventions for working on the code (humans and coding agents) |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components, request lifecycle, decisions |
| [docs/ADISWEB.md](docs/ADISWEB.md) | what we know about the aDIS protocol on voebb.de |
| [docs/TRAFFIC_POLICY.md](docs/TRAFFIC_POLICY.md) | limits, TTLs, expected footprint |
| [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md) | tool catalogue and rules for new tools |
| [docs/ROADMAP.md](docs/ROADMAP.md) | milestones and open questions |

## Credits

Built on the protocol work of [voebb-sync](https://github.com/s-messing/voebb-sync) (MIT) and
[home-assistant-voebb](https://github.com/mrueg/home-assistant-voebb) (Apache-2.0), including
their anonymised page fixtures. See [NOTICE](NOTICE).

MIT licensed.
