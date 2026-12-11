# Console games (Nintendo Switch) – design

Status: **designed, not implemented** – ROADMAP M7. Goal: "which Switch games can I borrow
right now at my branches?" as a list, plus alerts when a wanted game comes back.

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

## Open questions (trace first)

- Exact platform wording in titles; is there a platform facet besides Medienart?
- How the branch scope is submitted in the search form (dropdown field name/value).
- Are games loanable only at the owning branch (no transport/orders)? Check the item page
  and the order flow (M4) – affects whether `plan_pickup` should offer `order_to_branch`.
- Loan period / renewal rules for games (often shorter).
