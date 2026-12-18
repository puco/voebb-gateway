# MCP tools

Endpoint: `https://<your-host>/mcp` (Streamable HTTP, stateless).

**Auth:** header `Authorization: Bearer <VOEBB_API_TOKEN>`, or - when
`VOEBB_MCP_OIDC_CLIENT_ID` is set - OAuth 2.1 per the MCP authorization spec (protected
resource metadata at `/.well-known/oauth-protected-resource/mcp`, dynamic client
registration, PKCE), with login delegated to Pocket ID and the same `groups` rule as the web
app. Unauthenticated requests get 401 with a `WWW-Authenticate` header pointing to the
resource metadata. Setup: [DEPLOYMENT.md §6](DEPLOYMENT.md#6-connect-claude); code:
`src/gateway/mcp_auth.py`.

Server instructions (sent on `initialize`) tell the
model about caching, the refresh rule and dry-run-first renewals - see `INSTRUCTIONS` in
`src/gateway/mcp_server.py`.

Several cards: every card-scoped tool takes `account` (an enum of the configured names,
empty = the default card). `get_account` and `renew_loans` also accept `account="all"`
(results grouped by person). Wishes, reading, followed authors and series belong to **readers**
(docs/READERS.md): those tools take `reader` (id or name; empty = the signed-in user with
OAuth, else the default reader; `wishlist_list(reader="all")` for everyone). Catalogue tools
are shared.

| Tool | Annotations | Live cost | Notes |
|---|---|---|---|
| `list_accounts()` | read-only, local | 0 | cards (names, cached loan count / next due) and readers (cards, `you`) |
| `search_catalog(query, formats?, limit=10, refresh=false)` | read-only | 2–5 on cache miss | formats: `book`, `e_book`, `e_audio`, `cd`, `dvd`, `blu_ray`, `console_game`, … |
| `get_item(item_id, refresh=false)` | read-only | 2 on miss | per-branch copies |
| `get_account(account?, refresh=false)` | read-only | 4–9 on miss (per card) | loans with `days_left`, `renewal_blocked`, summary |
| `renew_loans(barcodes?, dry_run=true)` | destructive | 6–11 | dry run = "verlängerbar?" check |
| `wishlist_list()` | read-only, local | 0 | last known availability |
| `wishlist_add(item_id \| isbn/title, author?, note?, branches?, series?, series_number?)` | local write | 0 | checked by the poller; without `item_id` the VÖBB record is looked up in the background; `series` + `series_number` (from `series_overview`) keep a series together in reading order, else read from a VÖBB title |
| `wishlist_remove(item_id)` | local write | 0 | |
| `gateway_status()` | read-only, local | 0 | budget, breaker, uptime, voebb.de latency, recent events |
| `plan_pickup(item_id)` | read-only | 2 on miss | options + fees for preferred branches (docs/PICKUP.md) |
| `order_item(item_id, pickup_branch?, dry_run=true)` | destructive, **costs money** | 3–8 | opt-in `VOEBB_ALLOW_ORDER`, fee & daily caps; flow stubbed until M4 |
| `list_reservations()` | read-only | 4–9 on miss | parser stubbed until M4 |
| `reading_history(limit, reader?)` | read-only, local | 0 | the reader's read marks + loans seen on their cards |
| `mark_read(title, author, isbn, item_id, read_on?, undo, reader?)` | write, local | 0 | "Laura read Momo": shown as a notice in the web app; `read_on` dates it (YYYY-MM-DD, YYYY-MM or YYYY) |
| `mark_read_bulk(books[{title, author, isbn, read_on}], reader?, dry_run=true)` | write, local | 0 | up to 200 books at once, e.g. transcribed from a photo of a paper reading log (Leseausweis); dry run reports new / date added / already marked; adds dates, never removes |
| `book_info(isbn \| title, author)` | read-only | 0 VÖBB | DNB / Open Library metadata, cached 30 d |
| `find_in_voebb(isbn \| title, author)` | read-only | 2–3 on miss | all editions, one VÖBB search |
| `discover_books(query \| author \| subject \| similar_to_isbn, language)` | read-only | ≤ 3×3 | VÖBB check for the top 3 only; `language` = ISO 639-2 (`ger`, `eng`, `slo`, …) |
| `series_overview(series?, volumes?, author?, reader?, branches?, max_checks=12)` | read-only | ~5 per checked volume (cached) | each volume: `on_loan` / `at_your_libraries` / `elsewhere` / `all_lent` / `not_in_voebb`; loans cost 0; pass `volumes` (number + title) when known |
| `follow_series(series, reader?, author?, dnb_series_ids?, language?, in_order?, watch_ahead?, notify_shelf?, notify_new?, dry_run=true)` | local write | 0 | follow or update a reader's series. Omitted settings are kept. Set `dry_run=false` after confirmation |
| `unfollow_series(key, reader?, dry_run=true)` | destructive, local | 0 | uses the stored `series_key`. Set `dry_run=false` after confirmation |
| `list_followed_series(reader?, key?, refresh=false)` | read-only | cached VÖBB in the default list, otherwise capped | subscriptions, next volume and status. Give `key` for all known volumes, read states and the pickup run |
| `new_releases(author, years_back)` | read-only | 0 VÖBB | recent titles from national library data |
| `follow_author` / `unfollow_author` / `list_followed_authors` | local | 0 | weekly new-release alerts |
| `list_games(platform?, available_only=true, branch?, query?, limit=60)` | read-only, local | 0 | games index of the household's branches (docs/GAMES.md); `query` filters titles (accents ignored); `platform`: `switch` (default setting), `switch2`, `all`, …; `as_of` = oldest branch scan |
| `refresh_games(branch?)` | open-world, not destructive | ~5–25 | rescan one branch (default: the stalest), at most once a day per branch |
| `watch_game(record_id, reader?, notify=true, dry_run=true)` | local write, may read VÖBB | 2 on miss | add a console or board game by its catalogue ID |
| `unwatch_game(record_id, reader?, dry_run=true)` | local write | 0 | stop watching the game for this reader |
| `list_watched_games(reader?, refresh=false)` | read-only | 0 by default | shelf marks at preferred branches, due dates, outside copies and check times |

Set `VOEBB_ALLOW_FOLLOW_SERIES=false` to disable subscription writes. A new subscription
defaults to any language, unordered reading, `watch_ahead=1`, and both alerts enabled.
Availability includes its own `as_of` when checked.

## Example conversations this enables

- "What's due this week? Renew whatever can be renewed." → `get_account` → `renew_loans(dry_run=true)`
  → confirm → `renew_loans(dry_run=false)`.
- "Is the new Juli Zeh novel at Pankow or Prenzlauer Berg?" → `search_catalog` → `get_item`.
- "Tell me when it's back." → `wishlist_add(item_id, branches=["Pankow"])` → HA push later.
- Photo of Lea's Leseausweis → Claude transcribes title + date per line →
  `mark_read_bulk(dry_run=true)` → shows the list as understood → user corrects/confirms →
  `mark_read_bulk(dry_run=false)`.
- "Something like Unterleuten I can pick up today?" → `reading_history` + Claude's taste →
  `discover_books(similar_to_isbn=…)` / `find_in_voebb` → `plan_pickup`.
- *(photo of 6 books)* "Which of the rest of this series are at KiJuBi? Put them on Laura's list."
  → Claude reads the photo, lists the volumes it knows → `series_overview(volumes=[…], reader="laura")`
  → `wishlist_add(item_id, reader="laura")` for the missing ones (`branches` default to
  none in MCP - pass the person's libraries to alert only there).
- "Which Switch games can we borrow at Wasserturm right now?" → `list_games(branch="Wasserturm")`
  → "keep an eye on this game" → `watch_game(record_id, dry_run=true)` → confirm and apply.
- "Get it to my library." → `plan_pickup` → `order_item(dry_run=true)` → confirm fee → `order_item(dry_run=false)`.

## Design rules for new tools

1. Thin adapter: logic lives in `VoebbService`.
2. Reads return `as_of` (`Fetched.describe()`), accept `refresh`.
3. Set `ToolAnnotations` honestly (`readOnlyHint`, `destructiveHint`, `openWorldHint`).
4. Writes: `dry_run=true` default, description says "only after the user confirms",
   gated by a `VOEBB_ALLOW_*` setting.
5. Wrap with `@_friendly` so errors become plain-language `ToolError`s that say what to do next.
6. Keep outputs compact (no internal fields like `checkbox`), cap list sizes.
7. Add the tool to the test in `tests/test_gateway.py::test_mcp_initialize_list_and_call`.

## Ideas (later)

- `get_fees()`, `cancel_reservation()`.
- `account` parameter on every account-scoped tool (docs/MULTI_ACCOUNT.md).
- MCP resources: `voebb://account`, `voebb://wishlist` for clients that attach resources.
- Prompt: "weekly library check" (due dates + wishlist + suggestions).
