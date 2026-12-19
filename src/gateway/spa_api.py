"""JSON API for the React SPA at /web/api (docs/SPA_API.md).

Not /api/v1 (that is Home Assistant's, bearer token): this API uses the web app's login -
the session cookie of gateway.web (``current_user``) - and wants the session's CSRF token
in an ``X-CSRF-Token`` header on every POST/PUT/DELETE.

* Reads come from the cache through the stale-while-revalidate path (``swr=True``): an
  expired card answers at once with ``source="stale"``, ``refreshing=true`` and is read
  again in the background; the event stream's ``invalidate`` event says when to refetch.
* Everything that talks to VÖBB on a click is a job (gateway.jobs): the POST answers
  202 with the job, the event stream carries its progress (``job`` events).
* Response models are Pydantic, so ``/web/api/openapi.json`` documents them for the
  SPA's generated TypeScript types.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from voebb import Format
from voebb.client import PAGE_SIZE

from .events import EventBus, parse_last_event_id
from .games import group_titles
from .i18n import LANGUAGES
from .jobs import Job, JobNotCancellable, JobNotFound, JobRunner, kind_icon
from .places import same_site, site_key, site_of
from .series import parse_series_title
from .service import ActionNotAllowed, VoebbService
from .version import build_info
from .viewmodels import (
    LOAN_SORTS,
    bag_state,
    copy_rows,
    due_group,
    load_people,
    loan_key,
    packing,
    readlog,
    refresh_loans,
    set_bag,
    set_keep,
    trip_bag,
    visit,
    visit_check_work,
    visit_sites,
    wishes_at,
)
from .web import (
    LoginRequired,
    _covers,
    _csrf_token,
    _games,
    _places,
    current_user,
    request_language,
    use_language,
)

PREFIX = "/web/api"
JobKind = str  # refresh_loans | check_wishes | renew | order | scan_games (docs/SPA_API.md)

# ------------------------------------------------------------------ models


class JobOut(BaseModel):
    """A tracked job (docs/SPA_API.md "Jobs")."""

    id: str = Field(description="Time-sortable id")
    kind: JobKind
    icon: str = Field(description="Suggested icon for the job button (lucide name)")
    key: str = Field(description="Jobs with the same key are joined, not started twice")
    args: dict[str, Any] = Field(description="For the label: branch, reader, card, count ...")
    account: str = Field(description="Card or reader it is for ('' = several)")
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    background: bool
    done: int
    total: int
    result: dict[str, Any]
    error: str
    origin: str = Field(description="The SPA route that started it")
    created_at: float
    started_at: float | None
    finished_at: float | None


class JobsOut(BaseModel):
    jobs: list[JobOut]


class UserOut(BaseModel):
    name: str
    email: str = ""
    anonymous: bool = False
    reader: str = Field("", description="The reader linked to this login ('' = none)")


class ReaderOut(BaseModel):
    id: str
    name: str
    cards: list[str]
    linked: bool = Field(description="A login is linked to this reader")


class CardOut(BaseModel):
    name: str
    display_name: str
    default: bool
    allow_renew: bool
    allow_order: bool
    preferred_branches: list[str]


class FeaturesOut(BaseModel):
    allow_renew: bool = Field(description="Renewing is on for at least one card")
    allow_order: bool = Field(description="Ordering is on for at least one card")
    covers: bool
    games: bool
    max_orders_per_day: int
    max_order_fee: float


class SessionOut(BaseModel):
    user: UserOut
    readers: list[ReaderOut]
    cards: list[CardOut]
    language: str
    languages: dict[str, str]
    csrf_token: str = Field(description="Send as X-CSRF-Token on POST/PUT/DELETE")
    features: FeaturesOut
    version: str
    event_id: int = Field(description="The event stream's current id")


class SummaryOut(BaseModel):
    loans: int | None = None
    reservations: int | None = None
    ready_for_pickup: int | None = None
    orders: int | None = None
    pickup_code: str | None = None
    card_valid_until: date | None = None


class CardLoansOut(BaseModel):
    """One card's account read: when, from where, or why not."""

    name: str
    display_name: str
    as_of: datetime | None = None
    source: Literal["live", "cache", "stale"] | None = None
    refreshing: bool = Field(False, description="A background read of this card is running")
    warning: str | None = None
    error: str | None = Field(None, description="The card could not be read at all")
    summary: SummaryOut | None = None
    card_expired: bool = False
    card_expires_soon: bool = False
    allow_renew: bool = False


class LoanOut(BaseModel):
    key: str = Field(description="Identifies the loan in bag/keep lists (barcode, else title|due)")
    card: str
    title: str
    author: str
    media_type: str
    library: str
    shelf_mark: str
    barcode: str
    due_date: date | None
    days_left: int | None
    due_group: Literal["overdue", "week", "later"]
    renewals: int
    renewal_blocked: bool = Field(description="VÖBB says it cannot be renewed (yet)")
    renewable: bool = Field(description="Renewing may work: not blocked and allowed for the card")
    note: str
    cover: str | None = Field(None, description="Cover key: GET /web/cover/{cover}")
    in_bag: str | None = Field(None, description="Packed into the bag for this branch's visit")
    stays_home: bool = False


class LoanCountsOut(BaseModel):
    overdue: int
    week: int
    bag: int


class LoansOut(BaseModel):
    cards: list[CardLoansOut]
    loans: list[LoanOut] = Field(description="Every card's loans, by due date")
    counts: LoanCountsOut
    next_due: date | None


class CopyOut(BaseModel):
    branch: str
    shelf_mark: str = ""
    location: str = ""
    available: bool | None = None
    due_date: date | None = None
    returned_recently: bool = Field(
        False, description="Booked back here recently: likely on the returns trolley"
    )
    not_on_shelf: bool = Field(
        False, description="The reader marked it missing from the shelf recently"
    )


class WishAtOut(BaseModel):
    item_id: str
    title: str
    author: str
    who: list[str] = Field(description="Readers who wish for it")
    isbn: str = ""
    series: str = ""
    number: int | None = None
    media: str = ""
    url: str = ""
    checked_at: float | None = None
    copies: list[CopyOut] = []
    due: date | None = None
    returned_recently: bool = False
    not_on_shelf: bool = Field(False, description="The reader marked it missing here recently")


class FindOut(BaseModel):
    shelf: list[WishAtOut] = Field(description="On the open shelf here, by shelf mark")
    magazin: list[WishAtOut] = Field(description="In the Magazin: order to the pickup shelf")
    lent: list[WishAtOut]
    unknown: list[WishAtOut] = Field(description="Never checked")
    elsewhere: int = Field(description="Checked, but no copy at this site")
    oldest: float | None = Field(description="Oldest check of the listed titles")
    job: JobOut | None = Field(None, description="The running/last 'Check now' of this site")


class RenewResultOut(BaseModel):
    ok: bool
    message: str


class ReturnOut(BaseModel):
    loans: list[LoanOut] = Field(description="To bring back here")
    kept: list[LoanOut] = Field(description="Stay home on this trip (to renew)")
    extra: list[LoanOut] = Field(description="From other libraries, packed anyway (fee)")
    bag: list[str] = Field(description="Loan keys in the bag, in packing order")
    renew_results: dict[str, RenewResultOut]
    packed: int
    total: int
    percent: int
    fee: float
    extra_fees: float


class ReadyOut(BaseModel):
    card: str
    display_name: str
    pickup_code: str | None
    ready_for_pickup: int


class OrderedOut(BaseModel):
    item_id: str
    title: str
    media: str = ""
    isbn: str = ""
    pickup: str = ""
    verified: bool
    at: float


class PickupOut(BaseModel):
    ready: list[ReadyOut]
    ordered: list[OrderedOut] = Field(description="Orders placed here through the gateway")
    waiting_reservations: int


class SiteOut(BaseModel):
    site: str
    branch: str
    loans: int
    overdue: int
    shelf: int = Field(description="Wishes on the shelf there (cached item pages)")
    km: float | None = None


class VisitOut(BaseModel):
    """The Visit page; without a branch only ``sites`` (choose a library)."""

    branch: str
    site: str = ""
    cards: list[CardLoansOut]
    sites: list[SiteOut] = []
    return_: ReturnOut | None = Field(None, alias="return")
    find: FindOut | None = None
    pickup: PickupOut | None = None

    model_config = {"populate_by_name": True}


class RenewIn(BaseModel):
    card: str = Field(description="The card (account name)")
    barcodes: list[str] | None = Field(None, description="None = every loan of the card")
    dry_run: bool = Field(True, description="Only ask VÖBB whether renewal is possible")


class RefreshIn(BaseModel):
    origin: str = ""


class BagIn(BaseModel):
    branch: str
    key: str = Field("", description="Loan key (LoanOut.key); '' with clear=true empties the bag")
    put: Literal["in", "out", ""] = Field("", description="'' toggles")
    clear: bool = False


class BagOut(BaseModel):
    bag: list[str] = Field(description="Loan keys in the bag, in packing order")
    packed: int
    total: int
    percent: int


class KeepIn(BaseModel):
    branch: str
    key: str
    put: Literal["in", "out"] = "in"


class KeepOut(BaseModel):
    keep: list[str] = Field(description="Loan keys that stay home on this trip")
    bag: list[str]


class BranchIn(BaseModel):
    branch: str
    reader: str = Field("", description="Whose shelf misses count ('' = default reader)")


# ------------------------------------------------- wishlist, search, item, series, games


class WishKeyIn(BaseModel):
    item_id: str
    reader: str = ""


class WishAddedOut(BaseModel):
    added: int
    skipped: int = Field(description="Already on the wishlist")
    capped: int = Field(description="Left out: at most this many lookups at once")


class HitOut(BaseModel):
    item_id: str
    title: str
    author: str
    year: str
    media_type: str
    available: bool | None
    availability: str
    isbn: str
    ean: str
    wished_by: list[str] = Field(description="Reader ids with this record on their wishlist")
    read_by: list[str] = Field(description="Reader ids who had it before (loan or mark)")


class SearchOut(BaseModel):
    q: str
    results: list[HitOut]
    more: bool = Field(description="Another page of 22 may follow (pages + 1)")
    as_of: datetime | None


class ItemCopyOut(BaseModel):
    branch: str
    shelf_mark: str
    location: str
    kind: Literal["ok", "magazin", "lent", "off"]
    text: str = Field(description="'available', 'lent until 12.01.' ... (translated)")
    mine: bool = Field(description="One of the reader's libraries")
    km: float | None
    hours: str = Field(description="'Open until 19:00' ('' = unknown)")


class ReadOut(BaseModel):
    reader: str
    kind: str = Field(description="now | borrowed | marked")
    when: float | None
    exact: bool


class ItemOut(BaseModel):
    item_id: str
    title: str
    author: str
    year: str
    media_type: str
    isbn: str
    url: str
    series: str = Field(description="Series from the record's title ('' = none)")
    number: int | None
    copies: list[ItemCopyOut] = Field(description="Every copy; the reader's libraries first")
    wished_by: list[str]
    read: list[ReadOut]
    as_of: datetime | None


class GameOut(BaseModel):
    title: str
    platform: str
    platform_label: str
    year: str
    ean: str
    item_id: str
    available_at: list[str]
    places: list[dict[str, Any]] = Field(description="Per library: short, available, ...")


class GamesOut(BaseModel):
    games: list[GameOut]
    platform: str


class WatchedGameOut(BaseModel):
    item_id: str
    title: str
    notify: bool
    url: str
    on_shelf: list[CopyOut] = Field(description="Copies on the shelf at the reader's libraries")
    earliest_due_date: date | None
    outside_copies: int | None
    checked_at: datetime | None
    stale: bool


class WatchedGamesOut(BaseModel):
    reader: str
    games: list[WatchedGameOut]


class WatchIn(BaseModel):
    item_id: str
    reader: str = ""
    notify: bool = True


class ShelfMissIn(BaseModel):
    item_id: str
    branch: str
    reader: str = ""


class ShelfMissOut(BaseModel):
    item_id: str
    branch: str
    url: str
    checked_at: float
    source: str
    warning: str = ""
    copies: list[CopyOut] = Field(description="Fresh copies, read again after the miss")
    next_branch: str | None = Field(description="The nearest other library with it on the shelf")


class ReturnCheckOut(BaseModel):
    job: JobOut | None
    result: dict[str, Any] | None = Field(
        description="booked / still_on_loan / unverified rows, recheck_at (gateway.return_check)"
    )


# ------------------------------------------------------------ dependencies


def api_user(request: Request) -> dict[str, Any]:
    """The web login; 401 instead of the pages' redirect to /web/login."""
    try:
        return current_user(request)
    except LoginRequired as err:
        raise HTTPException(
            401, "login required", headers={"X-Login-Url": "/web/login?next=/app/"}
        ) from err


def check_csrf_header(request: Request, x_csrf_token: Annotated[str, Header()] = "") -> None:
    expected = request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(x_csrf_token, expected):
        raise HTTPException(403, "missing or invalid X-CSRF-Token")


def _service(request: Request) -> VoebbService:
    return request.app.state.service


def _runner(request: Request) -> JobRunner:
    return request.app.state.jobs


def _bus(request: Request) -> EventBus:
    return request.app.state.events


User = Annotated[dict[str, Any], Depends(api_user)]
Service = Annotated[VoebbService, Depends(_service)]
Runner = Annotated[JobRunner, Depends(_runner)]
CSRF = Depends(check_csrf_header)


def job_out(job: Job) -> JobOut:
    return JobOut(**job.row(), icon=kind_icon(job.kind))


def _origin(request: Request, given: str = "") -> str:
    return given or request.headers.get("x-origin", "")


# ------------------------------------------------------------------ helpers


def _card_out(service: VoebbService, p: dict[str, Any]) -> CardLoansOut:
    summary = p.get("summary")
    return CardLoansOut(
        name=p["name"],
        display_name=p["display_name"],
        as_of=datetime.fromtimestamp(p["fetched_ts"], UTC) if p.get("fetched_ts") else None,
        source=p.get("source"),
        refreshing=bool(p.get("refreshing")),
        warning=p.get("warning"),
        error=p.get("error"),
        summary=SummaryOut(**{k: getattr(summary, k) for k in SummaryOut.model_fields})
        if summary
        else None,
        card_expired=bool(p.get("card_expired")),
        card_expires_soon=bool(p.get("card_expires_soon")),
        allow_renew=service.settings.allow_renew_for(p["name"]),
    )


def _loan_out(
    service: VoebbService,
    card: str,
    loan: Any,
    covers: dict[str, str],
    in_bag: dict[str, str] | None = None,
    staying: set[str] | None = None,
) -> LoanOut:
    key = loan_key(loan)
    return LoanOut(
        key=key,
        card=card,
        title=loan.title,
        author=loan.author,
        media_type=loan.media_type,
        library=loan.library,
        shelf_mark=loan.shelf_mark,
        barcode=loan.barcode,
        due_date=loan.due_date,
        days_left=loan.days_left,
        due_group=due_group(loan),  # type: ignore[arg-type]
        renewals=loan.renewals,
        renewal_blocked=loan.renewal_blocked,
        renewable=not loan.renewal_blocked and service.settings.allow_renew_for(card),
        note=loan.note,
        cover=covers.get(loan.barcode) if loan.barcode else None,
        in_bag=(in_bag or {}).get(key),
        stays_home=key in (staying or set()),
    )


async def _cover_keys(request: Request, loans: list[Any]) -> dict[str, str]:
    service = _service(request)
    cover_service = _covers(request)
    if not (service.settings.covers_enabled and cover_service):
        return {}
    covers = await cover_service.cover_keys(loans)
    if len(covers) < len([loan for loan in loans if loan.barcode]):
        cover_service.kick(loans)  # metadata only, never VÖBB; an invalidate follows later
    return covers


def _wish_out(w: dict[str, Any]) -> WishAtOut:
    return WishAtOut(
        item_id=w["item_id"],
        title=w.get("title", ""),
        author=w.get("author", ""),
        who=list(w.get("who", [])),
        isbn=w.get("isbn", ""),
        series=w.get("series", ""),
        number=w.get("number"),
        media=w.get("media", ""),
        url=w.get("url", ""),
        checked_at=w.get("checked_at"),
        copies=[
            CopyOut(
                branch=c.branch,
                shelf_mark=c.shelf_mark,
                location=c.location,
                available=c.available,
                due_date=c.due_date,
                returned_recently=getattr(c, "returned_recently", False),
                not_on_shelf=getattr(c, "not_on_shelf", False),
            )
            for c in w.get("copies", [])
        ],
        due=w.get("due"),
        returned_recently=bool(w.get("returned_recently")),
        not_on_shelf=bool(w.get("not_on_shelf")),
    )


# ------------------------------------------------------------------- routes

router = APIRouter(prefix=PREFIX, tags=["spa"], dependencies=[Depends(use_language)])


@router.get("/session", response_model=SessionOut)
async def session(request: Request, user: User, service: Service) -> SessionOut:
    """Who is logged in, the household (readers, cards), language, the CSRF token for
    writes and the feature switches. Start of every SPA load."""
    s = service.settings
    names = service.account_names
    return SessionOut(
        user=UserOut(
            name=user.get("name", ""),
            email=user.get("email", ""),
            anonymous=bool(user.get("anonymous")),
            reader=service.reader_for_sub(user.get("sub")),
        ),
        readers=[
            ReaderOut(id=r.id, name=r.name, cards=list(r.cards), linked=bool(r.sub))
            for r in service.readers
        ],
        cards=[
            CardOut(
                name=n,
                display_name=service.display_name(n),
                default=n == s.default_account,
                allow_renew=s.allow_renew_for(n),
                allow_order=s.allow_order_for(n),
                preferred_branches=s.branches_for(n),
            )
            for n in names
        ],
        language=request_language(request),
        languages=dict(LANGUAGES),
        csrf_token=_csrf_token(request),
        features=FeaturesOut(
            allow_renew=any(s.allow_renew_for(n) for n in names),
            allow_order=any(s.allow_order_for(n) for n in names),
            covers=s.covers_enabled,
            games=s.games_enabled,
            max_orders_per_day=s.max_orders_per_day,
            max_order_fee=s.max_order_fee,
        ),
        version=build_info()["version"],
        event_id=_bus(request).last_id,
    )


@router.get(
    "/events",
    response_class=EventSourceResponse,
    responses={200: {"description": "Server-Sent Events: hello, job, invalidate, reset"}},
)
async def events(
    request: Request,
    user: User,
    last_event_id: Annotated[str | None, Header()] = None,
    last: Annotated[str | None, Query(description="Last-Event-ID for clients without it")] = None,
):
    """The event stream (docs/SPA_API.md "Event stream"): ``job`` (a job row), ``invalidate``
    (``{"keys": [...]}``) and ``reset`` (refetch everything). Resumes after
    ``Last-Event-ID``. A ``: ping`` comment keeps idle connections open."""
    bus = _bus(request)
    start = parse_last_event_id(last_event_id or last)
    hello = {"last_id": bus.last_id, "boot_id": bus.boot_id}
    yield ServerSentEvent(
        event="hello",
        data=hello,
        id=str(bus.last_id) if start is None else None,
        retry=3000,
    )
    async for event in bus.stream(start):
        yield ServerSentEvent(id=str(event.id), event=event.type, data=event.data)


@router.get("/jobs", response_model=JobsOut)
async def jobs(
    user: User,
    runner: Runner,
    active: Annotated[bool, Query(description="Only queued and running ones")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> JobsOut:
    """Jobs, newest first; ``active=1``: queued and running ones in run order."""
    return JobsOut(jobs=[job_out(j) for j in await runner.list(active=active, limit=limit)])


@router.get("/jobs/{job_id}", response_model=JobOut)
async def job(job_id: str, user: User, runner: Runner) -> JobOut:
    found = await runner.find(job_id)
    if found is None:
        raise HTTPException(404, "no such job")
    return job_out(found)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut, dependencies=[CSRF])
async def cancel_job(job_id: str, user: User, runner: Runner) -> JobOut:
    """Cancel a queued job (409 once it runs: VÖBB flows are not stopped halfway)."""
    try:
        return job_out(await runner.cancel(job_id))
    except JobNotFound as err:
        raise HTTPException(404, "no such job") from err
    except JobNotCancellable as err:
        raise HTTPException(409, str(err)) from err


@router.get("/loans", response_model=LoansOut)
async def loans(request: Request, user: User, service: Service) -> LoansOut:
    """Every card's loans (cache; an expired card is refreshed in the background)."""
    people = await load_people(service, swr=True)
    everything = [(p["name"], loan) for p in people for loan in p.get("loans", [])]
    covers = await _cover_keys(request, [loan for _c, loan in everything])
    in_bag, staying = await packing(service, [loan for _c, loan in everything])
    everything.sort(key=LOAN_SORTS["due"])
    out = [_loan_out(service, card, loan, covers, in_bag, staying) for card, loan in everything]
    dues = [loan.due_date for _c, loan in everything if loan.due_date]
    return LoansOut(
        cards=[_card_out(service, p) for p in people],
        loans=out,
        counts=LoanCountsOut(
            overdue=sum(x.due_group == "overdue" for x in out),
            week=sum(x.due_group == "week" for x in out),
            bag=sum(x.in_bag is not None for x in out),
        ),
        next_due=min(dues) if dues else None,
    )


@router.post("/loans/refresh", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def loans_refresh(
    request: Request, user: User, service: Service, runner: Runner, body: RefreshIn | None = None
) -> JobOut:
    """Read every card from VÖBB again (~9 requests each) as a job; joins a running one
    (also the web page's "Refresh")."""
    job = await runner.submit(
        "refresh_loans",
        lambda job: refresh_loans(service, job),
        key="loans",
        total=len(service.account_names),
        args={"cards": len(service.account_names)},
        origin=_origin(request, body.origin if body else ""),
    )
    return job_out(job)


@router.get("/visit", response_model=VisitOut, response_model_by_alias=True)
async def visit_view(
    request: Request,
    user: User,
    service: Service,
    runner: Runner,
    branch: Annotated[str, Query(description="A branch of the site; '' = choose a library")] = "",
    reader: Annotated[str, Query(description="Whose shelf misses Find shows ('' = default)")] = "",
) -> VisitOut:
    """The Visit page's view model: Return (bag, stays home), Find (everyone's wishes on
    the shelf there) and Pick up. No VÖBB request besides expired cards (background)."""
    people = await load_people(service, swr=True)
    cards = [_card_out(service, p) for p in people]
    if not branch:
        loans_ = [(p, loan) for p in people for loan in p.get("loans", [])]
        places = _places(request)
        sites = []
        for site, v in visit_sites(service, loans_, list(places.branches)).items():
            here = [loan for _p, loan in loans_ if same_site(loan.library, v["branch"])]
            sites.append(
                SiteOut(
                    site=site,
                    branch=v["branch"],
                    loans=len(here),
                    overdue=sum(due_group(loan) == "overdue" for loan in here),
                    shelf=len((await wishes_at(service, v["branch"], reader))["shelf"]),
                    km=places.km(v["branch"]),
                )
            )
        sites.sort(key=lambda s: (s.km is None, s.km or 0))
        return VisitOut(branch="", cards=cards, sites=sites)
    v = await visit(service, branch, people=people, reader=reader)
    covers = await _cover_keys(request, [loan for _p, loan in v.loans])
    bag = dict.fromkeys(v.bag, branch)
    staying = set(v.keep_state["keep"])

    def loans_out(rows: list[tuple[dict, Any]]) -> list[LoanOut]:
        return [_loan_out(service, p["name"], loan, covers, bag, staying) for p, loan in rows]

    extra_rows = [(p, loan) for p, loan in v.other if loan_key(loan) in bag]
    wish_job = runner.get("wish:" + site_key(branch))
    return VisitOut(
        branch=branch,
        site=v.site,
        cards=cards,
        return_=ReturnOut(
            loans=loans_out(v.returns),
            kept=loans_out(v.kept),
            extra=loans_out(extra_rows),
            bag=v.bag,
            renew_results={
                k: RenewResultOut(ok=bool(r.get("ok")), message=str(r.get("message", "")))
                for k, r in v.keep_state["results"].items()
            },
            packed=v.packed,
            total=v.total,
            percent=v.percent,
            fee=v.fee,
            extra_fees=v.extra_fees,
        ),
        find=FindOut(
            shelf=[_wish_out(w) for w in v.wishes["shelf"]],
            magazin=[_wish_out(w) for w in v.wishes["magazin"]],
            lent=[_wish_out(w) for w in v.wishes["lent"]],
            unknown=[_wish_out(w) for w in v.wishes["unknown"]],
            elsewhere=v.wishes["elsewhere"],
            oldest=v.wishes["oldest"],
            job=job_out(wish_job) if wish_job else None,
        ),
        pickup=PickupOut(
            ready=[
                ReadyOut(
                    card=p["name"],
                    display_name=p["display_name"],
                    pickup_code=p["summary"].pickup_code,
                    ready_for_pickup=p["summary"].ready_for_pickup or 0,
                )
                for p in v.ready
            ],
            ordered=[
                OrderedOut(
                    item_id=o.get("item_id", ""),
                    title=o.get("title", ""),
                    media=o.get("media", ""),
                    isbn=o.get("isbn", ""),
                    pickup=o.get("pickup", ""),
                    verified=bool(o.get("verified")),
                    at=o["ts"],
                )
                for o in v.ordered
            ],
            waiting_reservations=v.waiting_reservations,
        ),
    )


@router.post("/visit/bag", response_model=BagOut, dependencies=[CSRF])
async def visit_bag(user: User, service: Service, body: BagIn) -> BagOut:
    """Tick a loan into or out of the bag for this site's trip (no VÖBB request). The SPA
    queues it while offline and sends it later: ``put`` makes it idempotent."""
    bag = await set_bag(service, body.branch, body.key, body.put, body.clear)
    state = await bag_state(service, body.branch, bag, body.key)
    return BagOut(bag=bag, packed=state["packed"], total=state["total"], percent=state["percent"])


@router.post("/visit/keep", response_model=KeepOut, dependencies=[CSRF])
async def visit_keep(user: User, service: Service, body: KeepIn) -> KeepOut:
    """A loan stays home on this trip (``put="in"``, it leaves the bag) or goes back to the
    ones to return (``"out"``)."""
    state = await set_keep(service, body.branch, body.key, body.put)
    return KeepOut(keep=state["keep"], bag=await trip_bag(service, body.branch))


@router.post("/visit/check", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def visit_check(
    request: Request, user: User, service: Service, runner: Runner, body: BranchIn
) -> JobOut:
    """ "Check now" for a site: ask VÖBB about the wishes that may be on the shelf there, as a
    job ``check_wishes`` (~2 requests per title, at most 40); joins a running check."""
    total, work = await visit_check_work(service, body.branch, body.reader)
    job = await runner.submit(
        "check_wishes",
        work,
        key="wish:" + site_key(body.branch),
        total=total,
        args={"branch": body.branch, "site": site_of(body.branch)},
        origin=_origin(request),
    )
    return job_out(job)


@router.post("/renew", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def renew(
    request: Request, user: User, service: Service, runner: Runner, body: RenewIn
) -> JobOut:
    """Renew (or with ``dry_run``, only ask VÖBB about) a card's loans as a job. The real
    renewal needs VOEBB_ALLOW_RENEW for the card (403 otherwise) and is never retried; the
    same request while it is queued or running joins it."""
    card = service.resolve(body.card)
    if not body.dry_run and not service.settings.allow_renew_for(card):
        raise ActionNotAllowed(f"renewing is disabled for {card!r} (VOEBB_ALLOW_RENEW=false)")
    barcodes = sorted(set(body.barcodes)) if body.barcodes is not None else None
    if barcodes == []:
        raise HTTPException(422, "no loans selected")
    which = hashlib.sha256(repr(barcodes).encode()).hexdigest()[:12]
    mode = "check" if body.dry_run else "renew"

    async def work(job: Job) -> None:
        results = await service.renew(barcodes, card, dry_run=body.dry_run)
        job.result = {
            "dry_run": body.dry_run,
            "renewed": sum(r.success for r in results) if not body.dry_run else 0,
            "results": [
                {
                    "barcode": r.barcode,
                    "title": r.title,
                    "success": r.success,
                    "due_date": r.due_date.isoformat() if r.due_date else None,
                    "message": r.message[:200],
                }
                for r in results
            ],
        }
        job.done = job.total

    job = await runner.submit(
        "renew",
        work,
        key=f"renew:{card}:{mode}:{which}",
        total=len(barcodes) if barcodes is not None else 1,
        args={
            "card": card,
            "display_name": service.display_name(card),
            "count": len(barcodes) if barcodes is not None else None,
            "dry_run": body.dry_run,
        },
        account=card,
        origin=_origin(request),
    )
    return job_out(job)


# ------------------------------------------------------------- search, item


@router.get("/search", response_model=SearchOut)
async def search(
    user: User,
    service: Service,
    q: str = "",
    format: str = "",
    pages: Annotated[int, Query(ge=1, le=10)] = 1,
) -> SearchOut:
    """Catalogue search, ``pages`` result pages of 22 (each page cached on its own, ~2
    requests per new page). Throttled like every VÖBB read: 503 when traffic is limited."""
    q = " ".join(q.split())[:200]
    if len(q) < 2:
        return SearchOut(q=q, results=[], more=False, as_of=None)
    fmts = [Format[format.upper()]] if format.upper() in Format.__members__ else []
    pages = service._search_pages(pages)
    fetched = await service.search(q, fmts, limit=PAGE_SIZE * pages, pages=pages)
    wished: dict[str, list[str]] = {}
    for e in await service.wishlist("all"):
        wished.setdefault(e.item_id, []).append(e.account)
    log = await readlog(service)
    hits = []
    for r in fetched.data:
        found = log.find(item_id=r.item_id, isbn=r.isbn, title=r.title, author=r.author)
        hits.append(
            HitOut(
                item_id=r.item_id,
                title=r.title,
                author=r.author,
                year=r.year,
                media_type=r.media_type,
                available=r.available,
                availability=r.availability,
                isbn=r.isbn,
                ean=r.ean,
                wished_by=wished.get(r.item_id, []),
                read_by=sorted({h.account for h in found if h.kind != "now"}),
            )
        )
    more = len(fetched.data) >= PAGE_SIZE * pages and pages < service.settings.search_max_pages
    return SearchOut(q=q, results=hits, more=more, as_of=fetched.fetched_at)


@router.get("/item/{item_id}", response_model=ItemOut)
async def item(
    request: Request, user: User, service: Service, item_id: str, reader: str = ""
) -> ItemOut:
    """A title with every copy (the reader's libraries first, distance, opening hours),
    who wishes for it and who read it before. 2 requests when not cached."""
    name = service.resolve_reader(reader)
    fetched = await service.item(item_id.strip())
    detail = fetched.data
    rows = copy_rows(detail, service.reader_branches(name), _places(request), True)
    log = await readlog(service)
    found = log.find(
        item_id=detail.item_id, isbn=detail.isbn or "", title=detail.title, author=detail.author
    )
    part = parse_series_title(detail.title)
    return ItemOut(
        item_id=detail.item_id,
        title=part.title if part else detail.title,
        author=detail.author,
        year=detail.year,
        media_type=detail.media_type,
        isbn=detail.isbn or "",
        url=detail.url,
        series=part.series if part else "",
        number=part.number if part else None,
        copies=[
            ItemCopyOut(
                branch=r["c"].branch,
                shelf_mark=r["c"].shelf_mark,
                location=r["c"].location,
                kind=r["kind"],
                text=r["text"],
                mine=r["mine"],
                km=r["km"],
                hours=r["hours"],
            )
            for r in rows
        ],
        wished_by=sorted(
            {e.account for e in await service.wishlist("all") if e.item_id == detail.item_id}
        ),
        read=[ReadOut(reader=h.account, kind=h.kind, when=h.when, exact=h.exact) for h in found],
        as_of=fetched.fetched_at,
    )


# ------------------------------------------------------------------- games


@router.get("/games", response_model=GamesOut)
async def games(
    request: Request,
    user: User,
    platform: str = "",
    q: str = "",
    branch: str = "",
    all: bool = False,
) -> GamesOut:
    """The games index (0 requests): one entry per title and platform, on the shelf first."""
    index = await _games(request).list_games(
        platform, available_only=not all, branch=branch, query=" ".join(q.split())[:80]
    )
    titles = group_titles(index["games"])
    return GamesOut(
        games=[GameOut(**{k: g[k] for k in GameOut.model_fields}) for g in titles],
        platform=platform,
    )


def _watched_out(g: dict[str, Any]) -> WatchedGameOut:
    return WatchedGameOut(
        item_id=g["item_id"],
        title=g["title"],
        notify=g["notify"],
        url=g["url"],
        on_shelf=[
            CopyOut(
                branch=c.branch, shelf_mark=c.shelf_mark, location=c.location, available=c.available
            )
            for c in g["on_shelf"]
        ],
        earliest_due_date=g["earliest_due_date"],
        outside_copies=g["outside_copies"],
        checked_at=g["checked_at"],
        stale=g["stale"],
    )


@router.get("/games/watch", response_model=WatchedGamesOut)
async def watched_games(user: User, service: Service, reader: str = "") -> WatchedGamesOut:
    """The games a reader watches, from their last item page (0 requests)."""
    data = await service.list_watched_games(reader)
    return WatchedGamesOut(reader=data["reader"], games=[_watched_out(g) for g in data["games"]])


@router.post("/games/watch", dependencies=[CSRF])
async def watch_game(user: User, service: Service, body: WatchIn) -> dict[str, Any]:
    """Watch a game record (reads its item page once as the baseline: 2 requests)."""
    out = await service.watch_game(body.item_id, body.reader, notify=body.notify, dry_run=False)
    return {"item_id": out["item_id"], "title": out["title"], "notify": out["notify"]}


@router.post("/games/unwatch", dependencies=[CSRF])
async def unwatch_game(user: User, service: Service, body: WishKeyIn) -> dict[str, Any]:
    return await service.unwatch_game(body.item_id, body.reader, dry_run=False)


# ------------------------------------------------------------ visit helpers


@router.post("/visit/not-on-shelf", response_model=ShelfMissOut, dependencies=[CSRF])
async def not_on_shelf(user: User, service: Service, body: ShelfMissIn) -> ShelfMissOut:
    """ "Not on the shelf": remember the miss for the reader and read the item page again
    (2 requests) - the answer says where the nearest other copy is on the shelf."""
    out = await service.not_on_shelf(body.reader, body.item_id, body.branch)
    return ShelfMissOut(
        item_id=out["item_id"],
        branch=out["branch"],
        url=out["url"],
        checked_at=out["checked_at"],
        source=out["source"],
        warning=out["warning"] or "",
        copies=[
            CopyOut(
                branch=c.branch,
                shelf_mark=c.shelf_mark,
                location=c.location,
                available=c.available,
                due_date=c.due_date,
                returned_recently=getattr(c, "returned_recently", False),
                not_on_shelf=getattr(c, "not_on_shelf", False),
            )
            for c in out["copies"]
        ],
        next_branch=out["next_branch"],
    )


@router.post("/visit/return-check", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def return_check(
    request: Request, user: User, service: Service, runner: Runner, body: BranchIn
) -> JobOut:
    """After returning: refresh the cards and compare with the bag (job ``return_check``,
    1 login per card); joins a running check for the site."""
    return job_out(await service.return_check(body.branch, runner, origin=_origin(request)))


@router.get("/visit/return-check", response_model=ReturnCheckOut)
async def return_check_result(
    user: User, service: Service, runner: Runner, branch: str
) -> ReturnCheckOut:
    """The last return check of a site and its job."""
    result = await service.last_return_check(branch)
    job = runner.get(f"return_check:{site_key(branch.strip())}")
    if job is None and result:
        job = await runner.find(result["job_id"])
    return ReturnCheckOut(job=job_out(job) if job else None, result=to_jsonable_python(result))


# ------------------------------------------------------------------- schema


def spa_openapi(app: FastAPI) -> dict[str, Any]:
    """OpenAPI of the /web/api routes only (for the SPA's TypeScript types)."""
    # FastAPI keeps an included router as one entry (``original_router``), not its routes
    routes = [
        r
        for r in app.routes
        if getattr(getattr(r, "original_router", None), "prefix", "") == PREFIX  # ours, area ones
        or getattr(r, "path", "").startswith(PREFIX)
    ]
    return get_openapi(
        title="voebb-gateway SPA API",
        version=build_info()["version"],
        description="JSON API of the web app (docs/SPA_API.md). Session cookie + X-CSRF-Token.",
        routes=routes,
    )


@router.get("/openapi.json", include_in_schema=False)
async def openapi(request: Request, user: User) -> dict[str, Any]:
    if not hasattr(request.app.state, "spa_openapi"):
        request.app.state.spa_openapi = spa_openapi(request.app)
    return request.app.state.spa_openapi


def install_spa_api(app: FastAPI) -> None:
    """Mount /web/api (only with the web app: it needs its session)."""
    app.include_router(router)
    from .spa_api_wishlist import router as wishlist_router  # it imports this module

    app.include_router(wishlist_router)
