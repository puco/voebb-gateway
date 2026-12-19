"""SPA API of the find area (docs/SPA_API.md): Search, item page, book page, Discover,
followed authors, read marks, bulk wishes. Included by ``spa_api.router`` (same prefix,
session auth, CSRF header on writes).

Same data and rules as the web pages (gateway.web: ``search``, ``item``, ``book``,
``discover``): the "At my libraries" search scoped per preferred branch (capped), cached
item pages only for the availability of search hits, at most ``BOOK_ITEM_CHECKS`` item
pages on the book page, Discover costs no VÖBB request (hard rule 10)."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from voebb import Format, TrafficLimited, VoebbError
from voebb.client import PAGE_SIZE
from voebb.parsers import split_platform

from .discovery import is_print
from .games import platform_label
from .i18n import gettext as _
from .i18n import translate_generated
from .pickup import BranchSplit, plan_pickup, split_available
from .places import short_name
from .readlog import ReadLog, is_game, mark_key
from .series import SERIES_MEDIA, first_author, parse_series_title
from .service import VoebbService
from .spa_api import CSRF, Runner, Service, User, WishAddedOut
from .viewmodels import BULK_DISCOVER_MAX, add_wishes, copy_rows, readlog
from .web import (
    BOOK_ITEM_CHECKS,
    BOOK_LANGUAGES,
    MAIN_FORMATS,
    _cached_splits,
    _discovery,
    _mark_read,
    _me,
    _more_cost,
    _page_of,
    _places,
    _resolve_in_turn,
    _resolve_soon,
    _shelf_search,
    parse_read_on,
    read_on_text,
)

log = logging.getLogger(__name__)

router = APIRouter()

# ------------------------------------------------------------------ models


class BranchOut(BaseModel):
    name: str = Field(description="VÖBB's branch name")
    short: str = Field(description="'Wasserturm'")
    mine: bool = Field(description="One of the reader's libraries (★)")
    km: float | None = Field(description="Distance from home (None = unknown)")


class WhereOut(BaseModel):
    """Where a title is on the shelf (pickup.BranchSplit): the reader's libraries first,
    the rest nearest first. ``known`` is false when the reader has no libraries set."""

    mine: list[BranchOut]
    other: list[BranchOut]
    known: bool
    any: bool


class FindReadOut(BaseModel):
    reader: str = Field(description="Reader id (marks) or card (loans)")
    name: str = Field(description="Display name")
    kind: Literal["now", "borrowed", "marked"]
    when: float | None = Field(description="Returned (borrowed) / marked at; None = now")
    exact: bool = Field(description="False: matched by title and author - other edition?")


class HitOut(BaseModel):
    item_id: str
    title: str = Field(description="Own title (a series volume without its series)")
    full_title: str = Field(description="VÖBB's title")
    author: str
    year: str
    media_type: str
    available: bool | None
    availability: str = Field(description="VÖBB's text in the list ('Verfügbar' ...)")
    isbn: str
    ean: str
    series: str = Field(description="Series from the title ('' = none)")
    number: int | None
    series_record: bool = Field(description="The record is a whole series: 'All volumes'")
    series_name: str = Field(description="Series page name for a series record")
    first_author: str
    platform: str = Field(description="Console, e.g. 'Nintendo Switch' ('' = not a game)")
    game: bool = Field(description="Games get no read marks")
    page: int = Field(description="Result page (22 hits each) the hit is on")
    where: WhereOut | None = Field(description="From a cached item page / scoped search")
    wished_by: list[str] = Field(description="Reader ids with this record on their wishlist")
    read: list[FindReadOut] = Field(description="Who had it / read it, strongest first")
    read_by: list[str] = Field(description="Reader ids who had it before (loan or mark)")
    marked: str = Field(description="Key of the reader's own read mark ('' = none)")


class ShelfOut(BaseModel):
    """'At my libraries': what the scoped searches checked."""

    checked: list[str] = Field(description="Branch scopes searched")
    skipped: list[str] = Field(description="Not searched (over the cap)")
    unknown: int = Field(description="Hits without availability in the list, left out")
    scanned: int = Field(description="Hits checked")
    more: bool


class FormatOut(BaseModel):
    key: str
    main: bool = Field(description="Shown as a chip; the rest go in 'More formats'")


class SearchOut(BaseModel):
    q: str
    format: str
    shelf: bool = Field(description="Only titles on the shelf at the reader's libraries")
    shelf_branches: list[str] = Field(description="The reader's libraries ([] = no chip)")
    pages: int
    results: list[HitOut]
    more: bool = Field(description="Another page of 22 may follow (pages + 1)")
    more_cost: int = Field(description="Worst-case VÖBB requests of 'Show more' (0 = cached)")
    max_pages: int
    as_of: datetime | None
    as_of_text: str = Field(description="'data as of … (cache, 3 min old)', translated")
    shelf_info: ShelfOut | None
    formats: list[FormatOut]


class ItemCopyOut(BaseModel):
    branch: str
    short: str
    shelf_mark: str
    location: str
    kind: Literal["ok", "magazin", "lent", "off"]
    text: str = Field(description="'available', 'lent until 12.01.' ... (translated)")
    order_info: str
    mine: bool = Field(description="One of the reader's libraries")
    km: float | None
    hours: str = Field(description="'Open until 19:00' ('' = unknown)")


class OptionOut(BaseModel):
    """One way to get the title (pickup.PickupOption)."""

    kind: Literal["walk_in", "hold", "order_to_branch", "reserve", "home_delivery"]
    pickup_branch: str = Field(description="'' = home delivery")
    source_branch: str
    fee: float
    available_now: bool
    expected: str = Field(description="Translated")
    note: str = Field(description="Translated")
    needs_order: bool


class ItemOut(BaseModel):
    item_id: str
    title: str
    full_title: str
    author: str
    first_author: str
    year: str
    media_type: str
    isbn: str
    url: str
    series: str = Field(description="Series from the record's title ('' = none)")
    number: int | None
    series_record: bool
    series_name: str
    platform: str
    game: bool
    copies: list[ItemCopyOut] = Field(description="Every copy; the reader's libraries first")
    libraries: int = Field(description="Libraries with a copy")
    where: WhereOut
    preferred: list[str] = Field(description="The reader's libraries")
    magazin: str = Field(description="Branch of a free Magazin copy to order ('' = none)")
    visit_branch: str = Field(description="'Plan a visit': nearest library with it on the shelf")
    card: str = Field(description="The card the ways to get it are planned for")
    options: list[OptionOut]
    wished_by: list[str]
    read: list[FindReadOut]
    marked: str
    marked_on: str = Field(description="When the reader read it (YYYY[-MM[-DD]], '' = unknown)")
    as_of: datetime | None
    as_of_text: str


class BookMetaOut(BaseModel):
    title: str
    subtitle: str
    authors: list[str]
    isbn: str
    year: int | None
    publisher: str
    page_count: int | None
    series: str
    series_number: str
    description: str
    subjects: list[str]


class VersionOut(BaseModel):
    """One VÖBB record of the work (book page)."""

    item_id: str
    title: str
    author: str
    year: str
    isbn: str
    media_type: str
    print: bool = Field(description="A printed edition (else CD, eBook, DVD ...)")
    this: bool = Field(description="The edition the page is about (same ISBN)")
    available: bool | None
    availability: str
    where: WhereOut | None = Field(description="From the item page (at most 2 are opened)")
    wished_by: list[str]


class BookOut(BaseModel):
    book: BookMetaOut
    checked: bool = Field(description="VÖBB was asked")
    note: str = Field(description="Why not / VÖBB's warning (translated)")
    status: Literal["not_checked", "not_found", "mine", "other", "now", "none", "catalogue"]
    where_mine: list[str] = Field(description="The reader's libraries with it on the shelf")
    versions: list[VersionOut] = Field(description="Printed books first, then other formats")
    as_of_text: str
    following: bool = Field(description="The reader follows the first author")
    wished_by: list[str] = Field(description="Readers with a wish for this book")
    read: list[FindReadOut]
    marked: str
    marked_on: str


class BookCardOut(BaseModel):
    title: str
    subtitle: str
    authors: list[str]
    year: int | None
    isbn: str
    series: str
    series_number: str
    wished_by: list[str]
    read: list[FindReadOut]
    marked: str


class FollowerOut(BaseModel):
    id: str
    name: str


class FollowedAuthorOut(BaseModel):
    name: str
    readers: list[FollowerOut]


class DiscoverOut(BaseModel):
    q: str
    author: str
    subject: str
    similar: str
    language: str
    languages: dict[str, str] = Field(description="Language filter: ISO 639-2 -> name")
    results: list[BookCardOut] | None = Field(description="None = nothing asked yet")
    follows: list[FollowedAuthorOut]
    bulk_max: int = Field(description="At most this many books at once to the wishlist")


class AuthorIn(BaseModel):
    reader: str = ""
    name: str


class BookWishIn(BaseModel):
    reader: str = ""
    isbn: str = ""
    title: str = ""
    author: str = ""
    series: str = ""
    number: int | None = None


class FindReadIn(BaseModel):
    reader: str = ""
    item_id: str = ""
    isbn: str = ""
    title: str = ""
    author: str = ""
    undo: str = Field("", description="Key of the mark to take back")


class ReadMarkOut(BaseModel):
    marked: str = Field(description="The mark's key ('' after undo)")


class FindReadDateIn(BaseModel):
    reader: str = ""
    key: str
    read_on: str = Field("", description="YYYY-MM-DD, YYYY-MM or YYYY; '' clears it")


class ReadDateOut(BaseModel):
    key: str
    read_on: str
    text: str = Field(description="'read in March 2025' style, translated ('' = no date)")


class FindPickIn(BaseModel):
    id: str = ""
    isbn: str = ""
    title: str = ""
    author: str = ""
    series: str = ""
    no: str = ""


class FindBulkIn(BaseModel):
    reader: str = ""
    kind: Literal["item", "book"] = "item"
    do: Literal["wish", "read"] = "wish"
    picks: list[FindPickIn] = Field(max_length=200)


class FindBulkOut(WishAddedOut):
    marked: int = Field(0, description="Marked as read (do=read)")


# ------------------------------------------------------------------ helpers


def _where(split: BranchSplit, km: Any) -> WhereOut:
    def out(names: tuple[str, ...] | list[str], mine: bool) -> list[BranchOut]:
        return [BranchOut(name=n, short=short_name(n), mine=mine, km=km(n)) for n in names]

    return WhereOut(
        mine=out(split.mine, True), other=out(split.other, False), known=split.known, any=split.any
    )


def _read(service: VoebbService, log_: ReadLog, media: str = "", **book: str) -> list[FindReadOut]:
    """Who had / read it; games only 'has it now' (they are played, not read)."""
    game = is_game(media)
    return [
        FindReadOut(
            reader=h.account,
            name=service.display_name(h.account),
            kind=h.kind,  # type: ignore[arg-type]
            when=h.when,
            exact=h.exact,
        )
        for h in log_.find(**book)
        if h.kind == "now" or not game
    ]


async def _marked_on(service: VoebbService, reader: str, key: str) -> str:
    if not key:
        return ""
    mark = next((m for m in await service.store.read_marks(reader) if m["key"] == key), None)
    return (mark or {}).get("read_on") or ""


def _platform(title: str) -> str:
    code = split_platform(title or "")[1]
    return platform_label(code) if code else ""


def _series_name(title: str) -> str:
    """Series page name of a whole-series record ('Woodwalkers : Roman / …')."""
    return title.split(" : ")[0].split(" / ")[0].strip()


async def _wished(service: VoebbService) -> dict[str, list[str]]:
    wished: dict[str, list[str]] = {}
    for e in await service.wishlist("all"):
        wished.setdefault(e.item_id, []).append(e.account)
    return wished


def _reader(service: VoebbService, reader: str) -> str:
    return reader if reader in service.readers_by_id else service.resolve_reader("")


# ------------------------------------------------------------------ search


def _hit(
    service: VoebbService,
    r: Any,
    split: BranchSplit | None,
    km: Any,
    wished: dict[str, list[str]],
    log_: ReadLog,
    who: str,
) -> HitOut:
    part = parse_series_title(r.title)
    book = {"item_id": r.item_id, "isbn": r.isbn, "title": r.title, "author": r.author}
    read = _read(service, log_, r.media_type, **book)
    game = is_game(r.media_type)
    return HitOut(
        item_id=r.item_id,
        title=part.title if part else r.title,
        full_title=r.title,
        author=r.author,
        year=r.year,
        media_type=r.media_type,
        available=r.available,
        availability=r.availability,
        isbn=r.isbn,
        ean=r.ean,
        series=part.series if part else "",
        number=part.number if part else None,
        series_record=bool(SERIES_MEDIA.search(r.media_type or "")),
        series_name=_series_name(r.title),
        first_author=first_author(r.author),
        platform=_platform(r.title),
        game=game,
        page=_page_of(r.position),
        where=_where(split, km) if split is not None else None,
        wished_by=wished.get(r.item_id, []),
        read=read,
        read_by=sorted({h.reader for h in read if h.kind != "now"}),
        marked="" if game else log_.marked(who, **book),
    )


@router.get("/search", response_model=SearchOut)
async def search(
    request: Request,
    user: User,
    service: Service,
    q: str = "",
    format: str = "",
    pages: Annotated[int, Query(ge=1, le=10)] = 1,
    shelf: bool = False,
    reader: str = "",
) -> SearchOut:
    """Catalogue search, ``pages`` result pages of 22 (each page cached on its own, ~2
    requests per new page). ``shelf``: only titles on the shelf at the reader's libraries
    (the search runs scoped per library, at most ``search_shelf_branches``). Availability
    per library only from cached item pages (no request). 503 when traffic is limited."""
    q = " ".join(q.split())[:200]
    who = _reader(service, reader)
    shelf_branches = service.reader_branches(who)
    shelf = shelf and bool(shelf_branches)
    pages = service._search_pages(pages)
    key = format.lower() if format.upper() in Format.__members__ else ""
    base: dict[str, Any] = {
        "q": q,
        "format": key,
        "shelf": shelf,
        "shelf_branches": shelf_branches,
        "pages": pages,
        "max_pages": service.settings.search_max_pages,
        "formats": [
            FormatOut(key=f.name.lower(), main=f.name.lower() in MAIN_FORMATS) for f in Format
        ],
    }
    if len(q) < 2:
        return SearchOut(
            **base,
            results=[],
            more=False,
            more_cost=0,
            as_of=None,
            as_of_text="",
            shelf_info=None,
        )
    fmts = [Format[key.upper()]] if key else []
    splits: dict[str, BranchSplit] = {}
    shelf_info = None
    scopes: list[str] = []
    as_of = None
    if shelf:
        info = await _shelf_search(request, service, who, q, fmts, pages)
        results, more, splits = info["results"], info["more"], info["splits"]
        scopes = info["checked"]
        as_of_text = translate_generated(info["as_of"] or "")
        shelf_info = ShelfOut(
            checked=info["checked"],
            skipped=info["skipped"],
            unknown=info["unknown"],
            scanned=info["scanned"],
            more=info["more"],
        )
    else:
        fetched = await service.search(q, fmts, limit=PAGE_SIZE * pages, pages=pages)
        results = fetched.data
        more = len(results) >= PAGE_SIZE * pages
        as_of, as_of_text = fetched.fetched_at, translate_generated(fetched.describe())
    more = more and pages < service.settings.search_max_pages
    more_cost = await _more_cost(service, q, fmts, pages, scopes) if more else 0
    km = _places(request).km
    splits = {**await _cached_splits(service, results, who, km), **splits}
    wished = await _wished(service)
    log_ = await readlog(service)
    return SearchOut(
        **base,
        results=[_hit(service, r, splits.get(r.item_id), km, wished, log_, who) for r in results],
        more=more,
        more_cost=more_cost,
        as_of=as_of,
        as_of_text=as_of_text,
        shelf_info=shelf_info,
    )


# -------------------------------------------------------------------- item


@router.get("/item/{item_id}", response_model=ItemOut)
async def item(
    request: Request,
    user: User,
    service: Service,
    item_id: str,
    reader: str = "",
    card: str = "",
) -> ItemOut:
    """A title with every copy (the reader's libraries first, distance, opening hours),
    where it is on the shelf, the ways to get it (for ``card``, default the reader's),
    who wishes for it and who read it before. 2 requests when not cached; a stale page
    answers at once and is read again in the background (``invalidate`` item:<id>)."""
    who = _reader(service, reader)
    card = service.resolve(card or service.reader_card(who))
    fetched = await service.item(item_id.strip(), swr=True)
    detail = fetched.data
    preferred = service.reader_branches(who)
    places = _places(request)
    split = split_available(detail.available_branches, preferred, places.km)
    rows = copy_rows(detail, preferred, places, True)
    options = plan_pickup(
        detail,
        service.settings.branches_for(card),
        service.fees,
        allow_home_delivery=service.settings.allow_home_delivery,
    )
    magazin = service.magazin_copy(detail)
    part = parse_series_title(detail.title)
    book = {
        "item_id": detail.item_id,
        "isbn": detail.isbn or "",
        "title": detail.title,
        "author": detail.author,
    }
    log_ = await readlog(service)
    game = is_game(detail.media_type)
    marked = "" if game else log_.marked(who, **book)
    return ItemOut(
        item_id=detail.item_id,
        title=part.title if part else detail.title,
        full_title=detail.title,
        author=detail.author,
        first_author=first_author(detail.author),
        year=detail.year,
        media_type=detail.media_type,
        isbn=detail.isbn or "",
        url=detail.url,
        series=part.series if part else "",
        number=part.number if part else None,
        series_record=bool(SERIES_MEDIA.search(detail.media_type or "")),
        series_name=_series_name(detail.title),
        platform=_platform(detail.title),
        game=game,
        copies=[
            ItemCopyOut(
                branch=r["c"].branch,
                short=short_name(r["c"].branch),
                shelf_mark=r["c"].shelf_mark,
                location=r["c"].location,
                kind=r["kind"],
                text=r["text"],
                order_info=r["c"].order_info or "",
                mine=r["mine"],
                km=r["km"],
                hours=r["hours"],
            )
            for r in rows
        ],
        libraries=len({c.branch for c in detail.copies}),
        where=_where(split, places.km),
        preferred=preferred,
        magazin=magazin.branch if magazin else "",
        visit_branch=(split.mine or split.other or ("",))[0],
        card=card,
        options=[
            OptionOut(
                kind=o.kind,
                pickup_branch=o.pickup_branch,
                source_branch=o.source_branch,
                fee=o.fee,
                available_now=o.available_now,
                expected=translate_generated(o.expected),
                note=translate_generated(o.note),
                needs_order=o.needs_order,
            )
            for o in options
        ],
        wished_by=sorted(
            {e.account for e in await service.wishlist("all") if e.item_id == detail.item_id}
        ),
        read=_read(service, log_, detail.media_type, **book),
        marked=marked,
        marked_on=await _marked_on(service, who, marked),
        as_of=fetched.fetched_at,
        as_of_text=translate_generated(fetched.describe()),
    )


# -------------------------------------------------------------------- book


def _book_status(found: Any, splits: list[BranchSplit]) -> str:
    v = found.voebb
    if not v.checked:
        return "not_checked"
    if not v.matches:
        return "not_found"
    if any(s.mine for s in splits):
        return "mine"
    if any(s.known for s in splits) and any(s.any for s in splits):
        return "other"
    if v.available_now:
        return "now"
    return "none" if v.available_now is False else "catalogue"


@router.get("/book", response_model=BookOut)
async def book(
    request: Request,
    user: User,
    service: Service,
    isbn: str = "",
    title: str = "",
    author: str = "",
    refresh: bool = False,
    reader: str = "",
) -> BookOut:
    """One book: metadata (free) + whether VÖBB has it: one catalogue search (~3 requests,
    cached 1 h) and the item pages of at most ``BOOK_ITEM_CHECKS`` available matches (2
    requests each, cached) for where they stand. 422 without ISBN or title."""
    if not (isbn.strip() or title.strip()):
        raise ValueError(_("Give an ISBN or a title."))
    discovery = _discovery(request)
    found = await discovery.find_in_voebb(
        isbn=isbn.strip()[:20], title=title[:200], author=author[:200], refresh=refresh
    )
    if found is None:
        raise ValueError(_("No such book found."))
    who = _reader(service, reader)
    preferred = service.reader_branches(who)
    km = _places(request).km
    where: dict[str, BranchSplit] = {}
    for match in [m for m in found.voebb.matches if m.available and m.item_id][:BOOK_ITEM_CHECKS]:
        try:
            page = (await service.item(match.item_id)).data  # 2 requests, cached 30 min
        except (TrafficLimited, VoebbError) as err:
            log.info("book page: item %s not opened: %s", match.item_id, err)
            break
        where[match.item_id] = split_available(page.available_branches, preferred, km)
    b = found.book
    first = b.authors[0] if b.authors else ""
    wished = await _wished(service)
    versions = sorted(found.voebb.matches, key=lambda m: (not is_print(m), m.media_type.casefold()))
    placeholder = {
        f"find:{b.isbn}" if b.isbn else "",
        "find:" + " ".join(f"{b.title}|{first}".casefold().split())[:200],
    }
    own = {m.item_id for m in versions if is_print(m)} | placeholder
    log_ = await readlog(service)
    bk = {"isbn": b.isbn, "title": b.title, "author": first}
    marked = log_.marked(who, **bk)
    mine = [x for s in where.values() for x in s.mine]
    return BookOut(
        book=BookMetaOut(
            title=b.title,
            subtitle=b.subtitle,
            authors=list(b.authors),
            isbn=b.isbn,
            year=b.year,
            publisher=b.publisher,
            page_count=b.page_count,
            series=b.series,
            series_number=b.series_number,
            description=b.description[:700],
            subjects=list(b.subjects[:8]),
        ),
        checked=found.voebb.checked,
        note=translate_generated(found.voebb.note),
        status=_book_status(found, list(where.values())),  # type: ignore[arg-type]
        where_mine=list(dict.fromkeys(mine)),
        versions=[
            VersionOut(
                item_id=m.item_id,
                title=m.title,
                author=m.author,
                year=m.year,
                isbn=m.isbn,
                media_type=m.media_type,
                print=is_print(m),
                this=bool(m.isbn) and m.isbn == b.isbn,
                available=m.available,
                availability=m.availability,
                where=_where(where[m.item_id], km) if m.item_id in where else None,
                wished_by=wished.get(m.item_id, []),
            )
            for m in versions
        ],
        as_of_text=translate_generated(found.voebb.as_of),
        following=first in {a["name"] for a in await discovery.followed(who)},
        wished_by=sorted({r for k in own if k for r in wished.get(k, [])}),
        read=_read(service, log_, **bk),
        marked=marked,
        marked_on=await _marked_on(service, who, marked),
    )


# ---------------------------------------------------------------- discover


@router.get("/discover", response_model=DiscoverOut)
async def discover(
    request: Request,
    user: User,
    service: Service,
    q: str = "",
    author: str = "",
    subject: str = "",
    similar: str = "",
    language: str = "",
    reader: str = "",
) -> DiscoverOut:
    """Book search in DNB / Open Library - no VÖBB request (``similar``: books like this
    ISBN, the book page's "More like this"). Plus the followed authors of everyone."""
    q, author, subject, similar = (" ".join(v.split())[:200] for v in (q, author, subject, similar))
    language = language if language in BOOK_LANGUAGES else ""
    discovery = _discovery(request)
    books = None
    if similar:
        books = [
            d.book
            for d in await discovery.discover(
                similar_to_isbn=similar, limit=12, check_voebb=False, language=language
            )
        ]
    elif q or author or subject:
        books = await discovery.search_books(
            query=q, author=author, subject=subject, language=language, limit=20
        )
    follows: dict[str, list[FollowerOut]] = {}
    for r in service.readers:
        for a in await discovery.followed(r.id):
            follows.setdefault(a["name"], []).append(FollowerOut(id=r.id, name=r.name))
    results = None
    if books is not None:
        who = _reader(service, reader)
        wished = await _wished(service)
        log_ = await readlog(service)
        results = []
        for b in books:
            first = b.authors[0] if b.authors else ""
            bk = {"isbn": b.isbn, "title": b.title, "author": first}
            keys = {
                f"find:{b.isbn}" if b.isbn else "",
                "find:" + " ".join(f"{b.title}|{first}".casefold().split())[:200],
            }
            results.append(
                BookCardOut(
                    title=b.title,
                    subtitle=b.subtitle,
                    authors=list(b.authors),
                    year=b.year,
                    isbn=b.isbn,
                    series=b.series,
                    series_number=b.series_number,
                    wished_by=sorted({r for k in keys if k for r in wished.get(k, [])}),
                    read=_read(service, log_, **bk),
                    marked=log_.marked(who, **bk),
                )
            )
    return DiscoverOut(
        q=q,
        author=author,
        subject=subject,
        similar=similar,
        language=language,
        languages=BOOK_LANGUAGES,
        results=results,
        follows=[FollowedAuthorOut(name=n, readers=r) for n, r in follows.items()],
        bulk_max=BULK_DISCOVER_MAX,
    )


@router.post("/authors", response_model=FollowedAuthorOut, dependencies=[CSRF])
async def author_follow(request: Request, user: User, service: Service, body: AuthorIn):
    """Follow an author: new titles are looked up weekly and announced (poller)."""
    name = " ".join(body.name.split())[:120]
    if not name:
        raise ValueError(_("Give an author's name."))
    reader = service.resolve_reader(body.reader)
    await _discovery(request).follow(name, reader)
    return FollowedAuthorOut(
        name=name, readers=[FollowerOut(id=reader, name=service.display_name(reader))]
    )


@router.post("/authors/remove", dependencies=[CSRF])
async def author_unfollow(
    request: Request, user: User, service: Service, body: AuthorIn
) -> dict[str, bool]:
    reader = service.resolve_reader(body.reader)
    return {"removed": await _discovery(request).unfollow(body.name, reader)}


@router.post("/book/wish", response_model=WishAddedOut, dependencies=[CSRF])
async def book_wish(
    request: Request, user: User, service: Service, runner: Runner, body: BookWishIn
) -> WishAddedOut:
    """Wish for a book from Discover / the book page without asking VÖBB first: a
    placeholder, looked up in the background right away (one catalogue search, background
    budget) - or later by the poller if VÖBB does not have it yet."""
    if not (body.isbn.strip() or body.title.strip()):
        raise ValueError(_("Give an ISBN or a title."))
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
    if added:
        runner.run(_resolve_soon(_discovery(request), added[0]), name="resolve-wish")
    return WishAddedOut(added=len(added), skipped=skipped, capped=capped)


@router.post("/find/bulk", response_model=FindBulkOut, dependencies=[CSRF])
async def bulk(
    request: Request, user: User, service: Service, runner: Runner, body: FindBulkIn
) -> FindBulkOut:
    """Ticked results of Search (``kind=item``: catalogue ids, no request) or Discover
    (``kind=book``: placeholders, looked up one by one in the background, at most
    ``bulk_max``) onto the wishlist, or (``do=read``) marked as read (local only)."""
    name = service.resolve_reader(body.reader)
    picks = [p.model_dump() for p in body.picks]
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
        return FindBulkOut(added=0, skipped=0, capped=0, marked=marked)
    have = {e.item_id for e in await service.wishlist(name)}
    added, skipped, capped = await add_wishes(service, name, picks, body.kind, have)
    if pending := [e for e in added if e.pending]:
        runner.run(_resolve_in_turn(_discovery(request), pending), name="resolve-wishes")
    return FindBulkOut(added=len(added), skipped=skipped, capped=capped)


# ------------------------------------------------------------- read marks


@router.post("/read", response_model=ReadMarkOut, dependencies=[CSRF])
async def read_mark(
    request: Request, user: User, service: Service, body: FindReadIn
) -> ReadMarkOut:
    """✓ Read for a reader (Search, item, book, Discover), or ``undo`` a mark. Local only."""
    name = service.resolve_reader(body.reader)
    if body.undo:
        await service.store.read_unmark(name, body.undo)
        return ReadMarkOut(marked="")
    book = {"item_id": body.item_id, "isbn": body.isbn, "title": body.title, "author": body.author}
    if not (body.item_id or body.isbn or body.title):
        raise ValueError(_("Give an ISBN or a title."))
    await _mark_read(service, name, _me(request), **book)
    return ReadMarkOut(marked=mark_key(**{k: v.strip()[:300] for k, v in book.items()}))


@router.post("/read/date", response_model=ReadDateOut, dependencies=[CSRF])
async def read_date(user: User, service: Service, body: FindReadDateIn) -> ReadDateOut:
    """When a marked book was read (day, month or year; '' clears it). 422 with the
    reason for a date that is not one or lies in the future."""
    name = service.resolve_reader(body.reader)
    if not any(m["key"] == body.key for m in await service.store.read_marks(name)):
        raise ValueError(_("No such book found."))
    value = parse_read_on(body.read_on)
    await service.store.set_read_on(name, body.key, value)
    return ReadDateOut(key=body.key, read_on=value, text=read_on_text(value) if value else "")
