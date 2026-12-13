# Covers for loans

The web dashboard shows a cover thumbnail next to each loan, so the book is easy to spot on
the shelf at home. Code: `src/gateway/covers.py` (matching), `src/books/covers.py` (images).

## Why this needs work

VÖBB's loans page has title, responsibility, branch, shelf mark and barcode - **no ISBN, no
link, no image**. VÖBB search finds nothing by barcode and has no shelf-mark field
(checked 2026-12-11). So the edition is found in two stages, per loan (keyed by barcode):

| Stage | How | Cost | When |
|---|---|---|---|
| 1. Metadata | DNB / Open Library search by volume title (+ series, + author surname) | **0 VÖBB requests** (metadata limiters, cached 30 days) | dashboard view (background) and after each account poll |
| 2. Exact | VÖBB search for the title, then item pages until one has a copy at the loan's branch with the loan's shelf mark | ~3-7 VÖBB requests per loan, **capped** at `VOEBB_COVERS_VOEBB_DAILY_REQUESTS` (default 20/day), background budget | after each account poll (poller only) |

Stage 1 can pick another edition of the same work (different cover); stage 2 corrects that
over the following days and is never repeated for a matched loan. An unmatched loan is
retried after `VOEBB_COVERS_RECHECK_DAYS` (30). Games (console/board) have no ISBN and are
skipped.

Loan titles are parsed for series volumes (`Series : sub-series. - 2. Volume title`),
illustrator/translator credits are not taken as the author, and VÖBB's placeholder author
`X` is ignored. Without author or series, only an identical title counts as a match.

## Images

`/web/cover/<isbn13>` (login required) serves the image from `<data_dir>/covers/`, fetched
once from DNB's MVB cover service (the same VLB covers the VÖBB catalogue shows), else
Open Library. **Never from voebb.de**, and the browser only talks to the gateway (no
third-party requests from family devices). "No cover" is remembered for 14 days; a network
error is not. Unknown covers show a neutral placeholder.

## Measured (2026-12-11, one card, 39 loans = 33 books + 6 games)

- Stage 1: 31/33 books got an ISBN, 0 VÖBB requests, ~1 min (metadata limiters, 1 req/s).
- Stage 2: 9 loans tried with 21 VÖBB requests, 7 pinned; 3 of those were another edition
  than stage 1 had guessed.
- 26 of 32 ISBNs had a cover at DNB/Open Library.

## Game covers (IGDB)

Console games have no ISBN, DNB / Open Library have nothing for their EANs, and VÖBB's own
cover URLs refuse direct requests (GAMES.md). So game covers come from
[IGDB](https://www.igdb.com) (api.igdb.com v4), **optional**: without credentials the feature
is off and games keep their coloured platform tiles. Code: `src/books/igdb.py` (provider,
matching), `src/gateway/covers.py` (cache, pages).

**Where:** the games page, loans (list, cards, trip, renew) and the wishlist - wherever a
console game shows. The platform badge stays on top of the cover. **Board games stay on
tiles** (IGDB is video games only); so do platforms without a mapping (Wii, Wii U, 3DS).

**How:**

1. A page that shows games reads the known matches from the cache (no network) and starts
   **one background batch** for the unknown ones: at most `VOEBB_IGDB_LOOKUPS_PER_PAGE`
   (12) titles per page view, one at a time. New covers appear on the next view. Never from
   the poller, never a VÖBB request.
2. Per title: one `POST /v4/games` with `search "<title>"; fields name,
   alternative_names.name, cover.image_id, platforms.name; limit 20;`. The title is VÖBB's
   with the platform bracket removed (`split_platform`), `¬`, `™`/`®` and bracketed parts
   dropped.
3. **Conservative match** - a wrong cover is worse than none. Only games on the wanted
   platform count (IGDB ids: Switch 130, PS4 48, Xbox One 49, PS5 167, Xbox Series 169;
   Switch 2 by its name "Nintendo Switch 2"; a Switch 1 entry never stands in for a Switch 2
   record or the other way round). Then, after normalising (case, accents, punctuation):
   the name equals the full title (`Kukoos : lost pets` = `Kukoos: Lost Pets`), else an
   alternative name does (German titles, e.g. "Pokémon Karmesin"), else the name equals the
   main title before VÖBB's ` : ` subtitle. Anything else (e.g. "Mario Kart 8" on Wii U for
   "Mario Kart 8 Deluxe") is no match; two different covers with the same best score are no
   match either.
4. Result cached in SQLite (`gamecover:<platform>:<title>`): a match for 400 days, "no
   match" for 30 days. An outage, a 401/429 or our daily cap stop the batch and cache
   nothing.
5. The image (`images.igdb.com/igdb/image/upload/t_cover_big/<image_id>.jpg`, 264 x 374) is
   fetched right after the match and stored in `<data_dir>/covers/igdb-<image_id>.img`. It
   is served by the normal cover route as `/web/cover/igdb-<image_id>` - the browser never
   talks to IGDB.

**Auth and limits:** IGDB uses a Twitch *app access token* (OAuth client credentials,
`POST https://id.twitch.tv/oauth2/token`, ~60 days). The gateway fetches it on first use,
keeps it in memory only, renews it a day before it expires (or after a 401) and never logs
it; the client secret goes in the form body, not the URL. IGDB allows 4 requests/s; the
gateway's own limiter spaces requests 0.5 s apart (`VOEBB_IGDB_MIN_INTERVAL_SECONDS`) with
a daily cap of 500 (`VOEBB_IGDB_DAILY_CAP`), 10 s timeout, no retries.

**Setup (once, ~5 minutes):**

1. A Twitch account with two-factor authentication enabled (IGDB requires it).
2. [dev.twitch.tv/console](https://dev.twitch.tv/console) → *Applications* → **Register Your
   Application**: any name (e.g. "voebb-gateway <your name>"), OAuth Redirect URL
   `http://localhost` (IGDB does not use it), category **Application Integration**, client
   type **Confidential**.
3. *Manage* the app → copy the **Client ID**, press **New Secret** → copy the secret.
4. `.env`: `VOEBB_IGDB_CLIENT_ID=…`, `VOEBB_IGDB_CLIENT_SECRET=…`, restart. Open the games
   page twice: the first view starts the lookups, the second shows the covers.

**Terms (checked 2026-12-13, api-docs.igdb.com):** the API is free for **non-commercial**
use under the Twitch Developer Services Agreement - a household gateway fits that. Commercial
use needs a partnership with IGDB (partner@igdb.com), which asks for user-facing
attribution to IGDB.com. Attribution is not required for non-commercial use, but the games
page credits "Game covers: IGDB.com" whenever the feature is on. The docs say nothing about
caching; covers are kept on disk like the book covers and only shown to the household's
logged-in users. IGDB allows at most 25 active tokens per app (one gateway uses one).

**Limitations:** VÖBB titles are German, IGDB names are mostly English; a German title
matches only via IGDB's alternative names, so some games stay on tiles. Tested offline (respx
and fakes); the live hit rate is not measured yet.

## Settings

| Variable | Default | |
|---|---|---|
| `VOEBB_COVERS_ENABLED` | `true` | off = no lookups, no thumbnails (books and games) |
| `VOEBB_COVERS_VOEBB_DAILY_REQUESTS` | `20` | stage-2 budget per day (household); `0` = metadata covers only |
| `VOEBB_COVERS_RECHECK_DAYS` | `30` | retry an unmatched loan after this |
| `VOEBB_IGDB_CLIENT_ID`, `VOEBB_IGDB_CLIENT_SECRET` | empty | game covers from IGDB; empty = off |
| `VOEBB_IGDB_LOOKUPS_PER_PAGE` | `12` | new game titles looked up per page view |
| `VOEBB_IGDB_MIN_INTERVAL_SECONDS` | `0.5` | spacing of IGDB requests (IGDB allows 4/s) |
| `VOEBB_IGDB_DAILY_CAP` | `500` | IGDB requests per day (lookups + images) |
