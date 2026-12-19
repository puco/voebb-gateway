"""SPA API for the household pages (docs/SPA_API.md): Reading, Household (readers), Cards,
Libraries and Status - the JSON side of /web/reading, /web/readers, /web/cards,
/web/libraries and /web/status.

Everything here is local data (store, settings, bundled branch data) except two jobs:
refreshing one card (~9 VÖBB requests) and the daily page check (~5). No credentials ever
leave: cards are named by their configured name and display name only (hard rule 8).
"""

from __future__ import annotations

import zlib
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from voebb import VoebbError

from . import hours
from .directory import branch_status
from .i18n import gettext as _
from .i18n import translate_generated
from .jobs import Job
from .pickup import is_preferred
from .places import short_name
from .readlog import borrowed_before, mark_key
from .service import VoebbService
from .spa_api import (
    CSRF,
    PREFIX,
    CardLoansOut,
    JobOut,
    Runner,
    Service,
    User,
    _card_out,
    _origin,
    job_out,
)
from .version import build_info
from .viewmodels import _cached_loans, history, hours_status, load_people, weeks
from .web import (
    FEATURE_ICONS,
    _day_names,
    _me,
    _places,
    _read_sort,
    _status_view,
    _upcoming,
    _who,
    km_text,
    parse_read_on,
    read_on_text,
    use_language,
)

router = APIRouter(prefix=PREFIX, tags=["spa"], dependencies=[Depends(use_language)])


def _cover(isbn: str | None) -> str | None:
    return isbn or None


def _reader(request: Request, service: VoebbService, reader: str) -> str:
    """The reader a page is about: the one asked for, else the web app's "For" choice."""
    return service.resolve_reader(reader) if reader else _who(request, service)


# =================================================================== reading


class PendingOut(BaseModel):
    """A returned loan waiting for "who read it?"."""

    card: str
    card_name: str
    key: str
    title: str
    author: str
    isbn: str
    item_id: str
    media_type: str
    returned_at: float | None
    cover: str | None = None
    readers: list[str] = Field(description="The card's readers (one button each)")


class MarkOut(BaseModel):
    key: str
    title: str
    author: str
    isbn: str
    item_id: str
    marked_at: float | None
    marked_by: str
    read_on: str = Field(description="YYYY-MM-DD, YYYY-MM, YYYY or ''")
    read_on_text: str = Field(description="'12 Mar 2026' / 'Mar 2026' / '2026'")
    cover: str | None = None


class BorrowedOut(BaseModel):
    card: str
    card_name: str
    title: str
    author: str
    isbn: str
    item_id: str
    media_type: str
    returned_at: float
    cover: str | None = None


class ReadingOut(BaseModel):
    reader: str
    reader_name: str
    pending: list[PendingOut]
    marks: list[MarkOut] = Field(description="Newest read first, undated last")
    borrowed: list[BorrowedOut] = Field(description="Went back from the reader's cards")
    several_cards: bool


class MarkIn(BaseModel):
    reader: str = ""
    item_id: str = ""
    isbn: str = ""
    title: str = ""
    author: str = ""


class MarkKeyIn(BaseModel):
    reader: str = ""
    key: str


class ReadDateIn(MarkKeyIn):
    read_on: str = Field("", description="YYYY-MM-DD, YYYY-MM, YYYY, 12.3.2026; '' clears")


class ReturnedIn(BaseModel):
    card: str
    key: str
    reader: str = Field("", description="Who read it; '' = nobody")


class MarkedOut(BaseModel):
    key: str
    marked: bool


def _mark_out(m: dict[str, Any]) -> MarkOut:
    return MarkOut(
        key=m["key"],
        title=m.get("title") or "",
        author=m.get("author") or "",
        isbn=m.get("isbn") or "",
        item_id=m.get("item_id") or "",
        marked_at=m.get("marked_at"),
        marked_by=m.get("marked_by") or "",
        read_on=m.get("read_on") or "",
        read_on_text=read_on_text(m.get("read_on") or "") if m.get("read_on") else "",
        cover=_cover(m.get("isbn")),
    )


@router.get("/reading", response_model=ReadingOut)
async def reading(request: Request, user: User, service: Service, reader: str = "") -> ReadingOut:
    """Returned loans waiting for "who read it?", what the reader read (with dates) and
    what went back from their cards. No VÖBB request."""
    shown = _reader(request, service, reader)
    pending = [
        PendingOut(
            card=row["account"],
            card_name=service.display_name(row["account"]),
            key=row["key"],
            title=row["title"],
            author=row.get("author") or "",
            isbn=row.get("isbn") or "",
            item_id=row.get("item_id") or "",
            media_type=row.get("media_type") or "",
            returned_at=row.get("returned_at"),
            cover=_cover(row.get("isbn")),
            readers=service.card_readers(row["account"]),
        )
        for row in await service.store.returned_pending()  # games are left out there
    ]
    cards = service.readers_by_id[shown].cards if shown in service.readers_by_id else ()
    borrowed = [
        BorrowedOut(
            card=b["account"],
            card_name=service.display_name(b["account"]),
            title=b["title"],
            author=b.get("author") or "",
            isbn=b.get("isbn") or "",
            item_id=b.get("item_id") or "",
            media_type=b.get("media_type") or "",
            returned_at=b["returned_at"],
            cover=_cover(b.get("isbn")),
        )
        for b in borrowed_before(await history(service), list(cards))
    ]
    return ReadingOut(
        reader=shown,
        reader_name=service.display_name(shown),
        pending=pending,
        marks=[_mark_out(m) for m in _read_sort(await service.store.read_marks(shown))],
        borrowed=borrowed,
        several_cards=len(cards) > 1,
    )


@router.post("/reading/mark", response_model=MarkedOut, dependencies=[CSRF])
async def reading_mark(request: Request, user: User, service: Service, body: MarkIn) -> MarkedOut:
    """✓ Read for a reader (local, no request). ``marked`` is False if it already was."""
    if not (body.item_id or body.isbn or body.title):
        raise ValueError(_("No such book found."))
    name = service.resolve_reader(body.reader)
    book = {
        k: v.strip()[:300]
        for k, v in body.model_dump(include={"item_id", "isbn", "title", "author"}).items()
    }
    key = mark_key(**book)
    marked = await service.store.read_mark(name, key, marked_by=_me(request), **book)
    return MarkedOut(key=key, marked=bool(marked))


@router.post("/reading/unmark", dependencies=[CSRF])
async def reading_unmark(user: User, service: Service, body: MarkKeyIn) -> dict[str, bool]:
    name = service.resolve_reader(body.reader)
    return {"removed": bool(await service.store.read_unmark(name, body.key))}


@router.post("/reading/date", response_model=MarkOut, dependencies=[CSRF])
async def reading_date(user: User, service: Service, body: ReadDateIn) -> MarkOut:
    """When a book was read (day, month or year; empty clears it). 422 with a translated
    message for what is not a date or lies in the future."""
    name = service.resolve_reader(body.reader)
    found = [m for m in await service.store.read_marks(name) if m["key"] == body.key]
    if not found:
        raise ValueError(_("No such book found."))
    value = parse_read_on(body.read_on)
    await service.store.set_read_on(name, body.key, value)
    return _mark_out({**found[0], "read_on": value})


@router.post("/reading/returned", dependencies=[CSRF])
async def reading_returned(
    request: Request, user: User, service: Service, body: ReturnedIn
) -> dict[str, Any]:
    """A returned loan: who read it (becomes their read mark), or nobody (``reader=''``)."""
    row = await service.store.history_row(body.card, body.key)
    if row is None:
        raise ValueError(_("No such book found."))
    if not body.reader:
        await service.store.history_review(body.card, body.key, "skip")
        return {"reader": "", "key": ""}
    name = service.resolve_reader(body.reader)
    book = {
        "item_id": row.get("item_id") or "",
        "isbn": row.get("isbn") or "",
        "title": row["title"],
        "author": row.get("author") or "",
    }
    book = {k: v.strip()[:300] for k, v in book.items()}
    key = mark_key(**book)
    await service.store.read_mark(name, key, marked_by=_me(request), **book)
    await service.store.history_review(body.card, body.key, "read")
    return {"reader": name, "key": key}


@router.post("/reading/returned/skip-all", dependencies=[CSRF])
async def reading_skip_all(user: User, service: Service) -> dict[str, int]:
    rows = await service.store.returned_pending(limit=1000)
    for row in rows:
        await service.store.history_review(row["account"], row["key"], "skip")
    return {"skipped": len(rows)}


# ================================================================= household


class HouseholdReaderOut(BaseModel):
    id: str
    name: str
    cards: list[str] = Field(description="Card names; the first sets libraries and alerts")
    linked: bool = Field(description="A login is linked")
    login_name: str
    me: bool = Field(description="Linked to the login using the app")
    branches: list[str] = Field(description="Short names of the reader's libraries")
    wishes: int
    follows: list[str] = Field(description="Followed authors")
    tone: int = Field(description="Avatar colour 0-5, stable per reader")
    deletable: bool = Field(description="Not a card's own reader")


class CardNameOut(BaseModel):
    name: str
    display_name: str


class HouseholdOut(BaseModel):
    readers: list[HouseholdReaderOut]
    cards: list[CardNameOut]
    default_card: str = Field(description="Display name of the default card")
    my_reader: str
    can_link: bool = Field(description="Logged in (not the home network): 'This is me' works")
    created: str = Field("", description="Id of the reader just added")


class ReaderAddIn(BaseModel):
    name: str
    cards: list[str] = []


async def _household(
    service: VoebbService, user: dict[str, Any], created: str = ""
) -> HouseholdOut:
    wishes: dict[str, int] = {}
    for entry in await service.store.wishlist_all(None):
        wishes[entry.account] = wishes.get(entry.account, 0) + 1
    follows: dict[str, list[str]] = {}
    for row in await service.store.authors(None):
        follows.setdefault(row["account"], []).append(row["name"])
    mine = service.reader_for_sub(user.get("sub"))
    return HouseholdOut(
        readers=[
            HouseholdReaderOut(
                id=r.id,
                name=r.name,
                cards=[c for c in r.cards if c in service.account_names],
                linked=bool(r.sub),
                login_name=r.login_name or "",
                me=bool(mine) and r.id == mine,
                branches=[short_name(b) for b in service.reader_branches(r.id)],
                wishes=wishes.get(r.id, 0),
                follows=follows.get(r.id, []),
                tone=zlib.crc32(r.id.encode()) % 6,
                deletable=r.id not in service.account_names,
            )
            for r in service.readers
        ],
        cards=[
            CardNameOut(name=n, display_name=service.display_name(n)) for n in service.account_names
        ],
        default_card=service.display_name(service.settings.default_account),
        my_reader=mine,
        can_link=not user.get("anonymous") and bool(user.get("sub")),
        created=created,
    )


@router.get("/readers", response_model=HouseholdOut)
async def readers(user: User, service: Service) -> HouseholdOut:
    """The household: readers, their cards, linked logins, libraries, wishes, follows."""
    return await _household(service, user)


@router.post("/readers", response_model=HouseholdOut, dependencies=[CSRF])
async def reader_add(user: User, service: Service, body: ReaderAddIn) -> HouseholdOut:
    if not body.name.strip():
        raise ValueError(_("Give a name."))
    created = await service.reader_create(body.name, body.cards)
    return await _household(service, user, created)


@router.post("/readers/{reader}", response_model=HouseholdOut, dependencies=[CSRF])
async def reader_save(reader: str, user: User, service: Service, body: ReaderAddIn) -> HouseholdOut:
    """Name and cards (in order: the first card sets libraries and alerts)."""
    await service.reader_update(reader, body.name, body.cards)
    return await _household(service, user)


@router.post("/readers/{reader}/me", response_model=HouseholdOut, dependencies=[CSRF])
async def reader_me(request: Request, reader: str, user: User, service: Service) -> HouseholdOut:
    """Link this reader to the login (a login links to one reader)."""
    if user.get("anonymous") or not user.get("sub"):
        raise ValueError(_("Log in to link a reader to your login."))
    await service.reader_link(reader, str(user["sub"]), str(user.get("name") or ""))
    request.session.pop("who", None)  # the web app's picker follows the login again
    return await _household(service, user)


@router.post("/readers/{reader}/unlink", response_model=HouseholdOut, dependencies=[CSRF])
async def reader_unlink(reader: str, user: User, service: Service) -> HouseholdOut:
    await service.reader_link(reader, None)
    return await _household(service, user)


@router.post("/readers/{reader}/delete", response_model=HouseholdOut, dependencies=[CSRF])
async def reader_delete(reader: str, user: User, service: Service) -> HouseholdOut:
    """Removes the reader with their wishes and read marks (not a card's own reader)."""
    await service.reader_delete(reader)
    return await _household(service, user)


# ===================================================================== cards


class CardStatusOut(CardLoansOut):
    loans: int = Field(0, description="Loans on the card")
    allow_order: bool = False
    stale: bool = Field(False, description="Older data: VÖBB could not be asked just now")


class CardsOut(BaseModel):
    cards: list[CardStatusOut]
    orders_today: int = Field(description="Orders placed today (whole household)")
    max_orders: int


class CardRefreshIn(BaseModel):
    origin: str = ""


@router.get("/cards", response_model=CardsOut)
async def cards(user: User, service: Service) -> CardsOut:
    """Each card: validity, counters, pickup code, the renew/order switches (cache; an
    expired card is read again in the background). Never the card number or password."""
    s = service.settings
    out = []
    for p in await load_people(service, swr=True):
        base = _card_out(service, p).model_dump()
        out.append(
            CardStatusOut(
                **base,
                loans=len(p.get("loans", [])),
                allow_order=s.allow_order_for(p["name"]),
                stale=bool(p.get("stale")),
            )
        )
    return CardsOut(
        cards=out, orders_today=await service.orders_today(), max_orders=s.max_orders_per_day
    )


async def refresh_card(service: VoebbService, card: str, job: Job) -> None:
    """Job ``refresh_loans`` for one card (~9 requests). Result like the all-cards one."""
    prefix = f"{card}|"
    before = {k: v for k, v in (await _cached_loans(service)).items() if k.startswith(prefix)}
    errors: list[str] = []
    try:
        fetched = await service.account(card, refresh=True)
        if fetched.warning:
            errors.append(f"{service.display_name(card)}: {translate_generated(fetched.warning)}")
    except VoebbError as err:
        errors.append(f"{service.display_name(card)}: {translate_generated(str(err))}")
    after = {k: v for k, v in (await _cached_loans(service)).items() if k.startswith(prefix)}
    await job.step()
    who = service.display_name(card)

    def row(loan: Any) -> dict[str, str]:
        return {"title": loan.title, "who": who, "card": card}

    job.result = {
        "returned": [row(before[k][1]) for k in before if k not in after],
        "new": [row(after[k][1]) for k in after if k not in before],
        "errors": errors,
    }


@router.post("/cards/{card}/refresh", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def card_refresh(
    request: Request,
    card: str,
    user: User,
    service: Service,
    runner: Runner,
    body: CardRefreshIn | None = None,
) -> JobOut:
    """Read one card from VÖBB again (~9 requests) as a job; joins a running one."""
    name = service.resolve(card)
    job = await runner.submit(
        "refresh_loans",
        lambda job: refresh_card(service, name, job),
        key=f"loans:{name}",
        total=1,
        args={"card": name, "display_name": service.display_name(name), "cards": 1},
        account=name,
        origin=_origin(request, body.origin if body else ""),
    )
    return job_out(job)


# ================================================================= libraries


class DayHoursOut(BaseModel):
    day: str = Field(description="Short weekday name")
    hours: str = Field(description="'10:00–19:00', '' = closed")
    desk: str | None = Field(
        None, description="Service desk hours where they differ; '' = no service desk"
    )
    today: bool = False


class UpcomingOut(BaseModel):
    starts: date
    regular: bool = Field(description="Regular hours again (else: special hours)")
    week: list[DayHoursOut]


class FeatureOut(BaseModel):
    name: str
    mark: str


class LibraryOut(BaseModel):
    name: str
    short: str
    address: str
    lat: float
    lon: float
    km: float | None
    distance: str
    fav: bool = Field(description="One of the reader's libraries")
    known: bool = Field(description="Opening hours known")
    open_now: bool
    state: str = Field(description="'Open until 19:00' / 'opens Mon 10:00' / 'Closed'")
    status: str = Field(description="Longer form for the map: 'Closed, opens Mon 10:00'")
    today: str = Field(description="Today's opening hours")
    today_desk: str | None = Field(None, description="Today's desk hours where they differ")
    closed_today: bool
    self_service: bool = Field(description="Open, but nobody at the desk now")
    week: list[DayHoursOut]
    upcoming: list[UpcomingOut]
    special_from: date | None = Field(None, description="Special hours announced from")
    hours_text: str = Field(description="Raw hours when they could not be read as a week")
    notice: str
    closed_on_holidays: bool
    return_box: str
    no_return_box: bool
    phone: str
    features: list[FeatureOut]
    hours_checked: str
    hours_source: str


class LibrariesOut(BaseModel):
    libraries: list[LibraryOut] = Field(description="Nearest first")
    home: list[float] | None
    directory: bool = Field(description="Hours from voebb.de (else OpenStreetMap)")
    reader: str
    reader_name: str
    now: datetime
    weekday: int


def _day_rows(
    week: hours.Week | None, staffed: hours.Week | None, weekday: int | None
) -> list[DayHoursOut]:
    if week is None:
        return []
    names = _day_names()
    out = []
    for i, spans in enumerate(week.days):
        desk = hours.service_differs(week, staffed, i)
        out.append(
            DayHoursOut(
                day=names[i],
                hours=hours.span_text(spans),
                desk=None if desk is None else hours.span_text(desk),
                today=i == weekday,
            )
        )
    return out


def _state_text(state: hours.Status | None, weekday: int) -> str:
    if state is None:
        return _("hours unknown")
    if state.open_now and state.until:
        return _("Open") + " " + _("until {time}", time=f"{state.until:%H:%M}")
    if state.next_time is not None and state.next_day is not None:
        when = f"{state.next_time:%H:%M}"
        if state.next_day != weekday:
            when = f"{_day_names()[state.next_day]} {when}"
        return _("opens {when}", when=when)
    return _("Closed")


@router.get("/libraries", response_model=LibrariesOut)
async def libraries(
    request: Request, user: User, service: Service, reader: str = ""
) -> LibrariesOut:
    """Every VÖBB branch by distance from home, opening and service-desk hours (today, the
    week, announced special hours), notices, the reader's libraries (★). Bundled data and
    the weekly directory - no request."""
    shown = _reader(request, service, reader)
    preferred = service.reader_branches(shown)
    now = datetime.now(hours.BERLIN)
    weekday = now.weekday()
    places = _places(request)
    rows = []
    for name, place, km in places.all_by_distance():
        week, staffed = weeks(place, now)
        state = branch_status(place, week, now)
        desk_state = branch_status(place, staffed, now, desk=True)
        upcoming = _upcoming(place, now)
        today_desk = hours.service_differs(week, staffed, weekday)
        rows.append(
            LibraryOut(
                name=name,
                short=short_name(name),
                address=place.get("address", ""),
                lat=place["lat"],
                lon=place["lon"],
                km=km,
                distance=km_text(km),
                fav=is_preferred(name, preferred),
                known=week is not None,
                open_now=bool(state and state.open_now),
                state=_state_text(state, weekday) if week else _("hours unknown"),
                status=hours_status(state, weekday) if week else _("hours unknown"),
                today=hours.span_text(week.today(now)) if week else "",
                today_desk=None if today_desk is None else hours.span_text(today_desk),
                closed_today=bool(week and not week.days[weekday]),
                self_service=bool(
                    state and state.open_now and desk_state and not desk_state.open_now
                ),
                week=_day_rows(week, staffed, weekday),
                upcoming=[
                    UpcomingOut(
                        starts=u["starts"],
                        regular=u["regular"],
                        week=_day_rows(u["week"], u["staffed"], None),
                    )
                    for u in upcoming
                ],
                special_from=next((u["starts"] for u in upcoming if not u["regular"]), None),
                hours_text=place.get("hours", "") or "",
                notice=place.get("notice", "") or "",
                closed_on_holidays=bool(week and week.closed_on_holidays),
                return_box=place.get("return_box", "") or "",
                no_return_box=place.get("return_box") == "Keine",
                phone=place.get("phone", "") or "",
                features=[
                    FeatureOut(name=f, mark=FEATURE_ICONS.get(f, ""))
                    for f in place.get("features") or []
                ],
                hours_checked=str(place.get("hours_checked", "") or ""),
                hours_source=place.get("hours_source", "") or "",
            )
        )
    return LibrariesOut(
        libraries=rows,
        home=list(places.home) if places.home else None,
        directory=any(r.hours_source == "voebb.de" for r in rows),
        reader=shown,
        reader_name=service.display_name(shown),
        now=now,
        weekday=weekday,
    )


# ==================================================================== status


class DayRequestsOut(BaseModel):
    label: str
    date: str
    requests: int
    background: int
    fg_pct: float
    bg_pct: float


class BackgroundJobOut(BaseModel):
    name: str
    when: str
    last: str
    tone: str


class EventOut(BaseModel):
    ts: float
    kind: str
    account: str
    account_name: str
    detail: str
    tone: str


class CanaryOut(BaseModel):
    at: float | None = None
    ok: bool = False
    skipped: bool = False
    error: str = ""


class CardCacheOut(BaseModel):
    name: str
    display_name: str
    age_minutes: int | None


class BuildOut(BaseModel):
    label: str
    url: str
    built_text: str


class StatusOut(BaseModel):
    headline: str
    tone: str = Field(description="ok | warn | bad")
    used: int
    budget: int
    remaining: int
    interactive: int
    background_used: int
    background_limit: int
    circuit_open: bool
    paused_until: datetime | None
    failures: int
    threshold: int
    pause_min: int
    max_h: int
    last_request_at: datetime | None
    latency_median: str
    latency_p95: str
    latency_samples: int
    days: list[DayRequestsOut] = Field(description="Last 14 days, today last")
    jobs: list[BackgroundJobOut] = Field(description="Background work that is switched on")
    notifications: bool
    events: list[EventOut]
    canary: CanaryOut | None
    canary_job: JobOut | None = Field(None, description="The last 'Check now' of this process")
    cards_cached: list[CardCacheOut]
    uptime: str
    started_at: datetime
    build: BuildOut


def _event_tone(kind: str) -> str:
    if "error" in kind or "failed" in kind:
        return "bad"
    if kind in ("renewed", "ordered", "wishlist_available"):
        return "ok"
    if kind.startswith("wishlist") or kind == "new_releases":
        return "brand"
    return "muted"


@router.get("/status", response_model=StatusOut)
async def status(request: Request, user: User, service: Service, runner: Runner) -> StatusOut:
    """Traffic budget (today and 14 days), circuit breaker, voebb.de latency, the daily
    page check, cache ages, background work, recent events, the build. No request."""
    gateway = await service.status()
    view = _status_view(service.settings, service, gateway)
    s = view["stats"]
    canary = gateway.get("canary")
    build = build_info()
    job = runner.get("canary")
    return StatusOut(
        headline=view["headline"][0],
        tone=view["headline"][1],
        used=s.used,
        budget=s.budget,
        remaining=s.remaining,
        interactive=view["interactive"],
        background_used=s.background_used,
        background_limit=s.background_limit,
        circuit_open=s.circuit_open,
        paused_until=gateway.get("paused_until"),
        failures=view["breaker"]["failures"],
        threshold=view["breaker"]["threshold"],
        pause_min=view["breaker"]["pause_min"],
        max_h=view["breaker"]["max_h"],
        last_request_at=s.last_request_at,
        latency_median=view["latency"]["median"],
        latency_p95=view["latency"]["p95"],
        latency_samples=view["latency"]["samples"],
        days=[DayRequestsOut(**d) for d in view["days"]],
        jobs=[BackgroundJobOut(**j) for j in view["jobs"]],
        notifications=bool(gateway.get("notifications")),
        events=[
            EventOut(
                ts=e["ts"],
                kind=e["kind"],
                account=str(e.get("account") or ""),
                account_name=service.display_name(e["account"]) if e.get("account") else "",
                detail=str(e.get("error") or e.get("item_id") or ""),
                tone=_event_tone(e["kind"]),
            )
            for e in gateway.get("recent_events") or []
        ],
        canary=CanaryOut(
            at=canary.get("at"),
            ok=bool(canary.get("ok")),
            skipped=bool(canary.get("skipped")),
            error=str(canary.get("error") or ""),
        )
        if canary
        else None,
        canary_job=job_out(job) if job else None,
        cards_cached=[
            CardCacheOut(name=n, display_name=service.display_name(n), age_minutes=age)
            for n, age in (gateway.get("accounts") or {}).items()
        ],
        uptime=view["uptime"],
        started_at=gateway["started_at"],
        build=BuildOut(label=build["label"], url=build["url"], built_text=build["built_text"]),
    )


async def run_canary(service: VoebbService, job: Job) -> None:
    """Job ``canary``: the daily page check, now (~5 requests; a traffic limit skips it)."""
    result = await service.canary()
    await job.step()
    job.result = {
        "ok": bool(result.get("ok")),
        "skipped": bool(result.get("skipped")),
        "error": str(result.get("error") or ""),
        "at": result.get("at"),
    }
    if not result.get("ok") and not result.get("skipped"):
        job.error = _("Daily check: {error}", error=result.get("error", ""))


@router.post("/status/canary", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def status_canary(request: Request, user: User, service: Service, runner: Runner) -> JobOut:
    """Check VÖBB pages now: one search and one item page (~5 requests), as a job."""
    job = await runner.submit(
        "canary",
        lambda job: run_canary(service, job),
        key="canary",
        total=1,
        origin=_origin(request),
    )
    return job_out(job)
