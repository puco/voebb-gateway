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

## Settings

| Variable | Default | |
|---|---|---|
| `VOEBB_COVERS_ENABLED` | `true` | off = no lookups, no thumbnails |
| `VOEBB_COVERS_VOEBB_DAILY_REQUESTS` | `20` | stage-2 budget per day (household); `0` = metadata covers only |
| `VOEBB_COVERS_RECHECK_DAYS` | `30` | retry an unmatched loan after this |
