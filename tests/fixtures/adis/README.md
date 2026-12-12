# aDIS page fixtures

Real voebb.de pages, used to test `src/voebb/parsers.py` and the session flow offline.

| File | Source | Licence |
|---|---|---|
| `start.html`, `login.html`, `logged_in.html`, `account_no_loans.html`, `account_with_loans.html`, `loans.html`, `renew_check.html` | [mrueg/home-assistant-voebb](https://github.com/mrueg/home-assistant-voebb) @ `7712195`, captured 2026-09-25, personal data replaced by the author | Apache-2.0 |
| `search.html`, `loans_empty.html`, `loans_blank_row.html` | [s-messing/voebb-sync](https://github.com/s-messing/voebb-sync) @ `4963d69` (trimmed excerpts) | MIT |
| `item.html` (AK03318824), `item_lent.html` (AK34395705) | captured with `scripts/trace.py item` on 2026-12-11, catalogue pages (no personal data) | voebb.de page |
| `order_form.html` | 'Bestellvorgang' for AK03318824, captured with `scripts/trace.py order AK03318824 --click Bestellen/Vormerken` on 2026-12-12 (stopped before `Weiter`); reader's name replaced | voebb.de page |
| `branch_directory.html` | 'Kontakt und Standorte', captured with `scripts/trace.py browse --click Kontakt` on 2026-12-11; one staff member's personal e-mail address replaced | voebb.de page |

Session values are replaced by `_testsessiontoken0000000000000000`.

## Adding fixtures

1. `uv run python scripts/trace.py <flow> --out /tmp/trace` (see the script's help).
2. **Anonymise account pages before committing**: name, card number, pickup code
   (`Abholcode`), card expiry, titles/authors/barcodes of your loans, session ids.
   Catalogue pages (search, item detail) contain no personal data.
3. Copy to this folder and add a row to the table above.
