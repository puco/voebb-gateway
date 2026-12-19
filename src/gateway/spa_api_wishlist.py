"""SPA API (docs/SPA_API.md): the wishlist and series pages under /web/api.

Everything the old pages (``/web/wishlist``, ``/web/series``) can do: per-reader wishes with
status, places, editions and read notices; adding by record, by ISBN/title and in bulk;
"Check now", "Look for the book" and the series' "Check VÖBB" as jobs (they ask VÖBB);
switching a wish to another edition and removing it (no request); a series' volumes with
read / next / wished marks, "wish all unread" and the follow settings.

Same auth as gateway.spa_api: the web session, ``X-CSRF-Token`` on writes.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from .jobs import Job
from .pickup import is_preferred
from .places import short_name
from .series import sub_series_key
from .series_follow import SeriesFollow
from .spa_api import (
    CSRF,
    PREFIX,
    JobOut,
    Runner,
    Service,
    User,
    WishAddedOut,
    WishKeyIn,
    _origin,
    job_out,
)
from .viewmodels import (
    WISH_CHECKS,
    WISH_FILTERS,
    add_wishes,
    readlog,
    series_marks,
    series_order,
    wish_all,
    wish_check_key,
    wish_check_plan,
    wish_check_work,
    wish_row,
)
from .web import (
    _discovery,
    _game_covers,
    _mark_read,
    _me,
    _resolve_in_turn,
    _resolve_soon,
    _wish,
    _wish_formats,
    use_language,
)

router = APIRouter(prefix=PREFIX, tags=["spa"], dependencies=[Depends(use_language)])

SERIES_VOLUME_COST = 5  # VÖBB requests per series volume check (search + item page)

# ------------------------------------------------------------------ models


class PlaceOut(BaseModel):
    mark: str = Field(description="Shelf mark ('' when only the library is known)")
    branch: str


class EditionOut(BaseModel):
    """Another VÖBB version of the same work (book, audiobook CD, eBook ...)."""

    item_id: str
    title: str = ""
    media_type: str = ""
    print: bool = Field(description="A printed book")
    available: bool | None = None


class WishFormatOut(BaseModel):
    """The wish's format and the work's other versions (cached, 0 requests)."""

    media: str = Field(description="Media type of the wished record ('' = unknown)")
    print: bool = Field(description="The wished record is a printed book")
    others: list[EditionOut] | None = Field(
        description="Other versions; null = never looked up ('Look for the book')"
    )


class WishOut(BaseModel):
    """One wish (a wishlist row): status and where it stands, from cached item pages."""

    item_id: str = Field(description="VÖBB record, or a placeholder 'find:…' while pending")
    reader: str
    title: str
    author: str
    series: str
    number: int | None
    platform: str = Field(description="Console badge, e.g. 'Switch' ('' = not a game)")
    status: Literal["pending", "unchecked", "shelf", "magazin", "nothere", "lent"]
    places: list[PlaceOut] = Field(description="Where it is on the shelf, theirs first")
    more: int = Field(description="Further places not listed")
    back: date | None = Field(description="Lent everywhere: the earliest due date")
    magazin: bool = Field(description="A copy in the stacks can be ordered")
    magazin_branch: str = Field("", description="The library whose stacks have it")
    cover: str = Field(description="Key for /web/cover/{key}: ISBN or igdb-… ('' = none)")
    media: str
    added_at: float
    checked_at: float | None
    error: str = ""
    isbn: str = Field("", description="Placeholder's ISBN (pending wishes), for the book page")
    branches: list[str] = Field(description="The wish's libraries ('only: …' when not there)")
    read_by: list[str] = Field(description="Readers who had it before (loan history or mark)")
    format: WishFormatOut | None = Field(description="Set when the format is worth a word")


class WishlistOut(BaseModel):
    rows: list[WishOut] = Field(description="Everyone's wishes; a series stays in volume order")
    counts: dict[str, int] = Field(description="Per status filter: shelf, magazin, lent")
    oldest_check: float | None = Field(description="Unix time of the oldest check")
    last_check: float | None = Field(None, description="Unix time of the newest check")
    never_checked: int
    checks: int = Field(WISH_CHECKS, description="Titles one 'Check now' asks VÖBB about at most")
    short: dict[str, str] = Field({}, description="Short names of the libraries named above")
    job: JobOut | None = Field(description="The wishlist check, while it runs")


class WishIn(BaseModel):
    item_id: str
    reader: str = ""
    title: str = ""
    author: str = ""
    series: str = ""
    number: int | None = None


class WishBookIn(BaseModel):
    """A book without a VÖBB record yet: looked up in the background (one search)."""

    reader: str = ""
    isbn: str = ""
    title: str = ""
    author: str = ""
    series: str = ""
    number: int | None = None


class PickIn(BaseModel):
    id: str = Field("", description="VÖBB record ('' = look it up by ISBN/title)")
    isbn: str = ""
    title: str = ""
    author: str = ""
    series: str = ""
    no: str | int | None = Field("", description="Volume number")


class BulkIn(BaseModel):
    reader: str = ""
    kind: Literal["item", "book"] = Field(
        "item", description="item: catalogue records (Search); book: placeholders (Discover)"
    )
    do: Literal["wish", "read"] = Field("wish", description="Add to the wishlist / mark read")
    picks: list[PickIn] = Field(max_length=200)


class BulkOut(WishAddedOut):
    marked: int = Field(0, description="do=read: titles marked as read")


class ReaderIn(BaseModel):
    reader: str = Field("", description="'' = everyone")


class SwitchIn(BaseModel):
    item_id: str
    reader: str = ""
    to: str = Field(description="One of the wish's known editions")


class SwitchedOut(BaseModel):
    item_id: str = Field(description="The record the wish now points to")


class VolumeOut(BaseModel):
    index: int
    number: int | None
    title: str
    author: str
    isbn: str
    item_id: str
    status: str = Field(
        description="on_loan | at_your_libraries | elsewhere | all_lent | not_in_voebb | not_checked"
    )
    branches: list[str] = Field(description="Libraries with a copy on the shelf")
    mine: list[str] = Field([], description="Of those, the reader's libraries")
    earliest_due: date | None
    on_loan_by: str
    note: str
    series: str = Field(description="Its sub-series ('' = the one asked for)")
    read: bool = Field(description="The reader read it (loan history or read mark)")
    wished: bool
    next: bool = Field(description="The reader's next volume: the first neither read nor on loan")
    editions: list[EditionOut] = Field([], description="Other VÖBB versions ('Also at VÖBB')")


class SeriesOut(BaseModel):
    series: str
    author: str
    reader: str
    volumes: list[VolumeOut]
    preferred: list[str] = Field([], description="The reader's libraries")
    unchecked: int = Field(description="Volumes not looked up in VÖBB yet")
    cap: int = Field(description="Volumes one VÖBB check looks up at most")
    wish_all: int = Field(description="Volumes 'wish all unread' would add now")
    wish_all_left: int = Field(0, description="Unread volumes left for the next 'wish all'")
    follow: FollowOut | None = Field(description="The reader follows this series")
    short: dict[str, str] = Field({}, description="Short names of the libraries named above")


class SeriesIn(BaseModel):
    series: str
    author: str = ""
    reader: str = ""


class FollowOut(BaseModel):
    """A reader's follow settings for one series (gateway.series_follow)."""

    reader: str
    series_key: str
    name: str
    author: str = ""
    language: str = ""
    in_order: bool = Field(description="Read in order: only the next volumes matter")
    watch_ahead: int = Field(description="In order: how many next volumes are watched")
    notify_shelf: bool
    notify_new: bool


class FollowIn(BaseModel):
    series: str
    author: str | None = None
    reader: str = ""
    in_order: bool | None = None
    watch_ahead: int | None = Field(None, ge=0, le=20)
    notify_shelf: bool | None = None
    notify_new: bool | None = None


class UnfollowIn(BaseModel):
    key: str = Field(description="FollowOut.series_key")
    reader: str = ""


class FollowedVolumeOut(BaseModel):
    key: str
    series: str
    number: int | None
    title: str
    isbn: str
    status: str
    item_id: str
    branches: list[str]
    earliest_due: date | None
    on_loan_by: str
    read: bool
    next: bool
    after: int | None = Field(description="In order: comes after the next one by this many")
    watched: bool


class FollowedSeriesOut(BaseModel):
    series: str
    follow: FollowOut
    next_volume: FollowedVolumeOut | None
    status: str = Field(description="The next volume's status, or no_volumes / complete ...")
    suggest_in_order: bool = Field(description="The reader seems to read it in order")
    as_of: str
    warning: str = ""
    volumes: list[FollowedVolumeOut] = []


class FollowedOut(BaseModel):
    reader: str
    series: list[FollowedSeriesOut]


# ----------------------------------------------------------------- wishlist


def _edition_out(o: dict[str, Any]) -> EditionOut:
    return EditionOut(
        item_id=o.get("item_id") or "",
        title=o.get("title") or "",
        media_type=o.get("media_type") or "",
        print=bool(o.get("print")),
        available=o.get("available"),
    )


@router.get("/wishlist", response_model=WishlistOut)
async def wishlist(request: Request, user: User, service: Service, runner: Runner) -> WishlistOut:
    """Everyone's wishes with status, places, editions and read notices (cached item pages
    only, 0 requests)."""
    entries = await service.wishlist("all")
    rows = []
    for e in entries:
        item = None if e.pending else await service.peek_item(e.item_id)
        rows.append(wish_row(service, e, item, service.reader_branches(e.account)))
    rows = series_order(rows)
    await _game_covers(request, rows)  # IGDB keys for console games (cached, no network)
    formats = await _wish_formats(_discovery(request), entries)
    log = await readlog(service)
    out = []
    for r in rows:
        e = r["entry"]
        found = log.find(item_id=e.item_id, isbn=e.pending_isbn, title=r["title"], author=e.author)
        out.append(
            _wish_row_out(
                r, formats.get(e.item_id), sorted({h.account for h in found if h.kind != "now"})
            )
        )
    times = [r["entry"].last_checked_at or 0 for r in rows if not r["entry"].pending]
    job = runner.get(wish_check_key(""))
    return WishlistOut(
        rows=out,
        counts={f: sum(r["status"] in WISH_FILTERS[f] for r in rows) for f in WISH_FILTERS},
        oldest_check=min((t for t in times if t), default=None),
        last_check=max((t for t in times if t), default=None),
        never_checked=sum(1 for t in times if not t),
        job=job_out(job) if job and job.running else None,
        short=_short(
            [p.branch for w in out for p in w.places]
            + [b for w in out for b in w.branches]
            + [w.magazin_branch for w in out]
        ),
    )


def _short(branches: list[str]) -> dict[str, str]:
    """'Pankow: Bibliothek am Wasserturm' -> 'Wasserturm', as the old pages show them."""
    return {b: short_name(b) for b in dict.fromkeys(branches) if b}


def _wish_row_out(r: dict[str, Any], fmt: dict[str, Any] | None, read_by: list[str]) -> WishOut:
    e = r["entry"]
    magazin = r["magazin"]
    return WishOut(
        item_id=e.item_id,
        reader=e.account,
        title=r["title"],
        author=e.author,
        series=r["series"],
        number=r["number"],
        platform=r["platform"],
        status=r["status"],
        places=[PlaceOut(**p) for p in r["places"]],
        more=r["more"],
        back=r["back"],
        magazin=bool(magazin),
        magazin_branch=getattr(magazin, "branch", "") if magazin else "",
        cover=r["cover"],
        media=r["media"],
        added_at=e.added_at,
        checked_at=e.last_checked_at,
        error=e.last_error or "",
        isbn=e.pending_isbn,
        branches=list(e.branches),
        read_by=read_by,
        format=WishFormatOut(
            media=fmt["media"] or "",
            print=bool(fmt["print"]),
            others=None if fmt["others"] is None else [_edition_out(o) for o in fmt["others"]],
        )
        if fmt
        else None,
    )


@router.post("/wishlist", response_model=WishAddedOut, dependencies=[CSRF])
async def wishlist_add(user: User, service: Service, body: WishIn) -> WishAddedOut:
    """Put a catalogue record on a reader's wishlist (no VÖBB request)."""
    name = service.resolve_reader(body.reader)
    have = {e.item_id for e in await service.wishlist(name)}
    pick = {
        "id": body.item_id,
        "isbn": "",
        "title": body.title,
        "author": body.author,
        "series": body.series,
        "no": str(body.number or ""),
    }
    added, skipped, capped = await add_wishes(service, name, [pick], "item", have)
    return WishAddedOut(added=len(added), skipped=skipped, capped=capped)


@router.post("/wishlist/book", response_model=WishAddedOut, dependencies=[CSRF])
async def wishlist_add_book(
    request: Request, user: User, service: Service, runner: Runner, body: WishBookIn
) -> WishAddedOut:
    """Wish for a book by ISBN or title/author (Discover, a series volume, typed in): a
    placeholder that is looked up in VÖBB in the background right away (one catalogue
    search, background budget) - also works as "tell me when the library gets it"."""
    if not (body.isbn.strip() or body.title.strip()):
        raise ValueError("Give an ISBN or a title.")
    name = service.resolve_reader(body.reader)
    have = {e.item_id for e in await service.wishlist(name)}
    pick = {
        "id": "",
        "isbn": body.isbn,
        "title": body.title,
        "author": body.author,
        "series": body.series,
        "no": str(body.number or ""),
    }
    added, skipped, capped = await add_wishes(service, name, [pick], "book", have)
    for entry in added:
        runner.run(_resolve_soon(_discovery(request), entry), name="resolve-wish")
    return WishAddedOut(added=len(added), skipped=skipped, capped=capped)


@router.post("/wishlist/bulk", response_model=BulkOut, dependencies=[CSRF])
async def wishlist_bulk(
    request: Request, user: User, service: Service, runner: Runner, body: BulkIn
) -> BulkOut:
    """Several titles at once (ticked Search results: ``kind=item``, no request; Discover
    results or a typed list: ``kind=book``, placeholders looked up one after the other in
    the background, at most BULK_DISCOVER_MAX per call). ``do=read`` marks them as read
    instead (local only)."""
    name = service.resolve_reader(body.reader)
    picks = [
        {
            k: str(getattr(p, k) or "").strip()[:300]
            for k in ("id", "isbn", "title", "author", "series", "no")
        }
        for p in body.picks
    ]
    if body.do == "read":
        marked = 0
        for p in picks:
            if p["id"] or p["isbn"] or p["title"]:
                marked += await _mark_read(
                    service,
                    name,
                    _me(request),
                    item_id=p["id"],
                    isbn=p["isbn"],
                    title=p["title"],
                    author=p["author"],
                )
        return BulkOut(added=0, skipped=0, capped=0, marked=marked)
    have = {e.item_id for e in await service.wishlist(name)}
    added, skipped, capped = await add_wishes(service, name, picks, body.kind, have)
    if pending := [e for e in added if e.pending]:
        runner.run(_resolve_in_turn(_discovery(request), pending), name="resolve-wishes")
    return BulkOut(added=len(added), skipped=skipped, capped=capped)


@router.post("/wishlist/remove", dependencies=[CSRF])
async def wishlist_remove(user: User, service: Service, body: WishKeyIn) -> dict[str, bool]:
    return {"removed": await service.wishlist_remove(body.item_id, body.reader)}


@router.post("/wishlist/check", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def wishlist_check(
    request: Request, user: User, service: Service, runner: Runner, body: ReaderIn
) -> JobOut:
    """Ask VÖBB about the wishes, checked longest ago first (2 requests per record, at most
    40 and what the daily budget allows), as a job ``check_wishes``; joins a running one."""
    reader = body.reader if body.reader in service.readers_by_id else ""
    key = wish_check_key(reader)
    job = runner.get(key)
    if not (job and job.running):
        wishes = [e for e in await service.wishlist("all") if not reader or e.account == reader]
        groups, wanted, limited = wish_check_plan(service, wishes)

        async def work(job: Job) -> None:
            await wish_check_work(service, groups, job)

        job = await runner.submit(
            "check_wishes",
            work,
            key=key,
            total=len(groups),
            args={"reader": reader or "all"},
            account=reader,
            result={"wanted": wanted, "new": 0, "errors": 0, "limited": limited},
            origin=_origin(request),
        )
    return job_out(job)


@router.get("/wishlist/check", response_model=JobOut | None)
async def wishlist_check_status(
    user: User, service: Service, runner: Runner, reader: str = ""
) -> JobOut | None:
    """The latest check for this reader filter (running, or finished a little while ago)."""
    job = runner.get(wish_check_key(reader if reader in service.readers_by_id else ""))
    return job_out(job) if job else None


@router.post("/wishlist/editions", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def wishlist_editions(
    request: Request, user: User, service: Service, runner: Runner, body: WishKeyIn
) -> JobOut:
    """ "Look for the book": the other VÖBB versions of a wish (one catalogue search, about
    3 requests, cached 30 days) as a job ``find_editions``. The result says how many
    printed editions were found; the wishlist then offers "Switch to the book"."""
    entry = await _wish(service, body.reader, body.item_id)
    key = f"editions:{entry.item_id}"
    job = runner.get(key)
    if not (job and job.running):
        discovery = _discovery(request)

        async def work(job: Job) -> None:
            service.throttle.check(3)  # one catalogue search: stop before, not halfway
            found = await discovery.find_editions(entry)
            job.result["printed"] = sum(
                1 for o in found if o["print"] and o["item_id"] != entry.item_id
            )
            await job.step()

        job = await runner.submit(
            "find_editions",
            work,
            key=key,
            total=1,
            args={"title": entry.title, "reader": entry.account},
            account=entry.account,
            result={"printed": 0},
            origin=_origin(request),
        )
    return job_out(job)


@router.post("/wishlist/switch", response_model=SwitchedOut, dependencies=[CSRF])
async def wishlist_switch(
    request: Request, user: User, service: Service, body: SwitchIn
) -> SwitchedOut:
    """Point a wish at another version of the same work (e.g. the book instead of the
    audiobook CD), keeping the reader, note and libraries. Only to a version found for this
    wish - never an arbitrary record. No request."""
    entry = await _wish(service, body.reader, body.item_id)
    known = await _discovery(request).editions(body.item_id) or []
    if not any(o["item_id"] == body.to for o in known):
        raise ValueError("That edition is not one of this wish's editions.")
    store = service.store
    await store.wishlist_add(
        entry.account,
        body.to,
        title=entry.title,
        author=entry.author,
        note=entry.note,
        branches=entry.branches,
        series=entry.series,
        series_number=entry.series_number,
        added_at=entry.added_at,
    )
    await store.wishlist_remove(entry.account, body.item_id)
    await store.cache_put(  # the new record knows the same editions
        f"meta:editions:{body.to}", known, service.settings.ttl_metadata
    )
    return SwitchedOut(item_id=body.to)


# ------------------------------------------------------------------ series


@router.get("/series", response_model=SeriesOut)
async def series(
    request: Request,
    user: User,
    service: Service,
    name: str,
    author: str = "",
    reader: str = "",
    check: bool = False,
) -> SeriesOut:
    """A series' volumes for a reader: read / next / wished and where they stand. Without
    ``check`` only free data (metadata, loans, cache). ``check`` looks volumes up in VÖBB
    (~5 requests each, capped) - the app asks for it only after a ``check_series`` job has
    filled the cache (POST /series/check)."""
    who = service.resolve_reader(reader)
    overview = await _discovery(request).series_overview(
        series=name.strip()[:120],
        author=author.strip()[:120],
        account=who,
        max_checks=None if check else 0,
    )
    log = await readlog(service)
    marks = series_marks(overview, who, log, await service.wishlist(who))
    picks = wish_all(overview, marks)
    follow = await _follow_of(request, who, overview.series or name)
    preferred = service.reader_branches(who)
    return SeriesOut(
        series=overview.series or name,
        author=author,
        reader=who,
        preferred=list(overview.preferred or []),
        volumes=[
            VolumeOut(
                index=i,
                number=v.number,
                title=v.book.title,
                author=v.book.authors[0] if v.book.authors else "",
                isbn=v.book.isbn,
                item_id=v.item_id,
                status=v.status,
                branches=v.branches,
                mine=[b for b in v.branches if is_preferred(b, preferred)],
                earliest_due=v.earliest_due,
                on_loan_by=v.on_loan_by,
                note=v.note,
                series=v.series,
                read=i in marks["read"],
                wished=i in marks["wished"],
                next=marks["next"] == i,
                editions=[_edition_out(o) for o in v.editions if o.get("item_id") != v.item_id],
            )
            for i, v in enumerate(overview.volumes)
        ],
        unchecked=sum(v.status == "not_checked" for v in overview.volumes),
        cap=service.settings.series_voebb_checks,
        wish_all=len(picks["picks"]),
        wish_all_left=picks["left"],
        follow=follow,
        short=_short(
            list(overview.preferred or []) + [b for v in overview.volumes for b in v.branches]
        ),
    )


@router.post("/series/check", status_code=202, response_model=JobOut, dependencies=[CSRF])
async def series_check(
    request: Request, user: User, service: Service, runner: Runner, body: SeriesIn
) -> JobOut:
    """ "Check VÖBB" for a series' volumes as a job ``check_series``: one catalogue search
    and the best match's item page per volume (~5 requests), at most ``series_voebb_checks``
    volumes; it stops - never retries - when the budget or the circuit breaker says no.
    Joins a running check of the same series for the same reader."""
    who = service.resolve_reader(body.reader)
    name = body.series.strip()[:120]
    author = body.author.strip()[:120]
    if not name:
        raise ValueError("Give a series name.")
    key = f"series:{who}:{sub_series_key(name) or name.casefold()}"
    job = runner.get(key)
    if not (job and job.running):
        discovery = _discovery(request)

        async def work(job: Job) -> None:
            service.throttle.check(SERIES_VOLUME_COST)  # at least one volume, or nothing
            overview = await discovery.series_overview(
                series=name, author=author, account=who, max_checks=None
            )
            job.result["checked"] = overview.checked
            job.result["unchecked"] = sum(v.status == "not_checked" for v in overview.volumes)
            await job.step()

        job = await runner.submit(
            "check_series",
            work,
            key=key,
            total=1,
            args={"series": name, "author": author, "reader": who},
            account=who,
            result={"checked": 0, "unchecked": 0},
            origin=_origin(request),
        )
    return job_out(job)


@router.post("/series/wish-all", response_model=WishAddedOut, dependencies=[CSRF])
async def series_wish_all(
    request: Request, user: User, service: Service, runner: Runner, body: SeriesIn
) -> WishAddedOut:
    """ "Wish all unread": every volume the reader has not read, is not on loan and not
    wished yet. Volumes without a VÖBB record are looked up in the background (at most
    BULK_DISCOVER_MAX per call; the next call adds the next ones)."""
    who = service.resolve_reader(body.reader)
    overview = await _discovery(request).series_overview(
        series=body.series.strip()[:120],
        author=body.author.strip()[:120],
        account=who,
        max_checks=0,
    )
    marks = series_marks(overview, who, await readlog(service), await service.wishlist(who))
    picks = [json.loads(p) for p in wish_all(overview, marks)["picks"]]
    picks = [
        {k: str(p.get(k) or "") for k in ("id", "isbn", "title", "author", "series", "no")}
        for p in picks
    ]
    have = {e.item_id for e in await service.wishlist(who)}
    added, skipped, capped = await add_wishes(service, who, picks, "book", have)
    if pending := [e for e in added if e.pending]:
        runner.run(_resolve_in_turn(_discovery(request), pending), name="resolve-wishes")
    return WishAddedOut(added=len(added), skipped=skipped, capped=capped)


async def _follow_of(request: Request, reader: str, series: str) -> FollowOut | None:
    key = sub_series_key(series)
    rows = (
        await _discovery(request).series_follow.store.series_follows(reader, key=key) if key else []
    )
    return _follow_out(SeriesFollow.from_row(rows[0])) if rows else None


def _follow_out(follow: Any) -> FollowOut:
    data = asdict(follow) if is_dataclass(follow) else dict(follow)
    return FollowOut(**{k: data[k] for k in FollowOut.model_fields if k in data})


def _followed_out(overview: Any, detail: bool = False) -> FollowedSeriesOut:
    data = to_jsonable_python(overview.as_dict(detail=detail))
    return FollowedSeriesOut(
        series=data["series"],
        follow=_follow_out(overview.follow),
        next_volume=_volume_out(data["next_volume"]) if data["next_volume"] else None,
        status=data["status"],
        suggest_in_order=data["suggest_in_order"],
        as_of=data["as_of"],
        warning=data.get("warning") or "",
        volumes=[_volume_out(v) for v in data.get("volumes", [])],
    )


def _volume_out(v: dict[str, Any]) -> FollowedVolumeOut:
    return FollowedVolumeOut(**{k: v.get(k) for k in FollowedVolumeOut.model_fields})


@router.get("/series/followed", response_model=FollowedOut)
async def followed_series(
    request: Request, user: User, service: Service, reader: str = ""
) -> FollowedOut:
    """The series a reader follows, each with its next volume (cached data and a bounded
    number of catalogue reads)."""
    who = service.resolve_reader(reader)
    overviews = await _discovery(request).series_follow.list_followed_series(who)
    return FollowedOut(reader=who, series=[_followed_out(o) for o in overviews])


@router.get("/series/followed/{key}", response_model=FollowedSeriesOut)
async def followed_series_detail(
    request: Request, user: User, service: Service, key: str, reader: str = ""
) -> FollowedSeriesOut:
    """One followed series with every volume's in-order state (read / next / after N)."""
    who = service.resolve_reader(reader)
    overview = await _discovery(request).series_follow.followed_series_overview(who, key)
    return _followed_out(overview, detail=True)


@router.post("/series/follow", response_model=FollowOut, dependencies=[CSRF])
async def follow_series(
    request: Request, user: User, service: Service, body: FollowIn
) -> FollowOut:
    """Follow a series, or change its settings (in order, watch ahead, notifications)."""
    data = body.model_dump()
    reader = service.resolve_reader(data.pop("reader"))
    follow = await _discovery(request).series_follow.follow_series(reader=reader, **data)
    return _follow_out(follow)


@router.post("/series/unfollow", dependencies=[CSRF])
async def unfollow_series(
    request: Request, user: User, service: Service, body: UnfollowIn
) -> dict[str, bool]:
    reader = service.resolve_reader(body.reader)
    return {"removed": await _discovery(request).series_follow.unfollow_series(reader, body.key)}
