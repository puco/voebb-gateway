"""SPA API for the visit area (docs/SPA_API.md): what the old trip, order and games pages
show besides gateway.spa_api's Visit view model.

* ``GET /visit/sites``, ``GET /visit/more``: opening hours, service desk, address, the site
  picker, loans from other libraries, notes and recent orders (bundled data and caches,
  0 VÖBB requests).
* ``POST /visit/renew``: "Renew all" of the loans that stay home, as a ``renew`` job; the
  results go into the trip state like the old page's.
* ``GET /order`` is the dry-run preview of a Magazin order (cached data, 0 requests);
  ``POST /order`` with ``dry_run: false`` places it as an ``order`` job. Guards are the
  service's (hard rule 9): VOEBB_ALLOW_ORDER, the daily cap, the final POST sent once.
* ``GET /games/index``, ``GET /games/live``, ``POST /games/refresh`` (job ``scan_games``).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from voebb import TrafficLimited, VoebbError

from . import hours
from .directory import branch_status
from .games import group_titles, platform_label
from .i18n import gettext as _
from .i18n import ngettext, translate_generated
from .jobs import Job
from .pickup import is_preferred
from .places import is_site, needs_service, same_site, short_name, site_key, site_of
from .service import ActionNotAllowed, VoebbService
from .spa_api import (
    CSRF,
    PREFIX,
    JobOut,
    LoanOut,
    Runner,
    Service,
    User,
    _cover_keys,
    _loan_out,
    _origin,
    job_out,
)
from .viewmodels import (
    LOAN_SORTS,
    due_group,
    hours_status,
    load_people,
    loan_key,
    recent_orders,
    trip_bag,
    trip_keep,
    trip_keep_put,
    visit_sites,
    weeks,
    wishes_at,
)
from .web import _covers, _game_covers, _games, _live_games, _places, _service_text, use_language

router = APIRouter(prefix=PREFIX, tags=["spa"], dependencies=[Depends(use_language)])

# ------------------------------------------------------------------ models


class VisitLibraryOut(BaseModel):
    """A library (branch) as the visit page heads it: hours today, service desk, address."""

    branch: str
    site: str
    title: str = Field(description="What to call it: the site, else the branch's short name")
    fav: bool = Field(description="One of the reader's preferred libraries")
    address: str = ""
    lat: float | None = None
    lon: float | None = None
    open_state: str = Field("", description="'Open until 19:00' / 'Closed, opens Tue 10:00'")
    open_now: bool = False
    today: str = Field("", description="Today's opening hours ('' = closed or unknown)")
    desk: str = Field("", description="Service desk today when it differs from the hours")
    no_desk: bool = Field(False, description="Open today but without a service desk")
    service: str = Field("", description="'Service until 18:00' / 'No service now - next ...'")
    service_now: bool = False
    notice: str = Field("", description="The library's current notice (VÖBB directory)")


class SiteInfoOut(VisitLibraryOut):
    loans: int
    overdue: int
    shelf: int = Field(description="Wishes on the shelf there (cached item pages)")
    km: float | None = None


class VisitSitesOut(BaseModel):
    sites: list[SiteInfoOut]
    fee: float = Field(description="Return-transport fee per loan from another library")


class ChoiceOut(BaseModel):
    label: str
    branch: str
    fav: bool


class OrderInfoOut(BaseModel):
    """An order placed through the gateway for pickup at this site (last days)."""

    item_id: str
    title: str
    media: str = ""
    isbn: str = ""
    account: str
    display_name: str
    at: float
    verified: bool
    magazin: bool


class VisitMoreOut(BaseModel):
    """The visit page besides ``GET /visit``: the library, the site picker, every loan from
    other libraries (they can be packed here for a fee) and the notes."""

    library: VisitLibraryOut
    choices: list[ChoiceOut] = Field(description="Sites with loans, the chosen one, favourites")
    other: list[LoanOut] = Field(description="Loans from other libraries, by due date")
    needs_service: list[str] = Field(description="Keys of loans that need the service desk")
    service_loans: list[str] = Field(
        description="Titles to return here (or packed) that need the service desk"
    )
    expired_cards: list[str] = Field(description="Display names of cards that expired")
    sections: dict[str, str] = Field(description="Copy branch -> section tag (AGB / KiJuBi)")
    short_names: dict[str, str] = Field(description="Loan library -> its short name")
    orders: list[OrderInfoOut]
    renew_pending: int = Field(description="Loans staying home that are not renewed yet")
    fee: float


class RenewVisitIn(BaseModel):
    branch: str


class OrderCopyOut(BaseModel):
    branch: str
    short: str
    location: str = ""
    shelf_mark: str = ""


class OrderCardOut(BaseModel):
    name: str
    display_name: str
    allowed: bool = Field(description="VOEBB_ALLOW_ORDER for this card")


class OrderedTodayOut(BaseModel):
    account: str
    display_name: str
    at: float = Field(description="When it was ordered (epoch seconds)")
    pickup_short: str
    state: str = Field(description="ordered | order_pending | order_unknown")


class OrderPlanOut(BaseModel):
    """The dry run of a Magazin order: nothing was sent to VÖBB."""

    dry_run: bool = True
    item_id: str
    title: str
    author: str = ""
    media: str = ""
    isbn: str = ""
    wishers: list[str] = Field(description="Display names of the readers who wish it")
    copy_: OrderCopyOut = Field(alias="copy")
    pickup: str = Field(description="Where it waits (send this as ``branch`` to place it)")
    pickup_short: str
    expected_fee: float
    account: str = Field(description="The card it would be ordered on")
    allowed: bool = Field(description="Ordering is switched on for that card")
    orders_today: int
    max_orders: int
    limit_reached: bool
    cards: list[OrderCardOut]
    ordered_today: list[OrderedTodayOut] = Field(
        description="This record was already ordered today (a card orders it at most once a day)"
    )

    model_config = {"populate_by_name": True}


class OrderIn(BaseModel):
    item_id: str
    account: str
    branch: str = Field("", description="The plan's ``pickup``")
    dry_run: bool = Field(True, description="Must be false: a real order (GET /order previews)")


class GameCopyOut(BaseModel):
    branch: str
    short: str
    location: str = ""
    shelf_mark: str = ""
    available: bool | None = None
    due: date | None = None


class GamePlaceOut(BaseModel):
    branch: str
    short: str
    available: bool | None = None
    item_id: str
    copies: list[GameCopyOut] = Field(description="From cached item pages ([] = none cached)")


class GameCardOut(BaseModel):
    title: str
    platform: str
    platform_label: str
    year: str
    ean: str
    item_id: str = Field(description="The record to link / wish (one that is on a shelf)")
    item_ids: list[str]
    available_at: list[str]
    places: list[GamePlaceOut]
    cover: str | None = Field(None, description="Key for /web/cover/{key} (IGDB)")
    ean_cover: bool = Field(False, description="/web/game-cover/{ean} has an image")
    wished_by: list[str] = Field(description="Readers with one of its records on the wishlist")


class GameBranchOut(BaseModel):
    branch: str
    short: str
    scanned_at: float | None = None
    games: int = 0
    error: str | None = None


class PlatformOut(BaseModel):
    code: str
    label: str


class GamesIndexOut(BaseModel):
    """The old games page: the index filtered by platform, library, shelf and title."""

    games: list[GameCardOut]
    branches: list[GameBranchOut] = Field(description="Every indexed library (scan state)")
    platforms: list[PlatformOut] = Field(description="The configured consoles")
    platform: str
    branch: str
    n_games: int = Field(description="Games of the platform(s) in the whole index")
    n_shelf: int
    igdb_credit: bool


class LiveGameOut(BaseModel):
    item_id: str
    title: str
    platform: str = ""
    available: bool | None = None
    availability: str = ""
    copies: list[GameCopyOut] | None = Field(None, description="For the first hits only")


class LiveGamesOut(BaseModel):
    q: str
    hits: list[LiveGameOut]


class GamesRefreshIn(BaseModel):
    branch: str = Field("", description="'' = the library scanned longest ago")


# ------------------------------------------------------------------ helpers


def _reader(service: VoebbService, reader: str) -> str:
    return reader if reader in service.readers_by_id else service.resolve_reader("")


def _library(request: Request, service: VoebbService, branch: str, reader: str) -> VisitLibraryOut:
    place = _places(request).branch(branch) or {}
    now = datetime.now(hours.BERLIN)
    day = now.weekday()
    week, staffed = weeks(place, now)
    state = branch_status(place, week, now) if week else None
    desk_state = branch_status(place, staffed, now, desk=True) if staffed else None
    today = desk = ""
    no_desk = False
    if week and week.days[day]:  # like the old page: no "Today" line on a closed day
        today = hours.span_text(week.days[day])
        differs = hours.service_differs(week, staffed, day)
        if differs is not None:
            no_desk = not differs
            desk = (
                _("service {hours}", hours=hours.span_text(differs))
                if differs
                else _("no service desk")
            )
    site = site_of(branch)
    return VisitLibraryOut(
        branch=branch,
        site=site,
        title=site if site != branch else short_name(branch),
        fav=is_preferred(branch, service.reader_branches(_reader(service, reader))),
        address=place.get("address", "") or "",
        lat=place.get("lat"),
        lon=place.get("lon"),
        open_state=hours_status(state, day) if state else "",
        open_now=bool(state and state.open_now),
        today=today,
        desk=desk,
        no_desk=no_desk,
        service=_service_text(desk_state, day) if desk_state else "",
        service_now=bool(desk_state and desk_state.open_now),
        notice=place.get("notice", "") or "",
    )


# ------------------------------------------------------------------- visit


@router.get("/visit/sites", response_model=VisitSitesOut)
async def visit_sites_view(
    request: Request,
    user: User,
    service: Service,
    reader: str = "",
) -> VisitSitesOut:
    """Choose a library: sites with loans or a favourite library, nearest first, with
    today's hours and the service desk (bundled data, cached loans: 0 requests)."""
    people = await load_people(service, swr=True)
    loans = [(p, loan) for p in people for loan in p.get("loans", [])]
    places = _places(request)
    out = []
    for _site, v in visit_sites(service, loans, list(places.branches)).items():
        b = v["branch"]
        here = [loan for _p, loan in loans if same_site(loan.library, b)]
        info = _library(request, service, b, reader)
        out.append(
            SiteInfoOut(
                **info.model_dump(),
                loans=len(here),
                overdue=sum(due_group(loan) == "overdue" for loan in here),
                shelf=len((await wishes_at(service, b, reader))["shelf"]),
                km=places.km(b),
            )
        )
    out.sort(key=lambda s: (s.km is None, s.km or 0))
    return VisitSitesOut(sites=out, fee=service.settings.fee_return_transport)


@router.get("/visit/more", response_model=VisitMoreOut)
async def visit_more(
    request: Request,
    user: User,
    service: Service,
    branch: str = Query(description="A branch of the site"),
    reader: str = "",
) -> VisitMoreOut:
    """The rest of the visit page for ``branch`` (cached data, 0 requests)."""
    people = await load_people(service, swr=True)
    loans = [(p, loan) for p in people for loan in p.get("loans", [])]
    loans.sort(key=LOAN_SORTS["due"])
    bag = await trip_bag(service, branch)
    keep_state = await trip_keep(service, branch)
    keep = set(keep_state["keep"])
    here = [(p, loan) for p, loan in loans if same_site(loan.library, branch)]
    other = [(p, loan) for p, loan in loans if not same_site(loan.library, branch)]
    covers = await _cover_keys(request, [loan for _p, loan in other])
    in_bag = dict.fromkeys(bag, branch)
    library = _library(request, service, branch, reader)
    returns = [loan for _p, loan in here if loan_key(loan) not in keep]
    packed_other = [loan for _p, loan in other if loan_key(loan) in in_bag]
    choices: dict[str, str] = {}
    for _p, loan in loans:
        if loan.library:
            choices.setdefault(site_of(loan.library), loan.library)
    choices.setdefault(site_of(branch), branch)
    preferred = service.reader_branches(_reader(service, reader))
    wishes = await wishes_at(service, branch, reader)
    copy_branches = {
        c.branch
        for group in ("shelf", "magazin", "lent", "unknown")
        for w in wishes[group]
        for c in w.get("copies", [])
    }
    return VisitMoreOut(
        library=library,
        choices=[
            ChoiceOut(
                label=label if label != b else short_name(b),
                branch=b,
                fav=is_preferred(b, preferred),
            )
            for label, b in sorted(choices.items())
        ],
        other=[_loan_out(service, p["name"], loan, covers, in_bag, keep) for p, loan in other],
        needs_service=[loan_key(loan) for _p, loan in loans if needs_service(loan.media_type)],
        service_loans=[
            loan.title for loan in returns + packed_other if needs_service(loan.media_type)
        ],
        expired_cards=[p["display_name"] for p in people if p.get("card_expired")],
        sections={b: short_name(b) for b in sorted(copy_branches) if is_site(b)},
        short_names={loan.library: short_name(loan.library) for _p, loan in loans if loan.library},
        orders=[
            OrderInfoOut(
                item_id=o.get("item_id", ""),
                title=o.get("title", ""),
                media=o.get("media", ""),
                isbn=o.get("isbn", ""),
                account=o.get("account", ""),
                display_name=service.display_name(o.get("account", "")) if o.get("account") else "",
                at=o["ts"],
                verified=bool(o.get("verified")),
                magazin=o.get("order") == "magazin",
            )
            for o in await recent_orders(service, branch)
        ],
        renew_pending=sum(
            1
            for _p, loan in here
            if loan_key(loan) in keep
            and not keep_state["results"].get(loan_key(loan), {}).get("ok")
        ),
        fee=service.settings.fee_return_transport,
    )


async def _renew_todo(
    service: VoebbService, branch: str, state: dict[str, Any]
) -> dict[str, list[Any]]:
    """Loans that stay home and are not renewed yet, per card."""
    keep = set(state["keep"])
    todo: dict[str, list[Any]] = {}
    for p in await load_people(service):
        for loan in p.get("loans", []):
            k = loan_key(loan)
            if k in keep and loan.barcode and not state["results"].get(k, {}).get("ok"):
                todo.setdefault(p["name"], []).append(loan)
    return todo


@router.post("/visit/renew", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def visit_renew(
    request: Request, user: User, service: Service, runner: Runner, body: RenewVisitIn
) -> JobOut:
    """ "Renew all" of the loans that stay home on this trip, as a ``renew`` job: one VÖBB
    renewal per card (only cards with VOEBB_ALLOW_RENEW), sent once. Renewed loans stay
    home; the others go back to the ones to return, with VÖBB's reason. Same trip state
    and locks as the old visit page."""
    branch = body.branch
    site = site_key(branch)
    todo = await _renew_todo(service, branch, await trip_keep(service, branch))
    if not todo:
        raise HTTPException(409, _("Nothing to renew."))

    async def work(job: Job) -> None:
        outcome: dict[str, dict[str, Any]] = {}
        rows: list[dict[str, Any]] = []
        async with service.trip_lock(f"renew:{site}"):
            async with service.trip_lock(site):
                state = await trip_keep(service, branch)
            for name, loans in (await _renew_todo(service, branch, state)).items():
                if not service.settings.allow_renew_for(name):
                    for loan in loans:
                        outcome[loan_key(loan)] = {
                            "ok": False,
                            "message": _("Renewing is switched off for this card."),
                        }
                else:
                    try:
                        results = await service.renew(
                            [loan.barcode for loan in loans], name, dry_run=False
                        )
                    except VoebbError as err:
                        results = []
                        for loan in loans:
                            outcome[loan_key(loan)] = {"ok": False, "message": str(err)[:200]}
                    by_barcode = {r.barcode: r for r in results}
                    for loan in loans:
                        if loan_key(loan) in outcome:
                            continue
                        r = by_barcode.get(loan.barcode)
                        outcome[loan_key(loan)] = {
                            "ok": bool(r and r.success),
                            "message": (
                                r.message if r else _("VÖBB did not answer for this item.")
                            )[:200],
                        }
                for loan in loans:
                    res = outcome[loan_key(loan)]
                    rows.append(
                        {
                            "barcode": loan.barcode,
                            "title": loan.title,
                            "success": res["ok"],
                            "message": res["message"],
                        }
                    )
                await job.step()
            failed = {k for k, r in outcome.items() if not r["ok"]}
            async with service.trip_lock(site):  # as it is now: ticks may have come in
                state = await trip_keep(service, branch)
                state["results"].update(outcome)
                state["keep"] = [k for k in state["keep"] if k not in failed]  # back to pack
                await trip_keep_put(service, branch, state)
        ok = len(outcome) - len(failed)
        job.result = {
            "dry_run": False,
            "renewed": ok,
            "results": rows,
            "text": _(
                "{ok} renewed and can stay home; {bad} could not be renewed - pack them.",
                ok=ok,
                bad=len(failed),
            )
            if failed
            else ngettext(
                "{n} renewed - it can stay home.", "{n} renewed - they can stay home.", ok
            ),
        }

    count = sum(len(v) for v in todo.values())
    job = await runner.submit(
        "renew",
        work,
        key=f"visit-renew:{site}",
        total=len(todo),
        args={"count": count, "display_name": site_of(branch), "branch": branch, "visit": True},
        origin=_origin(request),
    )
    return job_out(job)


# ------------------------------------------------------------------- order


async def _plan(service: VoebbService, item_id: str, account: str, branch: str) -> OrderPlanOut:
    card = service.reader_card(account) if account in service.readers_by_id else account
    try:
        plan = await service.order_magazin(item_id, card, branch, dry_run=True)
    except ActionNotAllowed as err:
        raise HTTPException(409, translate_generated(str(err))) from err
    detail = await service.peek_item(item_id)
    wishers = [e.account for e in await service.wishlist("all") if e.item_id == item_id]
    copy = plan["item_copy"]
    limit = plan["orders_today"] >= service.settings.max_orders_per_day
    return OrderPlanOut(
        item_id=plan["item_id"],
        title=plan["title"],
        author=detail.author if detail else "",
        media=detail.media_type if detail else "",
        isbn=detail.isbn if detail else "",
        wishers=[service.display_name(w) for w in dict.fromkeys(wishers)],
        copy=OrderCopyOut(
            branch=copy.branch,
            short=short_name(copy.branch),
            location=copy.location,
            shelf_mark=copy.shelf_mark,
        ),
        pickup=plan["pickup"],
        pickup_short=short_name(plan["pickup"]),
        expected_fee=plan["expected_fee"],
        account=plan["account"],
        allowed=plan["allowed"],
        orders_today=plan["orders_today"],
        max_orders=service.settings.max_orders_per_day,
        limit_reached=limit,
        cards=[
            OrderCardOut(
                name=n,
                display_name=service.display_name(n),
                allowed=service.settings.allow_order_for(n),
            )
            for n in service.account_names
        ],
        ordered_today=[
            OrderedTodayOut(
                account=o.get("account", ""),
                display_name=service.display_name(o.get("account", "")),
                at=o["ts"],
                pickup_short=short_name(o.get("pickup", "")),
                state=o["kind"],
            )
            for o in await service.item_orders_today(plan["item_id"])
        ],
    )


@router.get("/order", response_model=OrderPlanOut, response_model_by_alias=True)
async def order_preview(
    user: User,
    service: Service,
    item_id: str,
    account: str = Query("", description="A card or a reader ('' = default card)"),
    branch: str = Query("", description="The visit's branch: the copy nearest to it"),
) -> OrderPlanOut:
    """The dry run of a free Magazin order (to the pickup shelf of the copy's own library):
    the copy, where it waits, the expected fee, the cards and the guards. Cached data
    only - no VÖBB request. 409 with the reason when it cannot be ordered."""
    return await _plan(service, item_id, account, branch)


@router.post("/order", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def order_place(
    request: Request, user: User, service: Service, runner: Runner, body: OrderIn
) -> JobOut:
    """Place the order as job ``order``: one VÖBB order flow (about 12 requests), the final
    step sent once and never retried. Needs ``dry_run: false`` (422 otherwise),
    VOEBB_ALLOW_ORDER for the card and the daily cap (403 otherwise); the service checks
    the guards again before anything reaches VÖBB."""
    if body.dry_run:
        raise HTTPException(422, "dry_run must be false to place an order (GET /order previews)")
    card = service.resolve(body.account)
    if not service.settings.allow_order_for(card):
        refused = f"ordering is disabled for {card!r} (VOEBB_ALLOW_ORDER=false)"
        raise HTTPException(403, translate_generated(refused))
    if await service.orders_today() >= service.settings.max_orders_per_day:
        refused = f"daily order limit of {service.settings.max_orders_per_day} reached"
        raise HTTPException(403, translate_generated(refused))
    detail = await service.peek_item(body.item_id)
    title = detail.title if detail else body.item_id

    async def work(job: Job) -> None:
        try:
            done = await service.order_magazin(body.item_id, card, body.branch, dry_run=False)
        except ActionNotAllowed as err:
            job.error = translate_generated(str(err))[:200]
            return
        who = service.display_name(done["account"])
        job.result = {
            "verified": bool(done["verified"]),
            "title": done["title"],
            "pickup": done["pickup"],
            "account": done["account"],
            "text": _(
                "Ordered: {title} - it will wait on the pickup shelf at {place} ({who}).",
                title=done["title"],
                place=short_name(done["pickup"]),
                who=who,
            )
            if done["verified"]
            else _(
                "The order for {title} was sent, but VÖBB's answer was unclear - please check the account on voebb.de before ordering again.",
                title=done["title"],
            ),
        }
        job.done = 1

    job = await runner.submit(
        "order",
        work,
        key=f"order:{card}:{body.item_id}",
        total=1,
        args={"item_id": body.item_id, "title": title, "display_name": service.display_name(card)},
        account=card,
        origin=_origin(request),
    )
    return job_out(job)


# ------------------------------------------------------------------- games


@router.get("/games/index", response_model=GamesIndexOut)
async def games_index(
    request: Request,
    user: User,
    service: Service,
    platform: str = "",
    q: str = "",
    branch: str = "",
    all: bool = False,
) -> GamesIndexOut:
    """The games index like the old page (0 requests): one card per title and console with
    every place, the shelf marks and due dates from cached item pages, covers, who wishes
    it; the indexed libraries with their last scan."""
    games = _games(request)
    q = " ".join(q.split())[:80]
    index = await games.list_games(platform, available_only=not all, branch=branch, query=q)
    titles = group_titles(index["games"])
    await games.add_copies(titles)
    for g in titles:
        g["game"], g["cover"] = (g["title"], g["platform"]), ""
    await _game_covers(request, titles)
    everything = await games.list_games(platform)
    wished: dict[str, list[str]] = {}
    for e in await service.wishlist("all"):
        wished.setdefault(e.item_id, []).append(e.account)
    configured = list(service.settings.game_platforms)
    cover_service = _covers(request)
    return GamesIndexOut(
        games=[
            GameCardOut(
                **{k: g[k] for k in ("title", "platform", "platform_label", "year", "ean")},
                item_id=g["item_id"],
                item_ids=g["item_ids"],
                available_at=g["available_at"],
                places=[
                    GamePlaceOut(
                        branch=p["branch"],
                        short=p["short"],
                        available=p["available"],
                        item_id=p["item_id"],
                        copies=[GameCopyOut(**c) for c in p["copies"]],
                    )
                    for p in g["places"]
                ],
                cover=g["cover"] or None,
                ean_cover=bool(g["ean"] and games.has_cover(g["ean"])),
                wished_by=sorted({r for i in g["item_ids"] for r in wished.get(i, [])}),
            )
            for g in titles
        ],
        branches=[
            GameBranchOut(
                branch=b["branch"],
                short=b["short"],
                scanned_at=b.get("scanned_ts"),
                games=b.get("games") or 0,
                error=b.get("error"),
            )
            for b in everything["branches"]
        ],
        platforms=[PlatformOut(code=c, label=platform_label(c)) for c in configured],
        platform=platform,
        branch=branch,
        n_games=len(everything["games"]),
        n_shelf=sum(bool(g["available_at"]) for g in everything["games"]),
        igdb_credit=bool(cover_service and cover_service.games_enabled),
    )


@router.get("/games/live", response_model=LiveGamesOut)
async def games_live(
    user: User, service: Service, q: str = Query(min_length=2, max_length=80)
) -> LiveGamesOut:
    """ "Search VÖBB": one catalogue search for console games (cached, about 3-9 requests)
    plus the item pages of the first 3 hits (2 requests each, cached)."""
    q = " ".join(q.split())
    hits = await _live_games(service, q)
    return LiveGamesOut(
        q=q,
        hits=[
            LiveGameOut(
                item_id=h["item_id"],
                title=h["title"],
                platform=h["platform"],
                available=h["available"],
                availability=h["availability"] or "",
                copies=[GameCopyOut(**c) for c in h["copies"]] if h["copies"] is not None else None,
            )
            for h in hits
        ],
    )


@router.post("/games/refresh", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def games_refresh(
    request: Request, user: User, runner: Runner, body: GamesRefreshIn | None = None
) -> JobOut:
    """Rescan one library's games (the one scanned longest ago without ``branch``) as job
    ``scan_games``: at most once a day per library; the budget is checked first."""
    branch = body.branch if body else ""
    games = _games(request)

    async def work(job: Job) -> None:
        try:
            result = await games.refresh(branch)
        except (ActionNotAllowed, TrafficLimited, ValueError) as err:
            job.error = _("Not rescanned: {reason}", reason=translate_generated(str(err)))[:200]
            return
        job.result = {
            **result,
            "text": ngettext(
                "{branch}: {n} game found.",
                "{branch}: {n} games found.",
                result["games"],
                branch=short_name(result["branch"]),
            ),
        }
        job.done = 1

    job = await runner.submit(
        "scan_games",
        work,
        key=f"games:{branch}",
        total=1,
        args={"branch": branch, "short": short_name(branch) if branch else ""},
        origin=_origin(request),
    )
    return job_out(job)
