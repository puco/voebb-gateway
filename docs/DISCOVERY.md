# Book discovery

**Principle: discover with open bibliographic data, use VÖBB only for "can I get it?".**
Metadata lookups never touch the VÖBB request budget; VÖBB checks are one title search per
work, capped per call, and cached.

```
"books like Unterleuten"          book_info / discover_books / new_releases
          │                                   │  (DNB, Open Library, Google Books – cached 30 days)
          ▼                                   ▼
   Claude's own knowledge  ──►  BookInfo (all edition ISBNs, subjects, series, cover)
                                              │  top N only (VOEBB_DISCOVERY_VOEBB_CHECKS=3)
                                              ▼
                           ONE VÖBB title search → match editions locally
                           (ISBN from result cover URLs, else title + author surname)
                                              │
                                              ▼
                               plan_pickup(item_id) → walk in / order / reserve
```

## Code

| Path | What |
|---|---|
| `src/books/isbn.py` | normalise / validate / convert ISBN-10↔13, extract from text & URLs |
| `src/books/models.py` | `BookInfo`, `merge()`, title/author normalisation for matching |
| `src/books/providers.py` | `DnbSru` (MARC21-xml), `OpenLibrary` (search.json), `GoogleBooks` (optional) |
| `src/books/lookup.py` | `BookLookup`: provider order, merging, failure tolerance |
| `src/books/ratelimit.py` | per-provider polite limiter (separate from the VÖBB Throttle) |
| `src/gateway/discovery.py` | `DiscoveryService`: caching, VÖBB matching, discover, followed authors |
| `src/voebb/parsers.py` | `SearchResult.isbn` from `/vlb/cover/<isbn>/s` – free, no extra request |

## Providers

| Provider | Used for | Notes |
|---|---|---|
| DNB SRU (`services.dnb.de/sru/dnb`) | first choice; German titles, subjects (GND), series, related ISBNs (020/776/787) | free, CC0 data; CQL indexes `num tit per sw woe jhr` – **verify with `operation=explain`** |
| Open Library (`openlibrary.org/search.json`) | editions (all ISBNs of a work), covers, English titles, descriptions (`/works/<id>.json`) | identify via User-Agent + contact (`VOEBB_CONTACT`); cache; no bulk loops |
| Google Books | description fallback only | needs `VOEBB_GOOGLE_BOOKS_API_KEY`; default quota ~1000/day |

Merging: providers are asked in order; later ones only fill gaps; ISBNs/subjects are unioned.
Search results from different providers are merged into one work by
`normalize_title(title) + author surname` (so hardcover, e-book and audiobook become one entry).

## Features

- **book_info(isbn | title, author)** – metadata only.
- **find_in_voebb(isbn | title, author)** – the bookshop barcode-scan use case: all editions,
  one VÖBB search, matches with availability → `plan_pickup`.
- **discover_books(query | author | subject | similar_to_isbn)** – metadata search, VÖBB
  availability for the top `VOEBB_DISCOVERY_VOEBB_CHECKS` results, the rest "not checked".
  `similar_to_isbn` = same main subject (simple on purpose; Claude does the taste part).
- **reading_history** – every loan the poller has seen (`loan_history` table), with an
  inferred return date. Grounds recommendations ("you liked …").
- **follow_author / new_releases** – weekly (`VOEBB_NEW_RELEASES_WEEKDAY/TIME`) query of recent
  titles per followed author; the first check only seeds what's known (no alert flood); new
  titles are checked against VÖBB (capped) and announced (`kind: new_releases`).

## Series

`DiscoveryService.series_overview` (`src/gateway/series.py`): every volume of a series and its
state for one person. Volumes come from the caller (MCP: the assistant's own knowledge, e.g.
from a photo - the reliable path) or from DNB / Open Library by series name (best effort:
publisher paperback lines like "Arena-Taschenbuch", spin-offs (magazines, cookbooks, graphic
novels) and audio editions are filtered; numbering can have gaps). Loans of every household
card are matched first (free); then up to `VOEBB_SERIES_VOEBB_CHECKS` (12) volumes get one
catalogue search + the best printed match's item page (~5 requests, cached). Budget or breaker
errors stop the remaining checks. Web: `/web/series` (from Discover, or "all volumes" on a
book page) shows the free data first; "Check VÖBB" spends the requests. Every row has ♡,
which watches only the selected person's favourite branches.

## Caching & budgets

| What | TTL / limit |
|---|---|
| Metadata (by ISBN, searches) | 30 days (`VOEBB_TTL_METADATA`) |
| Provider request rate | ≥ 1 s apart each (`VOEBB_METADATA_MIN_INTERVAL_SECONDS`), daily cap 2000 |
| VÖBB checks per discover / new-release run | 3 (`VOEBB_DISCOVERY_VOEBB_CHECKS`) |
| VÖBB search results | 1 h (shared with `search_catalog`) |

When the VÖBB budget is used up, discovery still answers from metadata and marks
availability as "not checked" instead of failing.

## To verify live (ROADMAP M6)

- Capture real responses and replace the hand-made fixtures in `tests/fixtures/books/`
  (`dnb_search.xml`, `openlibrary_search.json`, `googlebooks_search.json`).
- DNB: confirm index names via `?version=1.1&operation=explain`, and how `jhr` behaves.
- VÖBB: searching for an ISBN in `$Autosuggest` returns exactly that edition's records (verified
  2026-12-11 with 9783580633257 and 3-580-63325-2). Next: `find_in_voebb(isbn=…)` searches by
  ISBN first (exact) and falls back to title + author for other editions.
- VÖBB "Neuerwerbungen" page as a free "new in the library" feed?

## In the web app

`/web/discover` (docs/WEB.md): the same metadata search, a book page (`/web/book`) that runs
`find_in_voebb` for one book on request, "More like this" (`discover(similar_to_isbn=…)`
without VÖBB checks) and follow/unfollow per person.

**Language filter:** `language` (ISO 639-2) is sent to each provider - DNB `spr=<code>`, Open
Library `language=<code>` (works with an edition in that language), Google `langRestrict` (only
for languages it can map; otherwise Google is skipped). Verified live 2026-12-11. The web form
offers German, English, Slovak, Czech, Polish, French, Spanish, Italian, Turkish, Ukrainian,
Russian and Arabic, each named in its own language.
