"""View models: what the pages show, from cached data - shared by the server-rendered web
app (gateway.web) and the SPA's JSON API (gateway.spa_api, docs/SPA_API.md).

No HTML here and no request handling. Reads go through VoebbService (``swr=True`` for the
JSON API: an expired card answers at once and refreshes in the background). Texts are
translated with the request's language (``gateway.i18n``), like the pages.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from voebb import VoebbError
from voebb.throttle import today_berlin

from . import hours
from .i18n import CURRENT, ngettext, translate_generated
from .i18n import gettext as _
from .jobs import Job
from .pickup import is_preferred
from .places import same_site, site_of
from .service import ACCOUNT, VoebbService
from .visit import TRIP_TTL as TRIP_TTL  # re-exported for gateway.web
from .visit import (
    loan_key,
    shelf_key,
    text_key,
    trip_bag,
    trip_keep,
)
from .visit import trip_cache_key as trip_cache_key
from .visit import trip_keep_put as trip_keep_put
from .visit import wish_series as wish_series
from .visit import wishes_at as _visit_wishes_at


def money(euros: float) -> str:
    """'1.00 €' / '1,00 €'."""
    text = f"{euros:.2f} €"
    return text.replace(".", ",") if CURRENT.get() in ("de", "sk") else text


CARD_WARN_DAYS = 30


WEEK_DAYS = 7  # "due this week": within this many days


def due_group(loan: Any) -> str:
    """Loans list sections: overdue / week (due within WEEK_DAYS) / later."""
    d = loan.days_left
    return "later" if d is None or d > WEEK_DAYS else "overdue" if d < 0 else "week"


LOAN_SORTS: dict[str, Callable[[tuple[dict, Any]], Any]] = {
    "due": lambda r: (r[1].due_date or date.max, text_key(r[1].title)),
    "title": lambda r: (text_key(r[1].title), r[1].due_date or date.max),
    "author": lambda r: (text_key(r[1].author), text_key(r[1].title)),
}


def ago(ts: float) -> str:
    minutes = max(0, int((time.time() - ts) // 60))
    if minutes < 60:
        return ngettext("{n} minute ago", "{n} minutes ago", minutes)
    if minutes < 48 * 60:
        return ngettext("{n} hour ago", "{n} hours ago", minutes // 60)
    return ngettext("{n} day ago", "{n} days ago", minutes // 1440)


TRIP_SORTS: dict[str, Callable[[tuple[dict, Any]], Any]] = {
    "shelf": lambda r: (shelf_key(r[1].shelf_mark), text_key(r[1].title)),
    "title": LOAN_SORTS["title"],
    "author": LOAN_SORTS["author"],
    "due": LOAN_SORTS["due"],
    "card": lambda r: (r[0].get("display_name", ""), shelf_key(r[1].shelf_mark)),
}


async def load_people(service: VoebbService, *, swr: bool = False) -> list[dict[str, Any]]:
    """Each card: loans + summary, or the error (Loans and Cards pages). ``swr``: an
    expired card is shown at once and read again in the background (JSON API)."""
    people = []
    for name, fetched in (await service.all_accounts(swr=swr)).items():
        entry: dict[str, Any] = {"name": name, "display_name": service.display_name(name)}
        if isinstance(fetched, VoebbError):
            entry["error"] = f"{type(fetched).__name__}: {fetched}"
        else:
            account = fetched.data
            valid = account.summary.card_valid_until
            entry.update(
                as_of=fetched.describe(),
                as_of_short=as_of_text(fetched.fetched_at.timestamp()).split(" (")[0],
                fetched_ts=fetched.fetched_at.timestamp(),
                stale=fetched.source == "stale",
                source=fetched.source,
                refreshing=fetched.refreshing,
                warning=fetched.warning,
                summary=account.summary,
                loans=account.loans,
                card_expired=bool(valid and valid < today_berlin()),
                card_expires_soon=bool(
                    valid and 0 <= (valid - today_berlin()).days <= CARD_WARN_DAYS
                ),
            )
        people.append(entry)
    return people


async def bag_state(service: VoebbService, branch: str, bag: list[str], key: str) -> dict:
    """Totals for the trip header after a toggle (same numbers as the page)."""
    loans = [loan for p in await load_people(service) for loan in p.get("loans", [])]
    keep = set((await trip_keep(service, branch))["keep"])
    here = [
        loan for loan in loans if same_site(loan.library, branch) and loan_key(loan) not in keep
    ]
    extra = [
        loan for loan in loans if not same_site(loan.library, branch) and loan_key(loan) in bag
    ]
    packed = sum(1 for loan in here if loan_key(loan) in bag) + len(extra)
    total = len(here) + len(extra)
    fees = len(extra) * service.settings.fee_return_transport
    return {
        "in_bag": key in bag,
        "count_text": _("{packed} of {total} in the bag", packed=packed, total=total),
        "fees_text": _("+ {fees} return fees", fees=money(fees)) if fees else "",
        "percent": round(100 * packed / total) if total else 0,
        "packed": packed,
        "total": total,
    }


async def packing(service: VoebbService, loans: list[Any]) -> tuple[dict[str, str], set[str]]:
    """For the Loans page: which loans are in a trip bag (key -> branch) or stay home."""
    in_bag: dict[str, str] = {}
    staying: set[str] = set()
    for branch in sorted({loan.library for loan in loans if loan.library}):
        in_bag |= dict.fromkeys(await trip_bag(service, branch), branch)
        staying |= set((await trip_keep(service, branch))["keep"])
    return in_bag, staying


ORDER_SHOW_DAYS = 10  # Pick up tab: orders placed through the gateway, this many days back


async def recent_orders(service: VoebbService, branch: str) -> list[dict[str, Any]]:
    """Recent order attempts for this site, newest first, without contacting VÖBB."""
    since = time.time() - ORDER_SHOW_DAYS * 86400
    out = []
    for e in await service.store.recent_events(200):
        if e["ts"] < since:
            break
        if e["kind"] not in ("ordered", "order_unknown") or not same_site(
            e.get("pickup", ""), branch
        ):
            continue
        detail = await service.peek_item(e.get("item_id", ""))
        out.append(
            {
                **e,
                "title": e.get("title") or (detail.title if detail else e.get("item_id", "")),
                "media": e.get("media") or (detail.media_type if detail else ""),
                "isbn": e.get("isbn") or (detail.isbn if detail else ""),
                "verified": e["kind"] == "ordered" and e.get("verified", False),
                "when": datetime.fromtimestamp(e["ts"], hours.BERLIN),
            }
        )
    return out


def as_of_text(ts: float) -> str:
    """'14:02 (12 minutes ago)' - when data was read from VÖBB (the oldest card)."""
    if not ts:
        return ""
    when = datetime.fromtimestamp(ts, hours.BERLIN)
    day = "" if when.date() == datetime.now(hours.BERLIN).date() else when.strftime("%d.%m. ")
    return f"{day}{when:%H:%M} ({ago(ts)})"


# ------------------------------------------------------------------- visit


def visit_sites(
    service: VoebbService, loans: list[tuple[dict, Any]], branches: list[str]
) -> dict[str, dict[str, Any]]:
    """Visit without a library chosen: one entry per site with loans or a favourite
    library (``branches`` = the known branch names): ``{site: {branch, n}}``."""
    sites: dict[str, dict[str, Any]] = {}
    for _p, loan in loans:
        if loan.library:
            site = sites.setdefault(site_of(loan.library), {"branch": loan.library, "n": 0})
            site["n"] += 1
    prefs = [b for r in service.readers for b in service.reader_branches(r.id)]
    for name in branches:  # the favourite libraries, even without loans
        if prefs and is_preferred(name, prefs):
            sites.setdefault(site_of(name), {"branch": name, "n": 0})
    return sites


@dataclass
class Visit:
    """One library visit (a site: AGB and KiJuBi are one), Return / Find / Pick up."""

    branch: str
    site: str
    people: list[dict[str, Any]]
    loans: list[tuple[dict, Any]]  # everyone's, by due date
    returns: list[tuple[dict, Any]]  # to bring back here (not staying home)
    kept: list[tuple[dict, Any]]  # stay home on this trip (to renew)
    other: list[tuple[dict, Any]]  # loans from other libraries
    extra: list[Any]  # other libraries' loans packed into this bag (return fee)
    bag: list[str]  # loan keys in the bag, in packing order
    keep_state: dict[str, Any]  # {"keep": [...], "results": {key: {ok, message}}}
    wishes: dict[str, Any]  # wishes_at()
    ordered: list[dict[str, Any]]  # recent_orders()
    fee: float  # return-transport fee per loan from another library
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def packed_here(self) -> int:
        bag = set(self.bag)
        return sum(1 for _p, loan in self.returns if loan_key(loan) in bag)

    @property
    def packed(self) -> int:
        return self.packed_here + len(self.extra)

    @property
    def total(self) -> int:
        return len(self.returns) + len(self.extra)

    @property
    def percent(self) -> int:
        return round(100 * self.packed / self.total) if self.total else 0

    @property
    def extra_fees(self) -> float:
        return len(self.extra) * self.fee

    @property
    def bagged(self) -> list[tuple[dict, Any]]:
        """Loans in the bag, last packed first."""
        order = {k: i for i, k in enumerate(self.bag)}
        return sorted(
            [(p, loan) for p, loan in self.loans if loan_key(loan) in order],
            key=lambda r: -order.get(loan_key(r[1]), 0),
        )

    @property
    def ready(self) -> list[dict[str, Any]]:
        """Cards with something waiting on the pickup shelf."""
        return [p for p in self.people if p.get("summary") and p["summary"].ready_for_pickup]

    @property
    def waiting_reservations(self) -> int:
        return sum((p["summary"].reservations or 0) for p in self.people if p.get("summary"))


async def visit(
    service: VoebbService,
    branch: str,
    *,
    people: list[dict[str, Any]] | None = None,
    swr: bool = False,
) -> Visit:
    """Everything the visit page shows for ``branch`` (cached data; the cards may be read
    from VÖBB when their cache expired - with ``swr`` in the background)."""
    people = people if people is not None else await load_people(service, swr=swr)
    loans = [(p, loan) for p in people for loan in p.get("loans", [])]
    loans.sort(key=LOAN_SORTS["due"])
    bag = await trip_bag(service, branch)
    keep_state = await trip_keep(service, branch)
    keep = set(keep_state["keep"])
    here = [(p, loan) for p, loan in loans if same_site(loan.library, branch)]
    other = [(p, loan) for p, loan in loans if not same_site(loan.library, branch)]
    return Visit(
        branch=branch,
        site=site_of(branch),
        people=people,
        loans=loans,
        returns=[(p, loan) for p, loan in here if loan_key(loan) not in keep],
        kept=[(p, loan) for p, loan in here if loan_key(loan) in keep],
        other=other,
        extra=[loan for _p, loan in other if loan_key(loan) in set(bag)],
        bag=bag,
        keep_state=keep_state,
        wishes=await wishes_at(service, branch),
        ordered=await recent_orders(service, branch),
        fee=service.settings.fee_return_transport,
    )


# ------------------------------------------------------------------- jobs


async def _cached_loans(service: VoebbService) -> dict[str, tuple[str, Any]]:
    out: dict[str, tuple[str, Any]] = {}
    for name in service.account_names:
        entry = await service.store.cache_get(f"account:{name}")
        if entry is None:
            continue
        try:
            account = ACCOUNT.validate_python(entry.value)
        except ValueError:
            continue
        out.update({f"{name}|{loan_key(loan)}": (name, loan) for loan in account.loans})
    return out


async def refresh_loans(service: VoebbService, job: Job) -> None:
    """Job ``refresh_loans``: read every card again (~9 requests each, one after the
    other). Result: what disappeared since the last read (returned and registered by the
    library), what is new, and the cards that could not be read."""
    before = await _cached_loans(service)
    errors = []
    for name in service.account_names:
        try:
            fetched = await service.account(name, refresh=True)
            if fetched.warning:
                errors.append(
                    f"{service.display_name(name)}: {translate_generated(fetched.warning)}"
                )
        except VoebbError as err:
            errors.append(f"{service.display_name(name)}: {translate_generated(str(err))}")
        await job.step()
    after = await _cached_loans(service)

    def row(name: str, loan: Any) -> dict[str, str]:
        return {"title": loan.title, "who": service.display_name(name), "card": name}

    job.result = {
        "returned": [row(*before[k]) for k in before if k not in after],
        "new": [row(*after[k]) for k in after if k not in before],
        "errors": errors,
    }


async def wishes_at(service: VoebbService, branch: str, reader: str = "") -> dict[str, Any]:
    """Everyone's wishes at one site from cached item pages (gateway.visit.wishes_at); shelf
    misses are those of ``reader`` (default reader when empty)."""
    return await _visit_wishes_at(service, branch, service.resolve_reader(reader))
