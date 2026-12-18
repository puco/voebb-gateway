"""View models: what the pages show, from cached data - shared by the server-rendered web
app (gateway.web) and the SPA's JSON API (gateway.spa_api, docs/SPA_API.md).

No HTML here and no request handling. Reads go through VoebbService (``swr=True`` for the
JSON API: an expired card answers at once and refreshes in the background). Texts are
translated with the request's language (``gateway.i18n``), like the pages.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from books.models import nfc
from voebb import VoebbError
from voebb.throttle import today_berlin

from . import hours
from .i18n import CURRENT, ngettext, translate_generated
from .i18n import gettext as _
from .jobs import Job
from .pickup import is_magazin, is_preferred
from .places import same_site, site_key, site_of
from .series import parse_series_title
from .service import ACCOUNT, ITEM, VoebbService
from .store import WishlistEntry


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


def text_key(text: str) -> tuple[bool, str]:
    folded = nfc(text).casefold().strip()
    return (not folded or len(folded) < 2, folded)  # empty / placeholder ("X") last


def shelf_key(mark: str) -> tuple:
    """Natural order of shelf marks: "1.2 LANG" < "1.10 ABC" < "Mus 400 VIOL"; empty last."""
    parts = re.findall(r"\d+|[^\d\s.]+", nfc(mark or "").casefold())
    return (not parts, [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts])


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


TRIP_TTL = 3 * 86400  # a packed bag / what stays home is remembered this long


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


def loan_key(loan: Any) -> str:
    """Identifies a loan in the trip bag (barcode; title + due date as a fallback)."""
    return loan.barcode or f"{loan.title}|{loan.due_date}"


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


def trip_cache_key(branch: str) -> str:
    """Per site: AGB and KiJuBi share one bag (one building, the same return machines)."""
    return "trip:" + hashlib.sha256(site_key(branch).encode()).hexdigest()[:16]


async def trip_bag(service: VoebbService, branch: str) -> list[str]:
    entry = await service.store.cache_get(trip_cache_key(branch))
    return list(entry.value) if entry and entry.fresh and isinstance(entry.value, list) else []


async def trip_keep(service: VoebbService, branch: str) -> dict[str, Any]:
    """Loans that stay home on this trip (to be renewed) and how their renewal went:
    ``{"keep": [key, ...], "results": {key: {"ok": bool, "message": str}}}``."""
    entry = await service.store.cache_get("keep" + trip_cache_key(branch))
    value = entry.value if entry and entry.fresh and isinstance(entry.value, dict) else {}
    return {"keep": list(value.get("keep", [])), "results": dict(value.get("results", {}))}


async def trip_keep_put(service: VoebbService, branch: str, state: dict[str, Any]) -> None:
    state = {"keep": state["keep"][:300], "results": state["results"]}
    await service.store.cache_put("keep" + trip_cache_key(branch), state, TRIP_TTL)


async def set_bag(
    service: VoebbService, branch: str, key: str = "", put: str = "", clear: bool = False
) -> list[str]:
    """Tick a loan into (``put="in"``) or out of (``"out"``) the bag for this site's trip;
    without ``put`` the key toggles, ``clear`` empties the bag first. A loan that stays home
    never goes in. Returns the bag in packing order."""
    key = key[:120]
    async with service.trip_lock(site_key(branch)):
        bag = [] if clear else await trip_bag(service, branch)
        if key:
            want = (key not in bag) if put not in ("in", "out") else put == "in"
            if key in (await trip_keep(service, branch))["keep"]:
                want = False
            bag = [k for k in bag if k != key] + ([key] if want else [])
        bag = bag[:300]
        await service.store.cache_put(trip_cache_key(branch), bag, TRIP_TTL)
    return bag


async def set_keep(service: VoebbService, branch: str, key: str, put: str = "in") -> dict[str, Any]:
    """A loan stays home on this trip (``put="in"``, to renew it; it leaves the bag) or goes
    back to the ones to return (``"out"``). Returns the keep state."""
    key = key[:120]
    async with service.trip_lock(site_key(branch)):
        state = await trip_keep(service, branch)
        state["keep"] = [k for k in state["keep"] if k != key]
        state["results"].pop(key, None)
        if put == "in":
            state["keep"].append(key)
            bag = [k for k in await trip_bag(service, branch) if k != key]
            await service.store.cache_put(trip_cache_key(branch), bag, TRIP_TTL)
        await trip_keep_put(service, branch, state)
    return state


VISIT_CHECKS = 40  # titles per wishlist check of one site (~2 VÖBB requests each)


async def visit_check_work(service: VoebbService, branch: str) -> tuple[int, Callable[[Job], Any]]:
    """The "Check now" of a site's wishes: the titles that have (or may have) a copy there,
    longest unchecked first, at most VISIT_CHECKS. Returns (count, job work)."""
    wishes = await wishes_at(service, branch)
    entries = [e for e in await service.wishlist("all") if not e.pending]
    by_item: dict[str, list[WishlistEntry]] = {}
    for e in entries:
        by_item.setdefault(e.item_id, []).append(e)
    todo = sorted(
        wishes["to_check"],
        key=lambda i: (
            min((e.last_checked_at or 0) for e in by_item.get(i, [])) if by_item.get(i) else 0
        ),
    )[:VISIT_CHECKS]

    async def work(job: Job) -> None:
        for item_id in todo:
            for n, entry in enumerate(by_item.get(item_id, [])):
                after = await service.wishlist_check(entry, refresh=n == 0)
                if after and after.last_error and "budget" in after.last_error.casefold():
                    job.error = _("The daily VÖBB budget is used up - try again tomorrow.")
                    return
            await job.step()

    return len(todo), work


async def packing(service: VoebbService, loans: list[Any]) -> tuple[dict[str, str], set[str]]:
    """For the Loans page: which loans are in a trip bag (key -> branch) or stay home."""
    in_bag: dict[str, str] = {}
    staying: set[str] = set()
    for branch in sorted({loan.library for loan in loans if loan.library}):
        in_bag |= dict.fromkeys(await trip_bag(service, branch), branch)
        staying |= set((await trip_keep(service, branch))["keep"])
    return in_bag, staying


async def wishes_at(service: VoebbService, branch: str) -> dict[str, Any]:
    """Everyone's wishlist at one site, from the cached item pages (no VÖBB request):
    on the shelf (Freihand, sorted by shelf mark), in the Magazin (order ahead), lent, and
    titles never checked. Wishes for the same record are merged (who: several readers)."""
    merged: dict[str, dict[str, Any]] = {}
    for e in await service.wishlist("all"):
        if e.pending:
            continue
        series, number, own = wish_series(e)
        w = merged.setdefault(
            e.item_id,
            {
                "item_id": e.item_id,
                "title": own,
                "author": e.author,
                "who": [],
                "isbn": "",
                "series": series,
                "number": number,
            },
        )
        w["who"].append(e.account)
    out: dict[str, Any] = {"shelf": [], "magazin": [], "lent": [], "unknown": [], "elsewhere": 0}
    checked: list[float] = []
    for w in merged.values():
        entry = await service.store.cache_get(f"item:{w['item_id']}")
        try:
            detail = ITEM.validate_python(entry.value) if entry else None
        except ValueError:
            detail = None
        if entry is None or detail is None:
            out["unknown"].append(w)
            continue
        checked.append(entry.fetched_at)
        if not w["title"] and (part := parse_series_title(detail.title)):
            w.update(title=part.title, series=w["series"] or part.series, number=part.number)
        w.update(
            title=w["title"] or detail.title,
            author=w["author"] or detail.author,
            isbn=detail.isbn or "",
            media=detail.media_type,
            url=detail.url,
            checked_at=entry.fetched_at,
        )
        copies = [c for c in detail.copies if same_site(c.branch, branch)]
        if not copies:
            out["elsewhere"] += 1
            continue
        free = [c for c in copies if c.available]
        shelf = [c for c in free if not is_magazin(c)]
        if shelf:
            out["shelf"].append({**w, "copies": shelf})
        elif free:
            out["magazin"].append({**w, "copies": free})
        else:
            dues = [c.due_date for c in copies if c.due_date]
            out["lent"].append({**w, "copies": copies, "due": min(dues) if dues else None})
    by_shelf = lambda w: (shelf_key(w["copies"][0].shelf_mark), text_key(w["title"]))  # noqa: E731
    out["shelf"].sort(key=by_shelf)
    out["magazin"].sort(key=by_shelf)
    out["lent"].sort(key=lambda w: (w["due"] or date.max, text_key(w["title"])))
    out["oldest"] = min(checked) if checked else None
    out["to_check"] = [
        w["item_id"] for k in ("shelf", "magazin", "lent", "unknown") for w in out[k]
    ]
    return out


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


def wish_series(e: WishlistEntry, title: str = "") -> tuple[str, int | None, str]:
    """(series, number, own title) of a wish: as stored (Series page), else read from its
    VÖBB title ("Woodwalkers. - [Band 5]. Feindliche Spuren")."""
    title = title or e.title
    part = parse_series_title(title)
    own = part.title if part else title
    if e.series:
        return e.series, e.series_number, own
    return (part.series, part.number, own) if part else ("", None, title)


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
