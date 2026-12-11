# MCP tools

Endpoint: `https://<your-host>/mcp` (Streamable HTTP, stateless), header
`Authorization: Bearer <VOEBB_API_TOKEN>`. Server instructions (sent on `initialize`) tell the
model about caching, the refresh rule and dry-run-first renewals - see `INSTRUCTIONS` in
`src/gateway/mcp_server.py`.

| Tool | Annotations | Live cost | Notes |
|---|---|---|---|
| `search_catalog(query, formats?, limit=10, refresh=false)` | read-only | 2–3 on cache miss | formats: `book`, `e_book`, `e_audio`, `cd`, `dvd`, `blu_ray`, `console_game`, … |
| `get_item(item_id, refresh=false)` | read-only | 1 on miss | per-branch copies; **needs M1 parser** |
| `get_account(refresh=false)` | read-only | 2–6 on miss | loans with `days_left`, `renewal_blocked`, summary |
| `renew_loans(barcodes?, dry_run=true)` | destructive | 3–7 | dry run = "verlängerbar?" check |
| `wishlist_list()` | read-only, local | 0 | last known availability |
| `wishlist_add(item_id, title?, author?, note?, branches?)` | local write | 0 | checked by the poller |
| `wishlist_remove(item_id)` | local write | 0 | |
| `gateway_status()` | read-only, local | 0 | budget, breaker, recent events |

## Example conversations this enables

- "What's due this week? Renew whatever can be renewed." → `get_account` → `renew_loans(dry_run=true)`
  → confirm → `renew_loans(dry_run=false)`.
- "Is the new Juli Zeh novel at Pankow or Prenzlauer Berg?" → `search_catalog` → `get_item`.
- "Tell me when it's back." → `wishlist_add(item_id, branches=["Pankow"])` → HA push later.

## Design rules for new tools

1. Thin adapter: logic lives in `VoebbService`.
2. Reads return `as_of` (`Fetched.describe()`), accept `refresh`.
3. Set `ToolAnnotations` honestly (`readOnlyHint`, `destructiveHint`, `openWorldHint`).
4. Writes: `dry_run=true` default, description says "only after the user confirms",
   gated by a `VOEBB_ALLOW_*` setting.
5. Wrap with `@_friendly` so errors become plain-language `ToolError`s that say what to do next.
6. Keep outputs compact (no internal fields like `checkbox`), cap list sizes.
7. Add the tool to the test in `tests/test_gateway.py::test_mcp_initialize_list_and_call`.

## Ideas (later)

- `reserve_item(item_id, pickup_branch, dry_run=true)` - opt-in, may cost a fee.
- `list_reservations()`, `get_fees()`.
- MCP resources: `voebb://account`, `voebb://wishlist` for clients that attach resources.
- Prompt: "weekly library check" (due dates + wishlist + suggestions).
