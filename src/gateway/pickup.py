"""Pickup planner: the cheapest/quickest ways to get a title, given your preferred branches.

Pure logic over an ItemDetail - no IO, fully unit-testable. Fees follow VÖBB's published
fee table (Bereitstellung 1,00 €, Hintransport 1,00 €, Rücktransport 1,00 €, Lieferung
nach Hause 3,50 € incl. Bereitstellung; due even if not collected). They are configurable
because they can change; the order confirmation page is the source of truth.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from voebb import Copy, ItemDetail

from .places import site_of

OptionKind = Literal["walk_in", "hold", "order_to_branch", "reserve", "home_delivery"]
SITE_PICKUP = {"AGB / KiJuBi": "ZLB: Amerika-Gedenkbibliothek (AGB)"}


@dataclass(frozen=True)
class Fees:
    holding: float = 1.00  # Bereitstellung / realisierte Vormerkung / Bestellwunsch
    transport: float = 1.00  # Hintransport to another branch
    return_transport: float = 1.00  # when returned at a branch that doesn't own the copy
    home_delivery: float = 3.50  # incl. Bereitstellung


@dataclass(frozen=True)
class PickupOption:
    kind: OptionKind
    pickup_branch: str  # where you collect it ("" = home delivery)
    source_branch: str  # branch owning the copy that would be used
    fee: float  # charged by VÖBB for this option (due even if not collected)
    possible_extra_fee: float  # e.g. return transport if you return it at the pickup branch
    available_now: bool
    expected: str  # human hint about timing
    needs_order: bool  # True -> use order_item; False -> just go there
    note: str = ""

    @property
    def summary(self) -> str:
        where = self.pickup_branch or "home"
        cost = "free" if self.fee == 0 else f"{self.fee:.2f} €"
        return f"{self.kind} @ {where}: {cost}, {self.expected}"


def _pref_index(branch: str, preferred: list[str]) -> int | None:
    low = branch.casefold()
    return next((i for i, p in enumerate(preferred) if p.casefold() in low), None)


def is_magazin(copy: Copy) -> bool:
    """Closed stacks: the copy has to be ordered to the pickup shelf ("Bereitstellung")."""
    return "magazin" in f"{copy.location} {copy.status}".casefold()


def magazin_pickup(copy: Copy) -> str:
    return SITE_PICKUP.get(site_of(copy.branch), copy.branch)


def is_preferred(branch: str, preferred: list[str]) -> bool:
    return _pref_index(branch, preferred) is not None


@dataclass(frozen=True)
class BranchSplit:
    """Branches with a copy on the shelf, split into the person's preferred ones and the
    rest of VÖBB. ``known`` is False when the person has no preferred branches."""

    mine: tuple[str, ...]
    other: tuple[str, ...]
    known: bool

    @property
    def any(self) -> bool:
        return bool(self.mine or self.other)


def split_available(
    branches: list[str] | tuple[str, ...],
    preferred: list[str],
    distance: Callable[[str], float | None] | None = None,
) -> BranchSplit:
    """Preferred branches in preference order; the others nearest first (if ``distance``
    knows them), then by name."""
    ordered = sorted(
        set(branches),
        key=lambda b: (_pref_index(b, preferred) is None, _pref_index(b, preferred) or 0, b),
    )
    mine = tuple(b for b in ordered if is_preferred(b, preferred))
    other = [b for b in ordered if not is_preferred(b, preferred)]
    if distance:
        other.sort(key=lambda b: (distance(b) is None, distance(b) or 0.0))  # stable: names
    other = tuple(other)
    return BranchSplit(mine, other, bool(preferred))


def _earliest_due(copies: list[Copy]) -> date | None:
    dates = [c.due_date for c in copies if c.due_date]
    return min(dates) if dates else None


def plan_pickup(
    item: ItemDetail,
    preferred: list[str],
    fees: Fees = Fees(),
    *,
    allow_home_delivery: bool = False,
) -> list[PickupOption]:
    """Options ordered best-first. Empty list = no lendable copies known."""
    copies = list(item.copies)
    if not copies:
        return []
    available = [c for c in copies if c.available]
    lent = [c for c in copies if c.available is False]
    shelf = [c for c in available if not is_magazin(c)]
    pref_available = sorted(
        (c for c in shelf if _pref_index(c.branch, preferred) is not None),
        key=lambda c: _pref_index(c.branch, preferred) or 0,
    )
    other_available = [c for c in shelf if _pref_index(c.branch, preferred) is None]
    target = preferred[0] if preferred else ""
    options: list[PickupOption] = []

    # 1. On the shelf at a preferred branch: just go (or have it held for 1 €).
    for copy in pref_available:
        options.append(
            PickupOption(
                "walk_in",
                copy.branch,
                copy.branch,
                0.0,
                0.0,
                True,
                "now (while it lasts)",
                False,
                f"shelf mark {copy.shelf_mark}".strip() if copy.shelf_mark else "",
            )
        )
    for branch in dict.fromkeys(c.branch for c in pref_available):
        options.append(
            PickupOption(
                "hold",
                branch,
                branch,
                fees.holding,
                0.0,
                True,
                "held for you after VÖBB prepares it",
                True,
                "only worth it if you can't go today",
            )
        )

    closed_stacks = {}
    shelf_sites = {site_of(copy.branch) for copy in shelf}
    for copy in available:
        if is_magazin(copy) and site_of(copy.branch) not in shelf_sites:
            closed_stacks.setdefault(magazin_pickup(copy), copy)
    for pickup, copy in closed_stacks.items():
        options.append(
            PickupOption(
                "hold",
                pickup,
                copy.branch,
                0.0,
                0.0,
                True,
                "after VÖBB prepares the copy from the Magazin",
                True,
            )
        )

    # 2. On the shelf elsewhere: order it to your preferred branch (or go there).
    if other_available and target and not pref_available:
        source = other_available[0]
        options.append(
            PickupOption(
                "order_to_branch",
                target,
                source.branch,
                fees.holding + fees.transport,
                fees.return_transport,
                True,
                "after transport between libraries (days)",
                True,
                "return it at the owning branch to avoid the return-transport fee",
            )
        )
    for copy in other_available:
        options.append(
            PickupOption(
                "walk_in",
                copy.branch,
                copy.branch,
                0.0,
                0.0,
                True,
                "now (while it lasts)",
                False,
                "not one of your preferred branches",
            )
        )

    # 3. Nothing on the shelf: reserve, ideally a copy your preferred branch owns.
    if not available and lent:
        owned_by_pref = [c for c in lent if _pref_index(c.branch, preferred) is not None]
        due = _earliest_due(owned_by_pref or lent)
        when = (
            f"when a copy comes back (earliest due {due:%d.%m.%Y})"
            if due
            else "when a copy comes back"
        )
        if owned_by_pref:
            src = owned_by_pref[0]
            options.append(
                PickupOption(
                    "reserve", src.branch, src.branch, fees.holding, 0.0, False, when, True
                )
            )
        elif target:
            options.append(
                PickupOption(
                    "reserve",
                    target,
                    lent[0].branch,
                    fees.holding + fees.transport,
                    fees.return_transport,
                    False,
                    when,
                    True,
                )
            )
        else:
            src = lent[0]
            options.append(
                PickupOption(
                    "reserve", src.branch, src.branch, fees.holding, 0.0, False, when, True
                )
            )

    # 4. Home delivery as the convenience option.
    if allow_home_delivery and (available or lent):
        options.append(
            PickupOption(
                "home_delivery",
                "",
                (available or lent)[0].branch,
                fees.home_delivery,
                0.0,
                bool(available),
                "by post/courier (days)",
                True,
            )
        )
    return options
