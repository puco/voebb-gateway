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
| DNB SRU (`services.dnb.de/sru/dnb`) | first choice; German titles, subjects (GND), series, related ISBNs (020/776/787) | free, CC0 data; CQL indexes `num tit per sw woe jhr spr partof` (checked against `operation=explain`, 2026-12-11) |
| Open Library (`openlibrary.org/search.json`) | editions (all ISBNs of a work), covers, English titles, descriptions (`/works/<id>.json`) | identify via User-Agent + contact (`VOEBB_CONTACT`); cache; no bulk loops |
| Google Books | description fallback only | needs `VOEBB_GOOGLE_BOOKS_API_KEY`; default quota ~1000/day |

Merging: providers are asked in order; later ones only fill gaps; ISBNs/subjects are unioned.
Search results from different providers are merged into one work by
`normalize_title(title) + author surname` (so hardcover, e-book and audiobook become one entry).

## Features

- **book_info(isbn | title, author)** – metadata only.
- **find_in_voebb(isbn | title, author)** – the bookshop barcode-scan use case: all editions,
  one VÖBB title search, matches with availability → `plan_pickup`. If the scanned edition is
  not among the title-search hits (only page 1 is readable, or VÖBB titles it differently), one
  ISBN search follows (VÖBB returns exactly that edition for an ISBN) - ~3 extra requests only
  in that case. Title first, not ISBN first: the title search is needed anyway to see the
  other editions, and usually already contains the scanned one.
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
novels) and audio editions are filtered). DNB records that link to a series record (MARC
800/830 `$w (DE-101)<id>`) add that record's volumes via `partof=<id>` (free, cached 30 days),
which fills most numbering gaps; DNB often splits one series over several records (e.g. per
edition), so the 3 most-linked records are read. Children's series without such links (e.g.
Woodwalkers) still rely on the title search. Loans of every household
card are matched first (free); then up to `VOEBB_SERIES_VOEBB_CHECKS` (12) volumes get one
catalogue search + the best printed match's item page (~5 requests, cached). Budget or breaker
errors stop the remaining checks. Web: `/web/series` (from Discover, or "all volumes" on a
book page) shows the free data first; "Check VÖBB" spends the requests. Every row has ♡,
which watches only the selected person's favourite branches.

**Continuations** ("Woodwalkers - die Rückkehr", numbered from 1 again) get their own
group after the main series. The gateway uses the series field or a title that gives both
the continuation's name and volume number. Each group is sorted by volume number.
VÖBB titles carry the number ("Woodwalkers. - [Band 5]. Feindliche Spuren",
`parse_series_title`), which fills numbers the metadata did not have.

**Wish all unread** on the Series page puts every volume the reader has not read, has not on
loan and has not wished yet on their wishlist in one click (`POST /web/wishlist/bulk`):
volumes already checked in VÖBB as records (0 requests), the rest as placeholders looked up in
the background, at most `BULK_DISCOVER_MAX` (20) of those per click. Each wish stores its
series and volume number (`wishlist.series`, `series_number`, schema v7), so the wishlist
keeps one reader's series together in reading order, where its first wish was added. Search
results, book pages and wishes read the series from the VÖBB title too and link to the
Series page ("Woodwalkers · vol. 5"); a series' own record ("Mehrteiliges Werk") gets
"All volumes" instead of ♡.

### Follow a series

A subscription belongs to a **reader**. The reader's first card provides the preferred
libraries, or the default card if they have no card. Follow by series name and optionally
author and DNB series record IDs. Set an ISO 639-2 edition language such as `eng` or `ger`,
or leave it empty for any language. The overview keeps editions in other languages visible
with `other_language` and the selected VÖBB edition. A language-specific pickup or shelf
alert requires evidence that the copy matches the follow language.

- Reading progress uses the reader's read marks, including marks for other editions. A
  returned loan on a card used only by that reader counts while its review is unresolved.
  Shared cards rely on the reader's marks. Volumes on loan anywhere in the household
  count as in progress and free up a watch slot.
- In order, the lowest eligible unread number is next. `watch_ahead=1` watches that volume,
  `N` watches the next N eligible unread volumes, and `0` watches them all.
  Unread volumes outside the window have `after` set to the volume that opens their slot
  when reading proceeds in order.
- A continuation waits until the main series' known numbered volumes are read or on loan.
  Until then its `after` refers to the highest unread main series number eligible for
  watching. Each continuation has its own numbering and watch window once it opens.
- Up to ten unnumbered volumes appear in the overview, outside the watch window and
  alerts. In unordered mode every numbered, unread volume eligible for watching is
  watched. The next volume comes from the first group with one available to watch.
- `pickup_run` starts at next and continues through adjacent watched numbers with a
  confirmed shelf copy at a preferred library. A gap or a volume without a matching shelf
  copy ends the run. `suggest_in_order` is a hint when most known volumes belong to
  consecutive numbering in their own series. The reader chooses the setting.

The followed overview uses DNB series statements (MARC 490 `$a` / `$v` and linked
800/830 entries queried with `partof`), search metadata, and the VÖBB item page's
`Gesamtwerk` and `Sprache`. `Gesamtwerk` often includes publisher lines or media collections,
which are filtered using generic patterns. Title-based membership requires both the series
name and a volume number. DNB primarily covers German publications, so
English originals can be sparse. Catalogue search and metadata can leave volumes, ordering
and editions unknown. The gateway reports the evidence it has.

The poller checks watched shelf copies during the configured opening window, on the
wishlist tick. It reuses cached search matches and item pages. At most
`VOEBB_SERIES_POLL_VOEBB_CHECKS` live searches or item lookups run per tick (default 2),
also capped by `VOEBB_DISCOVERY_VOEBB_CHECKS`. The series poll can spend up to
`VOEBB_SERIES_POLL_DAILY_REQUESTS` HTTP requests per Berlin calendar day (default 30,
including redirects and retries). Set it to 0 for cache-only polling. Shelf observations
are due again after `VOEBB_SERIES_SHELF_RECHECK_MINUTES` (default 120). A volume with no
catalogue match is cached and skipped for `VOEBB_SERIES_NO_MATCH_DAYS` (default 7).
A shelf alert can repeat after the
gateway observes that the branch has no copy on the shelf and later observes one again.

DNB `partof` results and background series metadata discovery are checked at most weekly.
The poller records an attempt even when the providers are unavailable. The first
successful scan seeds the known numbered volumes. Later scans report new volume keys, with
in-order alerts held until the volume enters the watch window. The poller drops pending
keys that disappear from the overview. A series without linked DNB records can still have shelf
alerts for volumes identified from the available data. See the [MCP tools](MCP_TOOLS.md)
and [Home Assistant routes and events](HOME_ASSISTANT.md).

## Caching & budgets

| What | TTL / limit |
|---|---|
| Metadata (by ISBN, searches) | 30 days (`VOEBB_TTL_METADATA`) |
| Provider request rate | ≥ 1 s apart each (`VOEBB_METADATA_MIN_INTERVAL_SECONDS`), daily cap 2000 |
| VÖBB checks per discover / new-release run | 3 (`VOEBB_DISCOVERY_VOEBB_CHECKS`) |
| VÖBB search results | 1 h (shared with `search_catalog`) |

When the VÖBB budget is used up, discovery still answers from metadata and marks
availability as "not checked" instead of failing.

## Verified live (ROADMAP M6, 2026-12-11)

- Real responses are kept next to the hand-made fixtures: `dnb_live_search.xml` (Unterleuten),
  `dnb_live_partof.xml` (series volumes), `openlibrary_live_search.json`; tests parse them.
  The hand-made ones stay for edge cases (synthetic ISBNs, invalid values). Google Books
  answers 429 without an API key, so its fixture is still hand-made.
- DNB: all indexes we use exist (`explain`); titles carry C1 sort marks (`\x98Die\x9c …`),
  which the parser strips.
- VÖBB: an ISBN in `$Autosuggest` returns exactly that edition's records (9783580633257 and
  3-580-63325-2) - used as the safety net above.

## New in the library (decided against, 2026-12-11)

What VÖBB offers (traced 2026-12-11):

- **"Neuerwerbungen" page** (main menu): a slider of ~20 recent titles per category (Lesen /
  Hören / Schauen) for the *whole* VÖBB - cover (ISBN in the cover URL), media type, title,
  author, availability icon; no branch filter, no paging, no permalinks. ~3 requests.
- **Erweiterte Suche**: scope (one branch), Medienart, genre, audience (incl. FSK/USK), language
  and "Jahr von/bis" - but it refuses to search without a search term, so "everything new at
  Wasserturm" is not one query.

Options: (a) poll the Neuerwerbungen slider weekly and keep the titles that are in the
household's interests (followed authors, series, subjects) - cheap but VÖBB-wide; (b) a few
saved extended searches per favourite branch (e.g. subject "Kinderbuch" + Jahr von = this year,
or Medienart Konsolenspiel) diffed week to week - branch-specific, ~5 requests each.

## Editions (book vs. audiobook)

`rank_matches(matches, isbns, edition)` orders VÖBB hits for one work: the scanned edition,
then printed books (`is_print`: not `NOT_PRINT` by media type/title), then the work's ISBNs,
then available. `resolve_wishlist` and the Series check both use it, so wishes from Discover /
Series get the book. `editions_of()` lists every version printed first; the wishlist keeps them
under `meta:editions:<item_id>` (`remember_editions`, `editions`, `find_editions`). See WEB.md
"Wishlist from Discover".

## In the web app

`/web/discover` (docs/WEB.md): the same metadata search, a book page (`/web/book`) that runs
`find_in_voebb` for one book on request, "More like this" (`discover(similar_to_isbn=…)`
without VÖBB checks) and follow/unfollow per person.

**Language filter:** `language` (ISO 639-2) is sent to each provider - DNB `spr=<code>`, Open
Library `language=<code>` (works with an edition in that language), Google `langRestrict` (only
for languages it can map; otherwise Google is skipped). Verified live 2026-12-11. The web form
offers German, English, Slovak, Czech, Polish, French, Spanish, Italian, Turkish, Ukrainian,
Russian and Arabic, each named in its own language.
