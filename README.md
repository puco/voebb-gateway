# voebb-gateway

**Your household's Berlin library cards in one place.** voebb-gateway is a small self-hosted
service for the **VÖBB** (Verbund der Öffentlichen Bibliotheken Berlins). It shows the loans
of every card in the family, renews them, packs the bag for the next trip to the library,
tells you when a wished-for book is on the shelf, and lets **Claude** (via MCP) and
**Home Assistant** (via REST) do the same. One container, one SQLite file, and a strict
traffic guard, so it stays polite to voebb.de.

<p align="center">
  <img src="docs/screenshots/phone-loans.png" width="240" alt="Loans as cover cards on a phone">
  <img src="docs/screenshots/phone-trip.png" width="240" alt="Trip to a library: what to return there, with the bag">
  <img src="docs/screenshots/phone-in-the-library.png" width="240" alt="Wishlist titles on a shelf, grouped by library">
</p>

> Unofficial, personal-use project. Not affiliated with VÖBB or a|S|tec.
> All screenshots show the built-in [demo](#try-the-demo) with invented people and books.

## Features

**For the household (web app at `/web`)**

- **Loans for several cards**: one list for the whole family, each loan tagged with its card,
  with cover thumbnails, due-date badges (red overdue, orange within 3 days), sorting and
  filters (card, branch, media type). Shown as a compact list or as a "bookcase" of covers.
- **Renewals**: "Check renewals" asks VÖBB first what can be renewed, then you confirm per loan.
- **Trip to the library**: pick the branch you are going to. Everything borrowed there shows
  up as cover cards with the **shelf mark** as a spine label, sorted the way the shelves are.
  Tap a card to pack it into the bag (with undo). The bag lives on the server for 3 days, so
  you can pack on one phone and check on another. Loans from other branches can come along,
  and the page adds up the return-transport fees. It also says whether the service desk is
  staffed and which items need it (games, Tonies, laptops).
- **In the library**: reservations ready for pickup per card (with the pickup code), and
  wishlist titles that are on a shelf right now, grouped by branch with today's hours.
- **Wishlist and availability alerts**: wishes per person, watched at that person's favourite
  libraries. The background poller checks them in rotation and alerts you (Home Assistant
  webhook or ntfy) when one becomes available. A book VÖBB doesn't have yet can be wished
  for too ("tell me when the library gets it").
- **Search and item pages**: catalogue search, copies per branch with shelf marks and
  distances, split into "on the shelf at your libraries" and "only at other libraries", plus a
  pickup plan with VÖBB's fees.
- **Discover and Series**: book search in the German National Library and Open Library (costs
  no VÖBB requests), similar books, followed authors with weekly new-release alerts, and a
  series overview that marks which volumes are on loan, on the shelf nearby, or missing.
- **Libraries**: every VÖBB branch, nearest first, as a list or a map, with today's opening
  state and the week's hours. Service-desk hours are tracked too, because many branches are
  open longer than they are staffed (Open Library).
- **Phone first**: a bottom tab bar (Loans, Trip, In the library, Search, More), bottom sheets
  for filters, finger-sized buttons, no sideways scrolling at 390 px. Server-rendered; the
  core flows also work without JavaScript.
- **English, German and Slovak**, switchable on every page.
- **Login with OIDC** (for example Pocket ID, with a group check), or no login on the home
  network for a kitchen tablet.

**For assistants and automations**

- **MCP server for Claude** (`/mcp`, Streamable HTTP): about 20 tools for loans, renewals
  (dry run first), search, wishlist, pickup planning, book discovery and series. See
  [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md).
- **REST API for Home Assistant** (`/api/v1`): sensors for loans, next due date, items ready
  for pickup and wishlist hits, per person or for the whole family. A ready-made HA package
  is in `deploy/homeassistant/`. See [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md).

**Polite to VÖBB by design**

VÖBB has no public API. The gateway drives the aDIS/BMS web catalogue over plain HTTP (no
browser), through one throttle shared by every card and every client: one request at a time,
a few seconds apart, a daily budget with a smaller share for background work, a circuit
breaker, and an aggressive cache with stale fallback. Orders and other actions that cost
money are off unless you switch them on. Details: [docs/TRAFFIC_POLICY.md](docs/TRAFFIC_POLICY.md).

```
Claude ──HTTPS/tunnel──┐
HA sensors / Assist ───┼─► voebb-gateway ─► cache ─► throttle ─► voebb.de
web app (phone, PC) ───┤        │
poller (due, wishlist) ┘        └─► HA webhook / ntfy alerts
```

## Screenshots

| Loans (desktop list) | Trip to a library: still to find + bag |
|---|---|
| ![Loans of three cards as a list with covers, due dates, card and branch](docs/screenshots/desktop-loans.png) | ![Trip page with service-desk notice, cover cards with shelf marks and the bag panel](docs/screenshots/desktop-trip.png) |
| **In the library** | **Series overview** |
| ![Ready for pickup per card and wishlist titles on a shelf by branch](docs/screenshots/desktop-in-the-library.png) | ![A series with volumes on loan, on the shelf, lent or elsewhere](docs/screenshots/desktop-series.png) |
| **Libraries** | **Libraries map** |
| ![All branches nearest first with opening state and service-desk notice](docs/screenshots/desktop-libraries.png) | ![Map of all VÖBB branches](docs/screenshots/desktop-libraries-map.png) |

On a phone:

<p>
  <img src="docs/screenshots/phone-more.png" width="200" alt="The More sheet above the tab bar">
  <img src="docs/screenshots/phone-loans-filter.png" width="200" alt="Sort and filter as a bottom sheet">
  <img src="docs/screenshots/phone-item.png" width="200" alt="Item page with copies per branch">
</p>

## Quick start

The image is public: `ghcr.io/puco/voebb-gateway:latest` (amd64, rebuilt on every push to
`main`). Run exactly one instance per set of cards.

```bash
# in a directory with this repo's compose.yaml, and .env.example copied to .env:
# edit .env: your card(s), VOEBB_API_TOKEN=$(openssl rand -hex 32), VOEBB_CONTACT, ...
mkdir data && sudo chown 10001 data           # the container runs as uid 10001
docker compose up -d                          # gateway on 127.0.0.1:8080
docker compose --profile tunnel up -d         # + Cloudflare Tunnel for Claude on the go
curl -H "Authorization: Bearer $VOEBB_API_TOKEN" localhost:8080/api/v1/status
```

Several cards (one per family member):

```env
VOEBB_ACCOUNTS=anna,ben                       # first = default
VOEBB_ACCOUNT_ANNA_CARD=...
VOEBB_ACCOUNT_ANNA_PASSWORD=...
VOEBB_ACCOUNT_BEN_CARD=...
VOEBB_ACCOUNT_BEN_PASSWORD=...
VOEBB_ACCOUNT_BEN_DISPLAY_NAME=Ben
VOEBB_ACCOUNT_BEN_PREFERRED_BRANCHES=Pankow: Bibliothek am Wasserturm
```

Then:

- **Web app**: set the OIDC variables (or `VOEBB_WEB_NO_LOGIN` for the LAN), see
  [docs/WEB.md](docs/WEB.md).
- **Claude**: add `https://<your-host>/mcp` as a custom connector with the bearer token, see
  [docs/MCP_TOOLS.md](docs/MCP_TOOLS.md).
- **Home Assistant**: [docs/HOME_ASSISTANT.md](docs/HOME_ASSISTANT.md).

[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) is the full deployment contract and runbook (port,
volume, health check, env, network, verification), written so an infrastructure agent can
follow it.

## Try the demo

No library card needed, and no request leaves your machine:

```bash
uv sync
uv run python scripts/demo.py            # http://localhost:8097/web/
```

The demo invents a household (Anna, Ben, Lea) with loans, wishes, a half-packed trip bag and
a book series, and replaces VÖBB, the metadata services and the cover images with in-memory
fakes. Only the Libraries map loads tiles from OpenStreetMap. `scripts/screenshots.py`
re-creates the pictures in `docs/screenshots/` from it.

## Development

```bash
uv sync
uv run pytest -q                          # offline tests (fixtures, respx)
uv run ruff check . && uv run ruff format .
cp .env.example .env                      # card number, password, VOEBB_API_TOKEN
uv run python -m gateway                  # or the uvicorn --reload command in docs/WEB.md
npx @modelcontextprotocol/inspector       # connect to http://localhost:8080/mcp with the header
```

Rules for working on the code (for humans and coding agents) are in [CLAUDE.md](CLAUDE.md);
the docs are indexed in [docs/README.md](docs/README.md).

## Status

Working against the live site: several cards, loans and renewals, catalogue search and
item pages, wishlist with alerts, pickup planner, discovery, series, the web app with Trip
and In the library, MCP and REST (230 offline tests). Next: the homelab deployment (M2),
then ordering and reservations (M4). See [docs/ROADMAP.md](docs/ROADMAP.md).

## Credits

Built on the protocol work of [voebb-sync](https://github.com/s-messing/voebb-sync) (MIT) and
[home-assistant-voebb](https://github.com/mrueg/home-assistant-voebb) (Apache-2.0), including
their anonymised page fixtures (see [NOTICE](NOTICE)). Branch locations and opening hours
come from OpenStreetMap (ODbL); the map uses the bundled Leaflet (BSD-2).

MIT licensed.
