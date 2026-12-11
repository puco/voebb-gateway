# aDIS page fixtures

Real voebb.de pages, used to test `src/voebb/parsers.py` and the session flow offline.

| File | Source | Licence |
|---|---|---|
| `start.html`, `login.html`, `logged_in.html`, `account_no_loans.html`, `account_with_loans.html`, `loans.html`, `renew_check.html` | [mrueg/home-assistant-voebb](https://github.com/mrueg/home-assistant-voebb) @ `7712195`, captured 2026-09-25, personal data replaced by the author | Apache-2.0 |
| `search.html`, `loans_empty.html`, `loans_blank_row.html` | [s-messing/voebb-sync](https://github.com/s-messing/voebb-sync) @ `4963d69` (trimmed excerpts) | MIT |

Session values are replaced by `_testsessiontoken0000000000000000`.

## Adding fixtures

1. `uv run python scripts/trace.py <flow> --out /tmp/trace` (see the script's help).
2. **Anonymise account pages before committing**: name, card number, pickup code
   (`Abholcode`), card expiry, titles/authors/barcodes of your loans, session ids.
   Catalogue pages (search, item detail) contain no personal data.
3. Copy to this folder and add a row to the table above.
