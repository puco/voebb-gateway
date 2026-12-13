from __future__ import annotations

from datetime import date

from gateway.pickup import Fees, plan_pickup
from voebb import Copy, ItemDetail

PANKOW = "Pankow: Janusz-Korczak-Bibliothek"
PBERG = "Pankow: Bibliothek am Wasserturm"
MITTE = "Mitte: Philipp-Schaeffer-Bibliothek"
PREFERRED = ["Janusz-Korczak", "Wasserturm"]


def item(*copies: Copy) -> ItemDetail:
    return ItemDetail(item_id="AK1", title="Die Verwandlung", copies=copies)


def test_on_shelf_at_preferred_branch_is_free_walk_in_first():
    options = plan_pickup(
        item(Copy(PANKOW, available=True), Copy(MITTE, available=True)), PREFERRED
    )
    first = options[0]
    assert first.kind == "walk_in" and first.pickup_branch == PANKOW and first.fee == 0
    assert any(o.kind == "hold" and o.fee == 1.0 for o in options)
    assert not any(o.kind == "order_to_branch" for o in options)  # no need to ship


def test_only_elsewhere_suggests_ordering_to_first_preferred_branch():
    options = plan_pickup(item(Copy(MITTE, available=True)), PREFERRED)
    order = next(o for o in options if o.kind == "order_to_branch")
    assert order.pickup_branch == "Janusz-Korczak"
    assert order.source_branch == MITTE
    assert order.fee == 2.0 and order.possible_extra_fee == 1.0
    assert options[0] is order  # ranked above walking to a non-preferred branch


def test_all_lent_prefers_copy_owned_by_preferred_branch():
    options = plan_pickup(
        item(
            Copy(MITTE, available=False, due_date=date(2027, 1, 5)),
            Copy(PBERG, available=False, due_date=date(2027, 1, 20)),
        ),
        PREFERRED,
    )
    (reserve,) = [o for o in options if o.kind == "reserve"]
    assert reserve.pickup_branch == PBERG and reserve.fee == 1.0  # no transport needed
    assert "20.01.2027" in reserve.expected


def test_all_lent_elsewhere_reserve_with_transport():
    options = plan_pickup(item(Copy(MITTE, available=False, due_date=date(2027, 1, 5))), PREFERRED)
    (reserve,) = options
    assert reserve.pickup_branch == "Janusz-Korczak" and reserve.fee == 2.0
    assert "05.01.2027" in reserve.expected


def test_home_delivery_only_when_allowed_and_fees_configurable():
    copies = item(Copy(MITTE, available=True))
    assert not any(o.kind == "home_delivery" for o in plan_pickup(copies, PREFERRED))
    options = plan_pickup(copies, PREFERRED, Fees(home_delivery=4.0), allow_home_delivery=True)
    assert next(o for o in options if o.kind == "home_delivery").fee == 4.0


def test_no_copies_no_options():
    assert plan_pickup(item(), PREFERRED) == []


def test_magazin_requires_preparation_and_unknown_copy_is_not_lent():
    closed_stacks = Copy(PANKOW, available=True, location="Magazin")
    (option,) = plan_pickup(item(closed_stacks), PREFERRED)
    assert option.needs_order and option.kind == "hold"
    assert plan_pickup(item(Copy(PANKOW)), PREFERRED, allow_home_delivery=True) == []
