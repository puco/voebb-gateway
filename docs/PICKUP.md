# Pickup planner & orders

Get a title to one of your **preferred branches** the cheapest/quickest way.

## VÖBB fees (configurable – the confirmation page is the source of truth)

From VÖBB's published fee table: Bereitstellung / realised reservation or order **1,00 €**,
transport to another branch **1,00 €**, return transport (returned at a branch that doesn't own
the item) **1,00 €**, delivery to your home address **3,50 €** incl. Bereitstellung.
**Fees are due even if you never collect the item.**

Settings: `VOEBB_FEE_HOLDING`, `VOEBB_FEE_TRANSPORT`, `VOEBB_FEE_RETURN_TRANSPORT`,
`VOEBB_FEE_HOME_DELIVERY`.

## Planner (`src/gateway/pickup.py`, pure logic)

`VOEBB_PREFERRED_BRANCHES=Janusz-Korczak,Wasserturm` (ordered; substring match on branch names)

| Situation | Option(s), best first | Fee |
|---|---|---|
| On the shelf at a preferred branch | `walk_in` there; `hold` (have it set aside) | 0 / 1 € |
| Only on the shelf elsewhere | `order_to_branch` → first preferred branch; `walk_in` elsewhere | 2 € (+1 € if returned at your branch) / 0 |
| All copies lent, a preferred branch owns one | `reserve` that copy | 1 € |
| All copies lent elsewhere | `reserve` with pickup at first preferred branch | 2 € |
| `VOEBB_ALLOW_HOME_DELIVERY=true` | `home_delivery` | 3,50 € |

Timing hints use the earliest due date of the relevant copies.
Copies come from `parse_item_detail` (holdings table: branch, location, shelf mark,
status, due date, `order_info` = 'Bestellmöglichkeit', e.g. "Vormerkung möglich").

## Orders (`order_item`, `POST /api/v1/orders`)

Guards enforced in `VoebbService.order_item` (not just in prompts):

1. `dry_run=true` default – walks the order form only up to VÖBB's confirmation page and
   returns the fee/pickup shown there (`OrderPreview`); until M4 it returns our estimate.
2. Real orders need `VOEBB_ALLOW_ORDER=true`.
3. Fee cap `VOEBB_MAX_ORDER_FEE` (default 2,00 €), daily cap `VOEBB_MAX_ORDERS_PER_DAY` (3).
4. Refuses if the title is already on loan; home delivery needs its own opt-in.
5. The final confirmation POST is sent once (`idempotent=False`), never retried; success is
   verified via the reservations list. Every order → event + notification (`kind: ordered`).
6. Never triggered by the poller. From HA only via an explicit user action (e.g. an
   actionable notification button).

## To capture from the live site (ROADMAP M4)

`scripts/trace.py` extension, logged in:
1. Item page → "Bestellen/Vormerken" button → pickup ("Ausgabeort") dropdown → next step.
   **Stop before the final confirmation.** Save each page (anonymise account parts).
2. Account overview → "Vormerkungen" / "Bestellungen" list (for `parse_reservations`).
3. Account overview → "Ausgabeort" (default pickup branch setting).
4. If there is **no** confirmation step before the order is placed, the dry run can only show
   our estimate – then orders should require an HA/chat confirmation with a lower cap.
