# voebb-gateway

**Your household's Berlin library cards in one place.** voebb-gateway is a small self-hosted
service for the **VÖBB** (Verbund der Öffentlichen Bibliotheken Berlins). It shows the loans
of every card in the family, renews them, packs the bag for the next trip to the library,
tells you when a wished-for book is on the shelf, and lets **Claude** (via MCP) and
**Home Assistant** (via REST) do the same. One container, one SQLite file, and a strict
traffic guard, so it stays polite to voebb.de.

<p align="center">
  <img src="docs/screenshots/phone-loans.webp" width="200" alt="Loans of three cards grouped into overdue, this week and later">
  <img src="docs/screenshots/phone-visit.webp" width="200" alt="Visiting a library: what to return there, packed into the bag">
  <img src="docs/screenshots/phone-wishlist.webp" width="200" alt="Wishlist by reader with ON THE SHELF and LENT stamps">
  <img src="docs/screenshots/phone-pickup-dark.webp" width="200" alt="Pick up tab in dark mode with the pickup code">
</p>

Drawn as **paper and ink**: lists on torn-edge sheets, statuses as rubber stamps, shelf marks
like spine labels, in light and dark. On a phone it behaves like an app (tab bar, swipe-down
sheets, native page transitions); on a desktop a rail and a `/` search palette. What is new in
each version: [CHANGELOG.md](CHANGELOG.md).

> Unofficial, personal-use project. Not affiliated with VÖBB or a|S|tec.
> All screenshots show the built-in [demo](#try-the-demo) with invented people and books.

## Features

**For the household (web app at `/`: the app at `/app`, the old pages still at `/web`)**

- **Loans for several cards**: one list for the whole family, grouped into Overdue / This week
  / Later, each loan tagged with its card, with covers, due dates, stamps (CAN'T RENEW, IN THE
  BAG), chips per card and filters (branch, media type). As a list or a bookcase of covers;
  games show their console (SWITCH, PS5) on the cover.
- **Renewals**: "Check renewals" asks VÖBB first what can be renewed, then you confirm per loan.
- **Visit a library**: pick the branch you are going to and get three tabs. **Return**: what
  was borrowed there, with the **shelf mark** as a spine label; tap to pack it into the bag
  (kept on the server for 3 days, so one phone packs and another checks), plus return fees
  for loans from other branches and a note when the service desk is needed (games, Tonies).
  **Find**: wishlist titles on that library's shelves, in its Magazin (order to the pickup
  shelf) or lent. **Pick up**: what is waiting, with each card's pickup code.
- **Wishlist and availability alerts**: wishes per person, watched at that person's favourite
  libraries. The background poller checks them in rotation and alerts you (Home Assistant
  webhook or ntfy) when one becomes available. A book VÖBB doesn't have yet can be wished
  for too ("tell me when the library gets it").
- **Search and item pages**: catalogue search, copies per branch with shelf marks and
  distances, split into "on the shelf at your libraries" and "only at other libraries", plus a
  pickup plan with VÖBB's fees.
- **Reading**: what each reader has read (with the date, if known) and a strip of everything
  borrowed before; returned books ask "who read it?".
- **Games**: every console and board game at your libraries, with platform tiles.
- **Discover and Series**: book search in the German National Library and Open Library (costs
  no VÖBB requests), similar books, followed authors with weekly new-release alerts, and a
  series overview that marks which volumes are on loan, on the shelf nearby, or missing.
- **Libraries**: every VÖBB branch, nearest first, next to a paper-style map, with today's
  opening state and the week's hours. Service-desk hours are tracked too, because many branches are
  open longer than they are staffed (Open Library).
- **Phone first, like an app**: a bottom tab bar (Loans, Visit, Wishlist, Search, More), a
  swipe-down More sheet, 44 px tap targets, push/back page transitions, prefetching, offline
  mode as an installable PWA. Server-rendered with a little htmx; the core flows also work
  without JavaScript.
- **Desktop**: a collapsible rail and a `/` (or Ctrl+K) palette to jump anywhere or search.
- **English, German and Slovak**, switchable on every page.
- **Login with OIDC** (for example Pocket ID, with a group check), or no login on the home
  network for a kitchen tablet.

**For assistants and automations**

- **MCP server for Claude** (`/mcp`, Streamable HTTP): about 25 tools for loans, renewals
  (dry run first), search, wishlist, pickup planning, book discovery, series and reading
  history - including saving a whole photographed reading log with dates (`mark_read_bulk`). See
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

| Loans as a bookcase | Visit: return, with the bag |
|---|---|
| ![Loan cards with covers, due-date stamps and console badges](docs/screenshots/desktop-loans-cards.webp) | ![Return tab: still to pack with shelf marks, the bag on the right](docs/screenshots/desktop-visit.webp) |
| **Search** | **Wishlist** |
| ![Search results with format chips, availability and wishlist hearts](docs/screenshots/desktop-search.webp) | ![Wishlist cards by reader with stamps](docs/screenshots/desktop-wishlist.webp) |
| **Series** | **Libraries** |
| ![A series with READ, ON LOAN and NEXT stamps](docs/screenshots/desktop-series.webp) | ![Branches nearest first beside a paper-style map](docs/screenshots/desktop-libraries.webp) |
| **`/` palette** | **Status, dark** |
| ![Search palette over the cards page](docs/screenshots/desktop-palette.webp) | ![Request budget ring and 14-day chart in dark mode](docs/screenshots/desktop-status-dark.webp) |

On a phone:

<p>
  <img src="docs/screenshots/phone-item.webp" width="200" alt="Item page with copies per library">
  <img src="docs/screenshots/phone-more.webp" width="200" alt="The More sheet above the tab bar">
  <img src="docs/screenshots/phone-loans-dark.webp" width="200" alt="Loans as cover cards in dark mode">
</p>

## Quick start

The image is public: `ghcr.io/puco/voebb-gateway:latest` (amd64) is the newest release;
`:0.2.0` pins one. `:main` follows every push to `main`. Run exactly one instance per set of
cards.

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
npm --prefix frontend ci && npm --prefix frontend run build   # the new app (Node 24)
uv run python scripts/demo.py            # http://localhost:8097/ (old pages: /web/)
```

The demo invents a household (Anna, Ben, Lea) with loans, wishes, a half-packed bag and
a book series, and replaces VÖBB, the metadata services and the cover images with in-memory
fakes. Only the Libraries map loads tiles from OpenStreetMap. `scripts/screenshots.py`
re-creates the pictures in `docs/screenshots/` from it.

## Development

```bash
uv sync
uv run pytest -q                          # offline tests (fixtures, respx)
uv run pytest -m ui                       # Playwright: every page, phone + desktop, light + dark
uv run ruff check . && uv run ruff format .
cp .env.example .env                      # card number, password, VOEBB_API_TOKEN
uv run python -m gateway                  # or the uvicorn --reload command in docs/WEB.md
npx @modelcontextprotocol/inspector       # connect to http://localhost:8080/mcp with the header
```

Rules for working on the code (for humans and coding agents) are in [CLAUDE.md](CLAUDE.md);
the docs are indexed in [docs/README.md](docs/README.md).

## Status

Version **0.2.0** ([CHANGELOG](CHANGELOG.md)), running in a homelab against the live site:
several cards, loans and renewals, search and item pages, Visit with the bag and Magazin
orders, wishlist with alerts, reading log, discovery, series, games, MCP and REST (about 360
offline tests plus Playwright checks). Next: game covers, then reservations. See
[docs/ROADMAP.md](docs/ROADMAP.md); releases are made as in [docs/RELEASING.md](docs/RELEASING.md).

## Credits

Built on the protocol work of [voebb-sync](https://github.com/s-messing/voebb-sync) (MIT) and
[home-assistant-voebb](https://github.com/mrueg/home-assistant-voebb) (Apache-2.0), including
their anonymised page fixtures (see [NOTICE](NOTICE)). Branch locations and opening hours
come from OpenStreetMap (ODbL); the map uses the bundled Leaflet (BSD-2).

MIT licensed.
