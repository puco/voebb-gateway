# Readers, cards and logins

Three different things, deliberately not tied 1:1:

| | What | Where it lives |
|---|---|---|
| **Card** | a VÖBB account: loans, renewals, fees, orders, pickup code | `.env` (`VOEBB_ACCOUNTS`) |
| **Login** | someone signing in with Pocket ID (OIDC `sub`) | Pocket ID |
| **Reader** | a person whose wishes and reading are tracked | `readers` table, Household page |

- A reader may have **no login** (a child) and can be linked to one later.
- A reader may have **no card of their own**, or borrow with several; a card may be shared by
  several readers. The reader's first card sets their libraries (★, alerts, pickup).
- **Everyone can act for everyone**: the "For" picker lists every reader. A logged-in person
  starts as their own reader; the home network (no login) starts with the default reader.
- **Everyone sees everyone's reading** (notices in Search / Discover, the Reading page).

## What belongs to whom

- **Reader:** wishlist (alerts use the reader's card's branches; without a card the default
  card's), read marks, followed authors, the "For" picker.
- **Card:** loans, renewals, orders, account summary, the loan history (raw facts: what was on
  the card, when it went back).

## How readers come about

1. **Start (schema v6):** one reader per card, id = the card name, so everything that was
   per card (wishlist, read marks, followed authors) belongs to that card's reader unchanged.
2. **Login:** the login's reader is the one linked to its `sub`; else an unlinked reader with
   the same name (rename "Katka" to your Pocket ID name to claim it, or use "This is me"); else
   a new reader without cards.
3. **Household page** (`/web/readers`, linked from Reading): rename, choose cards, add readers
   (children), "This is me" (link your login; a login links to one reader), unlink, delete
   (not a card's own reader; deleting removes their wishes and read marks).

## Reading

- **Read marks:** ✓ Read on Search / Discover / book page, "Mark as read" for ticked results,
  `mark_read` in MCP. On Loans (list and cards) and Trip cards the ✓ is for the loan's card's
  reader when the card has exactly one, else for the "For" person. Stored per reader with who marked it (`marked_by`: login name, or
  "Claude").
- **Returned loans:** when a loan leaves a card, the history row gets `review = pending`. The
  Loans page shows "N returned books: who read them?"; the Reading page lists them with a
  button per reader of that card, "someone else…" and ✗ (nobody). The answer becomes a read
  mark (with the loan's ISBN / record when the cover lookup found one) or `skip`. Loans that
  were returned before v6 are not asked about.
- **Reading page** (`/web/reading`): the questions above, then one reader's read books with
  date and who marked them, removable, and "Borrowed before": what went back from that
  reader's cards (newest first, one per book, `readlog.borrowed_before`, no request).
  Each read book shows when it was read (`read_on`, by precision: "12 Mar 2026" / "Mar 2026"
  / "2026") and is sorted by it, newest first, undated last. The date is set inline
  (`POST /web/read/date`, htmx swaps the row; a plain form post without JS): YYYY-MM-DD,
  YYYY-MM, YYYY or German 12.3.2026 / 3.2026, no future dates (`readlog.check_read_on`, the
  same check as `mark_read`); empty removes it.
- **Games are played, not read:** returned console/board games are never asked about (they
  are set to `skip`), and "Borrowed before" leaves them out (`readlog.is_game`).
- Notices ("Laura read it", "Katka borrowed it", "has it now") come from `gateway/readlog.py`:
  marks are per reader, loans are named by their card.

## MCP

Reader-scoped tools take `reader` (an id or a name; `list_accounts` lists `readers` with
their cards and `you`). Empty = the signed-in user when the connector uses Pocket ID OAuth
(the token carries the `sub`), else the default reader. `wishlist_*`, `mark_read`,
`reading_history`, `series_overview`, `follow_author` / `unfollow_author` /
`list_followed_authors`. Card tools (`get_account`, `renew_loans`, `plan_pickup`,
`order_item`, `list_reservations`) keep `account`.

## REST

`/api/v1/accounts/<name>/wishlist` accepts a reader id as `<name>` (card names are reader ids
too). Wishlist alerts carry the reader as `account` / `display_name`.
