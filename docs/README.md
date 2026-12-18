# Documentation

Start with the [project README](../README.md) for what the gateway does. Working on the code:
[CLAUDE.md](../CLAUDE.md) (rules and conventions) and then [ARCHITECTURE.md](ARCHITECTURE.md).

## Reading order

| If you want to … | read |
|---|---|
| run it | [DEPLOYMENT.md](DEPLOYMENT.md) → [WEB.md](WEB.md) (login) → [MCP_TOOLS.md](MCP_TOOLS.md) / [HOME_ASSISTANT.md](HOME_ASSISTANT.md) |
| understand it | [ARCHITECTURE.md](ARCHITECTURE.md) → [TRAFFIC_POLICY.md](TRAFFIC_POLICY.md) → [ADISWEB.md](ADISWEB.md) |
| change the code | [../CLAUDE.md](../CLAUDE.md) → the doc of the feature below → [ROADMAP.md](ROADMAP.md) |

## All documents

**Using and running**

| Doc | What it covers |
|---|---|
| [RELEASING.md](RELEASING.md) | how a release is made: version, CHANGELOG, tag, image tags, GitHub release |
| [DEPLOYMENT.md](DEPLOYMENT.md) | deployment contract (image, port, volume, health check, env, network) and a runbook with verification steps |
| [WEB.md](WEB.md) | the household web app: OIDC login, every page (Loans, Trip, In the library, Libraries, …), phone layout, languages, local development, demo |
| [MCP_TOOLS.md](MCP_TOOLS.md) | MCP tool catalogue for Claude, costs per tool, rules for new tools |
| [HOME_ASSISTANT.md](HOME_ASSISTANT.md) | RESTful sensors and `rest_command` (ready-made package), gateway → HA alerts, barcode scan, Assist via the MCP Client integration |
| [MULTI_ACCOUNT.md](MULTI_ACCOUNT.md) | several family cards: settings, per-card overrides, storage, as built |
| [READERS.md](READERS.md) | readers vs cards vs logins: wishes and reading per person, Household and Reading pages |
| [SPA_API.md](SPA_API.md) | JSON API under `/web/api` for the coming React SPA: auth/CSRF, routes, jobs, the event stream (SSE), migration notes |

**How it works**

| Doc | What it covers |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | components, layers, request lifecycle, sessions, state, design decisions |
| [TRAFFIC_POLICY.md](TRAFFIC_POLICY.md) | limits, budget, circuit breaker, cache TTLs, expected daily footprint on voebb.de |
| [ADISWEB.md](ADISWEB.md) | what we know about the aDIS/BMS protocol behind voebb.de |
| [PICKUP.md](PICKUP.md) | pickup planner, VÖBB fees, order safety rules |
| [DISCOVERY.md](DISCOVERY.md) | metadata providers (DNB, Open Library, Google Books), ISBN matching, followed authors, series |
| [COVERS.md](COVERS.md) | cover thumbnails for loans: metadata ISBN plus exact edition via VÖBB, image cache |

**Plans**

| Doc | What it covers |
|---|---|
| [ROADMAP.md](ROADMAP.md) | milestones, what is done, what is next, open questions |
| [GAMES.md](GAMES.md) | design for Switch games availability lists (not built yet) |

**Design**

| File | What it is |
|---|---|
| [DESIGN.pen](DESIGN.pen) | UI design (Pencil / pen.dev): tokens, controls, desktop and phone screens. Open it in pen.dev; the file is encrypted, so do not edit it as text. |
| [screenshots/](screenshots/) | screenshots of the demo (invented data), made by `scripts/screenshots.py` |

## Screenshots

All pictures in `screenshots/` come from the demo (`uv run python scripts/demo.py`), which
invents the people, books and shelf marks and never contacts VÖBB. Never take screenshots of
a gateway with real cards for the repository: loans and names are personal data.

| Phone | Desktop |
|---|---|
| `phone-loans.png`, `phone-loans-filter.png`, `phone-trip.png`, `phone-in-the-library.png`, `phone-item.png`, `phone-more.png` | `desktop-loans.png`, `desktop-loans-cards.png`, `desktop-trip.png`, `desktop-in-the-library.png`, `desktop-series.png`, `desktop-libraries.png`, `desktop-libraries-map.png`, `desktop-status.png` |
