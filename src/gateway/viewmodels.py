"""View models: what the pages show, from cached data - shared by the server-rendered web
app (gateway.web) and the SPA's JSON API (gateway.spa_api, docs/SPA_API.md).

No HTML here and no request handling. Reads go through VoebbService (``swr=True`` for the
JSON API: an expired card answers at once and refreshes in the background). Texts are
translated with the request's language (``gateway.i18n``), like the pages.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from books.models import nfc
from voebb import BudgetExhausted, TrafficLimited, VoebbError
from voebb.parsers import split_platform
from voebb.throttle import today_berlin

from . import hours
from .directory import branch_status, week_on
from .games import platform_label
from .i18n import CURRENT, ngettext, translate_generated
from .i18n import gettext as _
from .jobs import Job
from .pickup import is_magazin, is_preferred, split_available
from .places import Places, same_site, site_key, site_of
from .readlog import ReadLog
from .series import parse_series_title, sub_series_key
from .service import ACCOUNT, ITEM, VoebbService
from .store import WishlistEntry, pending_key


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


# ------------------------------------------- wishlist, item, series (moved from web.py)


BULK_DISCOVER_MAX = 20  # each placeholder costs one background catalogue search


# wishlist status filters (chips) -> the row statuses they show
WISH_FILTERS = {"shelf": ("shelf",), "magazin": ("magazin",), "lent": ("lent", "nothere")}


WISH_PLACES = 2  # shelf marks shown per wish; the rest is "+N"


WISH_CHECKS = VISIT_CHECKS  # titles per "Check now" on the wishlist page


ITEM_COST = 2  # VÖBB requests per item page (voebb.client: get_item)


async def readlog(service: VoebbService) -> ReadLog:
    """Loan history + read marks of everyone (no VÖBB request)."""
    return ReadLog(await history(service), await service.store.read_marks())


async def history(service: VoebbService) -> list[dict[str, Any]]:
    """Everyone's loan history (no VÖBB request). Rows from before v5 get their ISBN /
    record id from the cover cache once."""
    store = service.store
    history = await store.history_all()
    for row in history:
        if not (row.get("isbn") or row.get("item_id")) and (
            cached := await store.cache_get(f"cover:{row['key']}")
        ):
            isbn, item_id = cached.value.get("isbn", ""), cached.value.get("item_id", "")
            if isbn or item_id:
                await store.history_link(row["key"], isbn, item_id)
                row["isbn"], row["item_id"] = isbn, item_id
    return history


def day_names() -> list[str]:
    return [_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")]


def day_date(d: date) -> str:
    """'Sat 13.12.'"""
    return f"{day_names()[d.weekday()]} {d:%d.%m.}"


def hours_status(state: hours.Status | None, weekday: int) -> str:
    """'Open until 19:00' / 'Closed, opens Tue 10:00' (plain text, for the map)."""
    if state is None:
        return _("hours unknown")
    if state.open_now and state.until:
        return _("Open") + " " + _("until {time}", time=f"{state.until:%H:%M}")
    if state.next_time is not None and state.next_day is not None:
        when = f"{state.next_time:%H:%M}"
        if state.next_day != weekday:
            when = f"{day_names()[state.next_day]} {when}"
        return _("Closed") + ", " + _("opens {when}", when=when)
    return _("Closed")


def weeks(place: dict, now: datetime) -> tuple[hours.Week | None, hours.Week | None]:
    """Opening and service-desk weeks in force on ``now``'s date (announced special hours
    from VÖBB's directory win over the regular week)."""
    opening, staffed = week_on(place, now.date())
    return hours.parse(opening), hours.parse(staffed)


def copy_rows(
    item: Any, preferred: list[str], places: Places, show_all: bool
) -> list[dict[str, Any]]:
    """Item page: one row per copy - the person's libraries first, then nearest first.
    Without ``show_all`` (and with preferred branches) only their libraries' copies."""
    now = datetime.now(hours.BERLIN)
    rows = []
    for copy in item.copies:
        mine = bool(preferred) and is_preferred(copy.branch, preferred)
        if preferred and not show_all and not mine:
            continue
        place = places.branch(copy.branch) or {}
        week, _staffed = weeks(place, now)
        if copy.available and is_magazin(copy):
            kind, text = "magazin", _("in the Magazin")
        elif copy.available:
            kind, text = "ok", _("available")
        elif copy.due_date:
            kind, text = "lent", _("lent until {date}", date=copy.due_date.strftime("%d.%m."))
        else:
            kind, text = "off", copy.status or _("not available")
        rows.append(
            {
                "c": copy,
                "mine": mine,
                "km": places.km(copy.branch),
                "hours": hours_status(branch_status(place, week, now), now.weekday())
                if week
                else "",
                "kind": kind,
                "text": text,
            }
        )
    rows.sort(key=lambda r: (not r["mine"], r["km"] is None, r["km"] or 0.0, r["c"].branch))
    return rows


def series_marks(overview: Any, who: str, readlog: ReadLog, wished: list[Any]) -> dict:
    """Series page: per volume (by index) whether the reader read it / wished it, and the
    next volume for them (the first one neither read nor on loan)."""
    wished_ids = {e.item_id for e in wished}
    wished_titles = {e.title.casefold() for e in wished if e.title}
    read, wish = set(), set()
    nxt = None
    for i, volume in enumerate(overview.volumes if overview else []):
        book = volume.book
        hits = readlog.find(
            item_id=volume.item_id or "",
            isbn=book.isbn or "",
            title=book.title,
            author=book.authors[0] if book.authors else "",
        )
        if any(h.account == who and h.kind != "now" for h in hits):
            read.add(i)
        if (volume.item_id and volume.item_id in wished_ids) or book.title.casefold() in (
            wished_titles
        ):
            wish.add(i)
        if nxt is None and i not in read and volume.status != "on_loan":
            nxt = i
    return {"read": read, "wished": wish, "next": nxt}


def wish_all(overview: Any, marks: dict) -> dict[str, Any]:
    """Series page, "Wish all unread": every volume the reader has not read, is not on loan
    and not wished yet, in reading order. Volumes without a VÖBB record are looked up in the
    background (one catalogue search each), so at most BULK_DISCOVER_MAX of those per click;
    the next click adds the next ones."""
    picks: list[str] = []
    left = 0
    lookups = 0
    for i, v in enumerate(overview.volumes if overview else []):
        if i in marks["read"] or i in marks["wished"] or v.status == "on_loan":
            continue
        if not v.item_id and lookups >= BULK_DISCOVER_MAX:
            left += 1
            continue
        lookups += not v.item_id
        pick = {
            "id": v.item_id,
            "isbn": v.book.isbn,
            "title": v.book.title,
            "author": v.book.authors[0] if v.book.authors else "",
            "series": v.series or overview.series,
            "no": v.number,
        }
        picks.append(json.dumps(pick, ensure_ascii=False))
    return {"picks": picks, "left": left}


def series_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wishes in the order they were added, except that one reader's wishes of a series stay
    together in volume order, where the first of them was added: in a series that is read
    in order, the next volume comes first."""
    first: dict[tuple[str, str], float] = {}
    for row in rows:
        e = row["entry"]
        if row["series"]:
            key = (e.account, sub_series_key(row["series"]))
            first[key] = min(first.get(key, e.added_at), e.added_at)

    def rank(row: dict[str, Any]) -> tuple:
        e = row["entry"]
        key = (e.account, sub_series_key(row["series"])) if row["series"] else None
        number = row["number"]
        return (
            first[key] if key else e.added_at,
            key[1] if key else "",
            number is None,
            number or 0,
            e.added_at,
        )

    return sorted(rows, key=rank)


def wish_row(
    service: VoebbService, e: WishlistEntry, item: Any, preferred: list[str]
) -> dict[str, Any]:
    """One wish for the list / cards: status stamp, where it stands (shelf mark + library,
    preferred libraries first), when it comes back, the Magazin copy to order, the cover.
    From the wish and a cached item page only - no request."""
    places: list[dict[str, str]] = []  # {mark, branch}
    back = None
    magazin = service.magazin_copy(item) if item else None
    if e.pending:
        status = "pending"
    elif e.available is None:
        status = "unchecked"
    elif e.available:
        status = "shelf"
        if item:
            here = [c for c in item.copies if c.available and c.branch in e.available_branches]
            open_ = [c for c in here if not is_magazin(c)]
            if not open_ and here:
                status = "magazin"
            order = split_available([c.branch for c in open_ or here], preferred)
            rank = {b: i for i, b in enumerate(order.mine + order.other)}
            for c in sorted(open_ or here, key=lambda c: rank.get(c.branch, 99)):
                places.append({"mark": c.shelf_mark, "branch": c.branch})
        else:
            split = split_available(e.available_branches, preferred)
            places = [{"mark": "", "branch": b} for b in split.mine + split.other]
    else:
        # on a shelf, but not at the wish's libraries / lent everywhere
        status = "nothere" if item and any(c.available for c in item.copies) else "lent"
        if item and status == "lent":
            dates = [c.due_date for c in item.copies if c.due_date]
            back = min(dates) if dates else None
    cover = e.pending_isbn or (item.isbn if item and item.isbn else "")
    title, code = split_platform(e.title or (item.title if item else ""))
    code = code or (split_platform(item.title)[1] if item else "")
    series, number, title = wish_series(e, title)
    return {
        "title": title or e.pending_isbn or e.item_id,
        "series": series,
        "number": number,
        # console games: the system badge (the record's title says "[Nintendo Switch]")
        "platform": platform_label(code) if code else "",
        "game": (title, code) if code and title else None,  # IGDB cover lookup
        "entry": e,
        "status": status,
        "places": places[:WISH_PLACES],
        "more": max(0, len(places) - WISH_PLACES),
        "back": back,
        "magazin": magazin,
        "cover": cover,
        "media": item.media_type if item else "",
        "ago": ago(e.last_checked_at) if e.last_checked_at else "",
    }


def wish_check_key(reader: str) -> str:
    return "wishlist:" + (reader or "all")


def wish_check_plan(
    service: VoebbService, entries: list[WishlistEntry]
) -> tuple[list[list[WishlistEntry]], int, str]:
    """What "Check now" asks VÖBB about: one item page per record (every wish for it shares
    it), the records checked longest ago first, at most WISH_CHECKS and what the daily
    budget has left. Returns (records to check, records wanted, why it is capped)."""
    by_item: dict[str, list[WishlistEntry]] = {}
    for e in entries:
        if not e.pending:
            by_item.setdefault(e.item_id, []).append(e)
    groups = sorted(
        by_item.values(), key=lambda g: (min(e.last_checked_at or 0 for e in g), g[0].item_id)
    )
    fit = service.throttle.stats().remaining // ITEM_COST
    n = min(len(groups), WISH_CHECKS, fit)
    limited = "budget" if n < min(len(groups), WISH_CHECKS) else ""
    return groups[:n], len(groups), limited or ("batch" if n < len(groups) else "")


async def wish_check_work(
    service: VoebbService, groups: list[list[WishlistEntry]], job: Job
) -> None:
    """Check the records one after the other (ITEM_COST requests each; the other wishes for
    the same record read the fresh cache). Stops - never retries - when the throttle says
    no; failures feed the circuit breaker, which then stops it too."""
    for group in groups:
        try:
            service.throttle.check(ITEM_COST)
        except BudgetExhausted:
            job.result["limited"] = "budget"
            return
        except TrafficLimited:
            job.result["limited"] = "paused"
            return
        newly = False
        for n, entry in enumerate(group):
            after = await service.wishlist_check(entry, refresh=n == 0)
            if after is None or after.last_error:
                job.result["errors"] += 1
                break  # the record could not be read: don't ask again for the next reader
            newly = newly or bool(after.available and not entry.available)
        job.result["new"] += newly  # per title, not per reader
        await job.step()


def volume_no(text: str) -> int | None:
    """A volume number from a form ("5"); None when empty or not a plausible number."""
    text = (text or "").strip()
    return int(text) if text.isdigit() and 0 < int(text) < 1000 else None


async def add_wishes(
    service: VoebbService, name: str, picks: list[dict[str, str]], kind: str, have: set[str]
) -> tuple[list[WishlistEntry], int, int]:
    """Add picked titles to a reader's wishlist (Search, Discover, Series "wish all unread").
    ``kind="item"``: catalogue ids, no request; ``kind="book"``: titles without an id become
    placeholders (looked up later, at most BULK_DISCOVER_MAX per call). A pick is
    ``{id, isbn, title, author, series, no}``. Returns (added, already there, left out)."""
    branches = service.reader_branches(name)
    added: list[WishlistEntry] = []
    skipped = 0
    capped = 0
    for p in picks:
        series = {"series": p["series"][:200], "series_number": volume_no(p["no"])}
        if kind == "book" and not p["id"].strip():
            key = pending_key(isbn=p["isbn"].strip(), title=p["title"], author=p["author"])
            if not (p["isbn"] or p["title"]) or key in have:
                skipped += 1
                continue
            if len(added) >= BULK_DISCOVER_MAX:
                capped += 1
                continue
            entry = await service.wishlist_add_book(
                name,
                isbn=p["isbn"].strip()[:20],
                title=p["title"][:300],
                author=p["author"][:200],
                branches=branches,
                **series,
            )
        else:  # a catalogue record (Search; Series volumes already checked): no request
            item_id = p["id"].strip()
            if not item_id or item_id in have:
                skipped += 1
                continue
            entry = await service.wishlist_add(
                item_id,
                name,
                title=p["title"][:300],
                author=p["author"][:200],
                branches=branches,
                **series,
            )
        have.add(entry.item_id)
        added.append(entry)
    return added, skipped, capped
