# Multiple named accounts (family cards) – design

Status: **implemented** (2026-12-11, ROADMAP M2.5). Tests: `tests/test_accounts.py`.

As built, differing from the sketch below:
- Per-card overrides are optional and inherit the global setting *at use time*
  (`Settings.branches_for/allow_order_for/allow_renew_for`). No YAML file support.
- Bad account config raises `AccountConfigError` (not a pydantic `ValidationError`, which would
  echo the input - passwords included - into logs).
- Without any card, local features still work under the account name `default`.
- `wishlist_list(account="all")` exists too; the daily order cap counts the whole household.
- A fresh login + loans page costs **9** requests (measured), not ~6: 3 cards × 2 polls ≈ 54/day.
- Rows are tagged with the account *name*. Switching later from the single-card setup
  (`default`) to `VOEBB_ACCOUNTS=martin,…` leaves old rows under `default` - pick the names
  before the database holds real data (or rename with one `UPDATE … SET account = 'martin'`).

## Goals

- Several VÖBB cards (e.g. `martin`, `anna`, `kids`) behind one gateway.
- Per person: loans, renewals, reservations, wishlist, followed authors, reading history,
  preferred branches.
- Family views: "what's due for everyone this week?", "renew everything due tomorrow".
- **One shared traffic guard**: all cards together must still look like one light user.

## Configuration

```env
VOEBB_ACCOUNTS=martin,anna,kids          # names: [a-z0-9_-]; first = default
VOEBB_ACCOUNT_MARTIN_CARD=...
VOEBB_ACCOUNT_MARTIN_PASSWORD=...
VOEBB_ACCOUNT_MARTIN_PREFERRED_BRANCHES="ZLB: Amerika-Gedenkbibliothek,Pankow: Bibliothek am Wasserturm"
VOEBB_ACCOUNT_ANNA_CARD=...
VOEBB_ACCOUNT_ANNA_PASSWORD=...
VOEBB_ACCOUNT_KIDS_CARD=...
VOEBB_ACCOUNT_KIDS_PASSWORD=...
VOEBB_ACCOUNT_KIDS_ALLOW_ORDER=false      # optional per-account overrides of safety flags
```

Back-compat: if `VOEBB_ACCOUNTS` is unset, `VOEBB_CARD_NUMBER/PASSWORD` define one account
named `default`. Parse into `Settings.accounts: dict[str, AccountConfig]` (pydantic model with
`card_number`, `password: SecretStr`, `preferred_branches`, `allow_order`, `allow_renew`,
`display_name`). Optionally support a mounted YAML file (`/data/accounts.yaml`) for Docker
secrets instead of env vars.

## Library (`src/voebb`)

No change to the protocol code. `VoebbClient` already holds one credentials set and one
account session. Create **one client per account, all sharing one `Throttle`**:

```python
throttle = Throttle(...)  # one budget for the whole family
clients = {name: VoebbClient(throttle, creds) for name, creds in ...}
public = clients[default]  # catalogue search/items are account-independent
```

Budget planning: a fresh login costs ~6 requests, so 3 accounts × 2 polls/day ≈ 36 requests.
Raise `VOEBB_DAILY_BUDGET` modestly (e.g. 300 → 400), not per account.

## Gateway

| Area | Change |
|---|---|
| `VoebbService` | `account(name, refresh)`, `renew(name, …)`, `reservations(name)`, `order_item(name, …)`; `clients: dict[str, VoebbClient]`; cache keys `account:<name>`, `reservations:<name>`; search/item keys stay global |
| `pickup.py` | unchanged; called with the account's `preferred_branches` |
| `store.py` | add `account TEXT NOT NULL DEFAULT 'default'` to `wishlist`, `loan_history`, `followed_authors`; primary keys become `(account, item_id)` etc.; events get an `account` field in the payload. Bump `SCHEMA_VERSION` with a migration (ALTER TABLE … ADD COLUMN, recreate PKs). |
| `poller.py` | account polls **staggered** (e.g. 07:40, 07:55, 08:10) – never back-to-back logins; wishlist ticks round-robin over accounts; due-soon alerts per person (message names the person) |
| `notify.py` | payload gets `account` and `display_name`; HA automations can route to each person's phone |
| `auth.py` | unchanged for now (one token = the household). Later with OAuth: map identity → allowed accounts. |

## MCP tools

- Every account-scoped tool gets `account: str = ""` (empty = default account). Tool
  descriptions list the configured names (generate the `Literal[...]` from settings at
  `build_mcp` time so the model sees valid values).
- `get_account(account="all")` and `renew_loans(account="all", dry_run=True)` for family
  views; results grouped by person.
- New `list_accounts()` → names, display names, card validity, loan counts (from cache).
- Server instructions: "If the user says 'my'/'mine', use the default account unless the
  conversation established who is speaking; ask when unclear before renewing/ordering."

## REST / Home Assistant

- `/api/v1/accounts` (list), `/api/v1/accounts/{name}/account`, `…/renew`, `…/history`,
  `…/wishlist`; keep the current un-prefixed routes as aliases for the default account.
- `/api/v1/family/due?days=7` → all loans due within N days across accounts.
- HA package: one `rest:` block per person (`sensor.vobb_anna_loans`, …) – generate the YAML
  from a template in `deploy/homeassistant/` or document copy-paste per account.

## Tests

- Settings parsing (env + back-compat).
- Two FakeClients sharing one Throttle → budget shared; cache keys separate.
- Store migration from schema v2 → v3 keeps existing rows as `default`.
- MCP: `account` parameter validated; `all` aggregates.
- Poller: stagger schedule produces distinct times.

## Privacy

Family members can see each other's loans through the shared token. That's intended for a
household; document it, and keep per-person tokens/OAuth as the M5 upgrade path.
