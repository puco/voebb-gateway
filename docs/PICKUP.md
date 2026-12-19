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

1. `dry_run=true` is the default. It stops at the pickup form and returns its destinations
   with the gateway's fee estimate. The captured VÖBB form has no fee field.
2. Real orders need `VOEBB_ALLOW_ORDER=true`.
3. Fee cap `VOEBB_MAX_ORDER_FEE` (default 2,00 €), daily cap `VOEBB_MAX_ORDERS_PER_DAY` (3).
4. An explicit pickup destination must match one order option. A real order requires a
   current loan check and refuses titles already on the card. Home delivery needs its own opt-in.
5. Before submission, the gateway reserves a daily slot and excludes repeats for the same card
   and record that day. It sends the final POST once. Refusals release the slot. An uncertain
   result keeps its slot and tells you to check the VÖBB account. Only confirmed orders send
   an `ordered` notification. Confirmed means VÖBB's wording says so, or the account
   counters (orders, reservations, Bereitstellungen) went up against the account read just
   before the POST - for every kind of order, not only Magazin ones.
6. Never triggered by the poller. From HA only via an explicit user action (e.g. an
   actionable notification button).

## Magazin orders in the web app (`order_magazin`)

A copy in closed stacks ("Magazin", `pickup.is_magazin`: location or status says so) has to be
ordered to the pickup shelf. Picked up in the copy's own library and without Express, this is
free.

**Where:** a 📦 "Order to the pickup shelf" button appears in two places:
- the Find tab of the visit page;
- wishlist entries that have an available Magazin copy (cached item pages, no request).

**Flow:**
1. `GET /web/order` is a confirm page built from cached data (no VÖBB request). It shows the
   copy, the pickup place, the expected fee (0 €), the card (selectable) and the guards.
2. `POST /web/order` places the order (`client.order(confirm=True)`, about 12 requests, the
   final step never retried).

**Pickup place:** the copy's branch. For the AGB / KiJuBi site it is always "ZLB:
Amerika-Gedenkbibliothek (AGB)" (`service.SITE_PICKUP`), because VÖBB offers no KiJuBi pickup
place.

**Guards** are the same as `order_item`:
- `VOEBB_ALLOW_ORDER` (per card too); the button is disabled while it is off.
- `VOEBB_MAX_ORDERS_PER_DAY`.
- The duplicate check against current loans.

**Checking the result:** the page after "Weiter" hasn't been seen yet, so success is `placed`
or more orders/reservations/Bereitstellungen in the account counters than before. Otherwise the
page asks the user to check voebb.de before ordering again. The event records the title,
destination and outcome. The confirmation form keeps the displayed pickup site fixed.

## Live flow (captured 2026-12-12, details in ADISWEB.md "Order / reserve")

`VoebbClient.order(item_id, pickup_branch, confirm=False)`: item page → `Bestellen/Vormerken`
→ password again (OIDC `prompt=login`) → `Bestellvorgang` form: Ausgabeort, notification,
Expressbestellung, Lesesaal, `Weiter`. The dry run returns `OrderPreview` (title, the matched
pickup place, every offered place, VÖBB's hint). **VÖBB shows no fee on the form**, so the
fee stays our planner's estimate: a Magazin copy of the pickup library itself (e.g. ZLB
Magazin/Außenmagazin → pickup `ZLB: Amerika-Gedenkbibliothek (AGB)`, which also serves the
KiJuBi in the same building) without "Expressbestellung" needs no transport; a pickup place
without a copy always costs transport. `confirm=True` never ticks Expressbestellung, sends
`Weiter` once (never retried) and returns `placed`, VÖBB's message and the account counters
(`summary`) read right after. Raises `UnknownPickup` (place not offered / ambiguous),
`OrderRefused` (form came back), `AdisError` (an unknown further step - nothing more clicked).

Still open: the page after `Weiter` and the reservation/order list pages (`reservations()`
is still `NotSupportedYet`) - capture both with the first real order.

## To capture from the live site (ROADMAP M4)

`scripts/trace.py` extension, logged in:
1. ~~Item page → "Bestellen/Vormerken" button → pickup ("Ausgabeort") dropdown~~ done
   (`tests/fixtures/adis/order_form.html`); the page after `Weiter` is still missing.
2. Account overview → "Vormerkungen" / "Bestellungen" list (for `parse_reservations`).
3. Account overview → "Ausgabeort" (default pickup branch setting).
4. If there is **no** confirmation step before the order is placed, the dry run can only show
   our estimate – then orders should require an HA/chat confirmation with a lower cap.

## Visit Find

`GET /api/v1/visit/wishes?branch=<branch>&reader=<id>` reads the cached item pages for the
household wishlist. Find rows carry the VÖBB record link, the last check (`checked_at`, Unix
seconds), and each copy's `location` (Standort), `location_lines`, `area`, `sub_area` and
`shelf_mark`. The two captured holdings tables supply Standort and Signatur. Separate
Bereich and Unterbereich fields are populated where those headers appear.

`returned_recently` flags a shelf location when the gateway saw a copy there switch from
lent to available within `VOEBB_SHELF_RECENT_RETURN_MINUTES` (120). A copy may still be on
the returns trolley. VÖBB's captured holdings tables have no copy barcode, so copies
with identical branch, location and shelf mark share the hint.

Report a miss with `POST /api/v1/visit/not-on-shelf` and the JSON fields `reader`,
`record_id` and the copy's known VÖBB `branch`. The first report checks the item
interactively (about two requests) or reuses a successful read from the previous two
minutes, shared across branches and readers. A successful check records the reader's
miss for `VOEBB_SHELF_MISS_MINUTES` (120). Failed checks can be retried. The response includes
`copies`, `checked_at`, `source`, `warning` and the next on-shelf option (`next_branch`,
`next_copy`). Preferred branches come first, then branches with known distances from the
reported branch, then branches by name. Copies with an active miss for the reader carry
`not_on_shelf` and `miss_expires_at` on both endpoints.

## Visit return check

After dropping off the books, `POST /api/v1/visit/return-check` with `{"branch":"…"}`
queues a `return_check` job. `GET /api/v1/visit/return-check?branch=<branch>` returns the
job (including its per-card progress) and the most recent saved result. Branches
sharing a Visit bag share a return check.

The check snapshots the packed bag. With an empty bag it uses the site's loans from
the last account snapshot, excluding loans marked as staying home. A packed loan
already seen as returned can be recovered from household loan history. Fresh reads
classify the loans as `booked`, `still_on_loan`, `not_part_of_check` or `unverified`.
`checked_at_by_card` and `observed_returned_at` are Unix seconds. The captured account
pages show outstanding loans, so a return is confirmed by its disappearance.
`booked_at` is null until a VÖBB source supplies the booking timestamp.

The gateway can use a fresh account read from the last two minutes and preflights
the budget for cards it still needs to read. A count mismatch on a readable loans page
appears in `refresh_warnings`. If the page lists fewer loans than the count, absent
loans remain unverified. `refresh_errors`, `missing_baseline` and `unmatched_bag_keys`
explain other incomplete checks. With an empty bag, returns already absent from
the last snapshot cannot be attributed to this visit.

If a loan is still outstanding or unverified, the poller queues a follow-up during the next opening
day, `VOEBB_RETURN_CHECK_DELAY_MINUTES` after opening (15 by default, shortened when
the opening span is shorter). It uses the bundled hours and cached VÖBB special
hours, honors regular Berlin public holidays where the schedule says `PH off`, and
reports `recheck_error` if it cannot determine an opening day. Follow-ups are stored
in SQLite and use the background budget. An unsuccessful check moves unverified
loans to the next opening day for up to three follow-up attempts. Cancelling a queued
follow-up stops it. A manual check takes its own bag snapshot. The
`return_check_result` event and notification report `booked_late`, `still_missing`
and `unverified` loans when an attempt verifies loans or finishes the follow-up.
