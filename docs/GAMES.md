# Console games (Nintendo Switch) – design

Status: **built** (2026-12-11) – ROADMAP M7, see "As built" at the end. Goal: "which Switch
games can I borrow right now at my branches?" as a list, plus alerts when a wanted game comes
back. The design below is kept for context; where it differs, "As built" wins.

## Watch list

Find a specific game with the normal catalogue search and watch its record ID for a
reader. Console games use the platform code from the title, or `console_game` when the
platform is unspecified. Tabletop records labelled `Konventionelles Spiel`, `Brettspiel`
or `Spiel` use `board_game`.

The list reads item pages from the shared cache. It shows on-shelf copies at the reader's
preferred branches, including shelf marks, the earliest known due date when all copies
are lent, the number of copies outside those branches, and each page's `checked_at`.
`stale` indicates a page older than `VOEBB_TTL_WATCHED_GAME` (10,800 seconds by default).

During the poller's active hours, the gateway checks the oldest watches every
`VOEBB_GAME_WATCH_INTERVAL_MINUTES` (180). Each round checks up to
`VOEBB_GAME_WATCH_MAX_PER_ROUND` distinct records (5 by default, 0 to disable the round).
Readers watching the same record share the item-page read. A new watch takes the current
state as its starting point. Each later transition to on-shelf availability at a preferred
branch sends one `game_available` alert if notifications are enabled for that watch.

REST uses `GET` and `POST /api/v1/games/watch` and
`DELETE /api/v1/games/watch/{record_id}`. MCP offers `watch_game`, `unwatch_game`,
and `list_watched_games`. The two write operations preview by default. Set
`dry_run=false` to apply the change. Adding may read one item page. Listing is
cache-only by default and `refresh=true` checks up to the configured per-round cap.

## What VÖBB gives us

- Games are their own media format: `Konsolenspiel` (`Format.CONSOLE_GAME`), filterable via
  the result list's "Medienart" facet (already implemented in `VoebbClient.search(formats=…)`).
- The platform is part of the title/description (e.g. "… [Nintendo Switch]") – verify the exact
  wording with `scripts/trace.py search "Nintendo Switch"` and save the page as a fixture.
- **Limitation:** without JS, aDIS renders only the first result page (no pagination). A single
  search can't list the whole Switch collection.
- The search box has a scope dropdown (whole VÖBB, single districts/branches). Scoping a
  search to one preferred branch keeps the result set small enough for one page.

## Switch OLED vs. Switch 2

A Switch OLED plays Switch 1 games only. Exclude titles marked for "Nintendo Switch 2" unless
they are flagged as compatible (keep a `platforms` setting: `VOEBB_GAME_PLATFORMS=switch`).

## Approach: a small, slow "games index"

Build the list incrementally in the background instead of crawling:

1. **Seed queries** (weekly, background budget, spread over the week):
   - per preferred branch scope: `"Nintendo Switch"` + `formats=[CONSOLE_GAME]`
   - plus a few generic queries in the same scope ("Mario", "Zelda", "Pokémon", "Kirby",
     "Lego" …) configurable via `VOEBB_GAME_SEED_QUERIES` to surface titles beyond page 1.
   - Cost: ~3 requests per query → e.g. 2 branches × 8 queries ≈ 50 requests/week.
2. **Store** results in a `games` table: item_id, title, platform, branch scope, ISBN/EAN if
   present, first_seen, last_seen, last availability (from the result-list icon).
3. **Availability per branch** comes for free from scoped searches (the result list shows
   availability for that scope). For exact copies/due dates use `get_item` on demand (M1).
4. **Wishlist reuse:** a wanted game is just a wishlist entry with `branches=[…]` – alerts
   work unchanged.

## Tools / API

| Tool | What | VÖBB cost |
|---|---|---|
| `list_games(platform="switch", available_only=true, branch?)` | from the games index (cached), with `as_of` | 0 |
| `refresh_games(branch?)` | re-run seed queries for one branch (rate-limited, max 1/day) | ~25 |
| `search_catalog(query, formats=["console_game"])` | ad-hoc search (exists) | 2–3 |

REST: `GET /api/v1/games?platform=switch&available=true` → HA sensor "Switch games available
at my branches" (count + list attribute) for a dashboard card.

## Discovery tie-in

Game metadata from book APIs is poor. Claude's own knowledge (genre, age rating, co-op) is enough
for recommendations; optionally add an open game database later (out of scope for now).

## Open questions (answered in "As built" below)

- Exact platform wording in titles; is there a platform facet besides Medienart?
- How the branch scope is submitted in the search form (dropdown field name/value).
- Are games loanable only at the owning branch (no transport/orders)? Check the item page
  and the order flow (M4) – affects whether `plan_pickup` should offer `order_to_branch`.
- Loan period / renewal rules for games (often shorter).

## As built (2026-12-11)

### What tracing showed (24 requests on 2026-12-11, then ~10 for live checks)

- **Query:** the simple search with a branch scope, then the result list's Medienart facet
  `Konsolenspiel` (the existing `formats=` filter). `$Select` = the branch's exact dropdown
  value (e.g. `Pankow: Bibliothek am Wasserturm`). The extended search ("Erweiterte Suche")
  costs the same and refuses to search without a term, so it brings nothing here.
- **Scope works:** "Treffer: 132 in Pankow: Bibliothek am Wasserturm"; the result list's
  availability label refers to that branch (the same title is "Verfügbar" in Karow and
  "Zurzeit nicht verfügbar" at Wasserturm). So one scan gives on-shelf/lent per branch,
  without item pages.
- **Pagination without JS exists:** 22 hits a page; the toolbar's image button
  "nächster" (`$Toolbar_3`, submitted as `$Toolbar_3.x/.y`) loads the next page (POST +
  redirect = 2 requests). "zum Ende" (`$Toolbar_4`) behaved like "nächster". On the last page
  the button gets `disabled` (detected, but not captured live: the test patches a fixture).
  Sorting buttons exist (`Relevanz`, `Titel`, `Jahr ab-/aufwärts`), not needed.
- **Platform wording:** the title ends in `[Nintendo Switch]` or `[Nintendo Switch 2]`
  ("Pikmin 4 : [Nintendo Switch]", "Kukoos : lost pets ; [Nintendo Switch]"). "Nintendo
  Switch" as a query also finds Switch 2 titles, consoles/Joy-Cons (Medienart `Gerät`, removed
  by the facet) and collection records ("Konsolenspiele für Nintendo Switch [2]", no bracket
  → skipped). There is no platform facet; genre (`Genre`), USK and "Systemvoraussetzungen"
  are on the item page.
- **Sizes:** Wasserturm 132 console games for "Nintendo Switch", Karow 176 → 6–8 pages,
  i.e. 15–19 requests per branch scan with `VOEBB_GAME_MAX_PAGES=10` (220 titles).
- **Item page of a game** (`item_game.html`): copies at ~30 branches; Bestellmöglichkeit
  "4 Wochen / Max. 10 Ausleihen - Bestellwunsch möglich" (on the shelf) or "… - Vormerkung
  möglich" (lent), a few "nicht bestellbar". So games are **lent for 4 weeks** and most
  **can be ordered to another branch** – `plan_pickup` needs no game special case. Return
  only at the service desk (places.SERVICE_ONLY).
- **Covers:** result rows link `https://www.voebb.de/vlb/cover/<EAN>/s`. DNB's MVB cover
  service and Open Library have nothing for game EANs (404). Direct requests to the VÖBB cover
  URL got 403 (`/m`, without referer) and 404 JSON (`/s`, with referer) – so game covers are
  **off by default** (`VOEBB_GAME_COVERS_DAILY_REQUESTS=0`); the page shows a console tile.
  The fetch path (through the throttle, once per title, daily cap) is there to experiment.
  **Since 2026-12-13:** covers come from IGDB when `VOEBB_IGDB_CLIENT_ID` / `_SECRET` are set
  (games page, loans, wishlist; board games keep their tiles) - see COVERS.md "Game covers".
  An IGDB cover wins over a VÖBB one.

### Code

| Where | What |
|---|---|
| `voebb.client.VoebbClient.search(…, scope=, max_pages=)` | branch scope (checked against the dropdown → `UnknownScope`), follows "nächster"; an unscoped search on a reused session resets the scope to "Überall suchen" |
| `VoebbClient.search_scopes()` | the dropdown values (0–1 requests) |
| `voebb.parsers` | `parse_hit_count`, `parse_scope_options`, `next_page_control`, `split_platform` (`switch`, `switch2`, `ps4`, `ps5`, `xbox_*`, …), `SearchResult.ean` |
| `gateway.games.GamesService` | branch matching, scans, `list_games`, `refresh`, covers |
| `voebb.client.VoebbClient.search_counted(…)` | the same search plus VÖBB's hit count ("Treffer: 132", `parse_hit_count`), no extra request |
| `gateway.store` (schema v4, v8) | `games` (item_id × branch: title, platform, year, ean, available, label, first/last seen), `game_scans` (per branch: last attempt, last success, hits, complete, error; v8: `advertised` = VÖBB's hit count summed over the seed queries, `truncated` = a list had more hits than the scan read) |
| poller `_games_loop` | every `VOEBB_GAME_SCAN_INTERVAL_MINUTES` (90) in opening hours: scan **one** due branch (last success older than `VOEBB_GAME_REFRESH_DAYS`=7; a failed one waits a day), background budget |
| MCP `list_games`, `refresh_games`; REST `GET /api/v1/games`, `POST /api/v1/games/refresh`; web `/web/games` | see MCP_TOOLS.md, WEB.md |

**Which branches:** `VOEBB_GAME_BRANCHES` or, by default, every card's preferred branches,
matched to the dropdown (same name with umlauts folded → same short name, e.g. KiJuBi → part
of a name, e.g. "Wasserturm"; a district like "Pankow" means all its branches → most shared
words), at most `VOEBB_GAME_MAX_BRANCHES` (4). Check the matches on `/web/games` ("Libraries in
the index"); set `VOEBB_GAME_BRANCHES` when a preferred branch is spelled too differently.

**Platforms:** the index stores every platform it sees; lists show `VOEBB_GAME_PLATFORMS`
(default `switch`; a Switch 2 owner sets `switch,switch2`). `platform=all` shows everything.

**Removal:** a complete scan (fewer hits than `max_pages × 22`) deletes the branch's titles it
did not see again; a truncated scan only adds/updates.

**Truncated index:** each scan keeps VÖBB's advertised hit count. `list_games` returns it per
branch (`advertised`, `games` = titles in the index, `truncated`), so does REST
`GET /api/v1/games`; MCP `list_games` adds a `warning` such as "index incomplete: Wasserturm:
VÖBB lists 2131, index has 220". The advertised count includes devices and collection records,
so it is always a little higher than the index. `VOEBB_GAME_MAX_PAGES` stays the cap (cost).

**Costs:** per branch and seed query `5 + 2 × (pages − 1)` requests, budget-checked for the
worst case before starting (`10` pages → 23). 2 branches weekly ≈ 35 requests/week.
`list_games` and the web page cost nothing; `refresh_games` at most once a day per branch.

**Wishlist:** the ♡ on `/web/games` is the normal wishlist (`POST /web/wishlist`, branches =
the person's preferred branches), so "tell me when Mario Kart is back" alerts as usual.

**Search and places (2026-12-12):** `list_games(query=…)` filters titles accent-insensitively
(`games.fold`; MCP `list_games` has the same `query`). The web page groups records with the same
title + platform (`group_titles`) and adds each place's copies - section, shelf mark - from
cached item pages (`add_copies`, `in_scope` maps a copy's branch to the search scope, e.g.
"ZLB: Amerika-Gedenkbibliothek" → "ZLB Zentral- und Landesbibliothek"). No new table: the
copies come from the item cache. Nothing found → an optional live search (`Format.CONSOLE_GAME`,
~3 requests + 2 per opened item page, max 3).

**Due dates (2026-12-13):** the scan's result list only says "lent" (an availability icon, no
date), so a lent copy's due date comes from its item page ("Ausgeliehen - Fällig am: 18.12.2026"
→ `Copy.due_date`). The games page shows "lent until 18.12." where that page is in the item
cache (`games.copy_view`: from a fresh page always, from an older one only while the date is
ahead) - no extra requests. Places without a cached item page stay "lent" until someone opens the
game (item page, live game search or wishlist check fill the cache).

### Still open

- Live end-of-list page (disabled "nächster") not captured; detection is tested on a patched
  fixture, and the loop also stops at the hit count or when a page brings nothing new.
- Game covers: IGDB matching (COVERS.md "Game covers") is tested offline only; check the hit
  rate on the live index (German VÖBB titles vs. IGDB's English names).
- Whether "Nintendo Switch" misses Switch games catalogued without the platform in the title
  (none seen); add more `VOEBB_GAME_SEED_QUERIES` if so.
