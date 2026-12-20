"""SPA API of read marks and "who read it?" (docs/SPA_API.md "Reading and read marks"):
the Reading page and every ✓ Read in the app - Loans, Search, item, book, Discover and the
ticked results of Search / Discover - write through these routes, so a mark shows the same
everywhere. The JSON side of /web/reading, /web/read, /web/read/date and /web/returned.

Local data only: no VÖBB request. Readers are named by id; cards by their configured name
and display name, never by number or password (hard rule 8).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .i18n import gettext as _
from .readlog import borrowed_before, mark_key
from .service import VoebbService
from .spa_api import CSRF, PREFIX, Service, User
from .spa_api_household import _reader
from .viewmodels import history
from .web import _me, _read_sort, parse_read_on, read_on_text, use_language

router = APIRouter(prefix=PREFIX, tags=["spa"], dependencies=[Depends(use_language)])

# ------------------------------------------------------------------ models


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
    readers: list[str] = Field(description="The card's readers: asked first, one button each")


class MarkOut(BaseModel):
    key: str
    title: str
    author: str
    isbn: str
    item_id: str
    marked_at: float | None
    marked_by: str
    read_on: str = Field(description="YYYY-MM-DD, YYYY-MM, YYYY or ''")
    read_on_text: str = Field(description="'12 Mar 2026' / 'Mar 2026' / '2026' ('' = no date)")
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


class ReadBookIn(BaseModel):
    """A book to mark: the catalogue record, the ISBN or the title (author optional)."""

    item_id: str = ""
    isbn: str = ""
    title: str = ""
    author: str = ""


class ReadMarkIn(ReadBookIn):
    reader: str = Field("", description="Reader id or name; '' = the default reader")


class ReadMarkOut(BaseModel):
    reader: str
    key: str = Field(description="The mark's key (unmark / date it with this)")
    added: bool = Field(description="False if the reader had marked it already")


class ReadMarksIn(BaseModel):
    reader: str = ""
    books: list[ReadBookIn] = Field(max_length=200)


class ReadMarksOut(BaseModel):
    marked: int = Field(description="Newly marked (books without id, ISBN or title are skipped)")


class ReadKeyIn(BaseModel):
    reader: str = ""
    key: str


class UnmarkOut(BaseModel):
    removed: bool


class ReadDateIn(ReadKeyIn):
    read_on: str = Field("", description="YYYY-MM-DD, YYYY-MM, YYYY, 12.3.2026; '' clears")


class ReturnedIn(BaseModel):
    card: str
    key: str = Field(description="The returned loan's key (PendingOut.key)")
    reader: str = Field("", description="Who read it; '' = nobody")


class ReturnedAnswerOut(BaseModel):
    reader: str = Field(description="'' = nobody read it")
    key: str = Field(description="Key of the reader's new read mark ('' = nobody)")


class SkippedOut(BaseModel):
    skipped: int


# ----------------------------------------------------------------- helpers


def _cover(isbn: str | None) -> str | None:
    return isbn or None


def _book(fields: Mapping[str, Any]) -> dict[str, str]:
    """The four fields a mark is stored with, trimmed like the web app's (web._mark_read)."""
    return {
        k: str(fields.get(k) or "").strip()[:300] for k in ("item_id", "isbn", "title", "author")
    }


async def mark_read(
    service: VoebbService, reader: str, marked_by: str, fields: Mapping[str, Any]
) -> tuple[str, bool]:
    """Marks a book (item_id / isbn / title / author of ``fields``) as read for ``reader``
    (an id): (the mark's key, newly added)."""
    book = _book(fields)
    key = mark_key(**book)
    return key, await service.store.read_mark(reader, key, marked_by=marked_by, **book)


def _mark_out(m: dict[str, Any]) -> MarkOut:
    read_on = m.get("read_on") or ""
    return MarkOut(
        key=m["key"],
        title=m.get("title") or "",
        author=m.get("author") or "",
        isbn=m.get("isbn") or "",
        item_id=m.get("item_id") or "",
        marked_at=m.get("marked_at"),
        marked_by=m.get("marked_by") or "",
        read_on=read_on,
        read_on_text=read_on_text(read_on) if read_on else "",
        cover=_cover(m.get("isbn")),
    )


async def pending_returned(service: VoebbService) -> list[PendingOut]:
    """Returned loans waiting for "who read it?" (games are left out by the store)."""
    return [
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
        for row in await service.store.returned_pending()
    ]


# ------------------------------------------------------------------ routes


@router.get("/reading", response_model=ReadingOut)
async def reading(request: Request, user: User, service: Service, reader: str = "") -> ReadingOut:
    """Returned loans waiting for "who read it?", what the reader read (with dates) and
    what went back from their cards. No VÖBB request."""
    shown = _reader(request, service, reader)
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
        pending=await pending_returned(service),
        marks=[_mark_out(m) for m in _read_sort(await service.store.read_marks(shown))],
        borrowed=borrowed,
        several_cards=len(cards) > 1,
    )


@router.post("/reading/mark", response_model=ReadMarkOut, dependencies=[CSRF])
async def reading_mark(
    request: Request, user: User, service: Service, body: ReadMarkIn
) -> ReadMarkOut:
    """✓ Read for a reader, by record, ISBN or title (422 without any of them)."""
    if not (body.item_id.strip() or body.isbn.strip() or body.title.strip()):
        raise ValueError(_("Give an ISBN or a title."))
    name = service.resolve_reader(body.reader)
    key, added = await mark_read(service, name, _me(request), body.model_dump())
    return ReadMarkOut(reader=name, key=key, added=added)


@router.post("/reading/mark-many", response_model=ReadMarksOut, dependencies=[CSRF])
async def reading_mark_many(
    request: Request, user: User, service: Service, body: ReadMarksIn
) -> ReadMarksOut:
    """Ticked results of Search / Discover marked as read (no cap: local only)."""
    name = service.resolve_reader(body.reader)
    marked = 0
    for b in body.books:
        if b.item_id.strip() or b.isbn.strip() or b.title.strip():
            marked += (await mark_read(service, name, _me(request), b.model_dump()))[1]
    return ReadMarksOut(marked=marked)


@router.post("/reading/unmark", response_model=UnmarkOut, dependencies=[CSRF])
async def reading_unmark(user: User, service: Service, body: ReadKeyIn) -> UnmarkOut:
    name = service.resolve_reader(body.reader)
    return UnmarkOut(removed=bool(await service.store.read_unmark(name, body.key)))


@router.post("/reading/date", response_model=MarkOut, dependencies=[CSRF])
async def reading_date(user: User, service: Service, body: ReadDateIn) -> MarkOut:
    """When a book was read (day, month or year; empty clears it), parsed like the web
    app's date field. 404 for an unknown mark, 422 with a translated message for what is
    not a date or lies in the future."""
    name = service.resolve_reader(body.reader)
    found = [m for m in await service.store.read_marks(name) if m["key"] == body.key]
    if not found:
        raise HTTPException(404, _("No such book found."))
    value = parse_read_on(body.read_on)
    await service.store.set_read_on(name, body.key, value)
    return _mark_out({**found[0], "read_on": value})


@router.post("/reading/returned", response_model=ReturnedAnswerOut, dependencies=[CSRF])
async def reading_returned(
    request: Request, user: User, service: Service, body: ReturnedIn
) -> ReturnedAnswerOut:
    """A returned loan: who read it (becomes their read mark), or nobody (``reader=''``)."""
    row = await service.store.history_row(body.card, body.key)
    if row is None:
        raise HTTPException(404, _("No such book found."))
    if not body.reader:
        await service.store.history_review(body.card, body.key, "skip")
        return ReturnedAnswerOut(reader="", key="")
    name = service.resolve_reader(body.reader)
    key, _added = await mark_read(service, name, _me(request), row)
    await service.store.history_review(body.card, body.key, "read")
    return ReturnedAnswerOut(reader=name, key=key)


@router.post("/reading/returned/skip-all", response_model=SkippedOut, dependencies=[CSRF])
async def reading_skip_all(user: User, service: Service) -> SkippedOut:
    """Nobody read any of the waiting returned loans."""
    rows = await service.store.returned_pending(limit=1000)
    for row in rows:
        await service.store.history_review(row["account"], row["key"], "skip")
    return SkippedOut(skipped=len(rows))
