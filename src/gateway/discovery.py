"""Book discovery: open metadata first, VÖBB only for "can I get it?".

* Metadata (DNB / Open Library / Google Books) is cached for ``ttl_metadata`` (30 days)
  and never touches the VÖBB budget.
* VÖBB checks are ONE title search per work (all editions matched locally via ISBN from
  the result list's cover URLs), capped at ``discovery_voebb_checks`` per call, and go
  through VoebbService (cache + throttle).
* Followed authors: weekly DNB/Open Library query for recent titles; new ones are
  checked against VÖBB (capped) and announced via the notifier. The first check of an
  author only seeds the known list (no flood of "new" alerts).
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from typing import Any

from pydantic import TypeAdapter

from books import BookInfo, BookLookup, ProviderError, normalize, normalize_title, surname
from voebb import SearchResult, TrafficLimited, VoebbError

from .config import Settings
from .pickup import is_preferred
from .series import (
    NOT_PRINT,
    Volume,
    group_volumes,
    in_series,
    linked_series_book,
    loan_matches,
    parse_series_title,
    sort_volumes,
)
from .service import ITEM, Fetched, VoebbService
from .store import WishlistEntry

log = logging.getLogger(__name__)

BOOK = TypeAdapter(BookInfo | None)
BOOKS = TypeAdapter(list[BookInfo])
NEGATIVE_TTL = 24 * 3600  # "no metadata found" is cached for a day only


@dataclass
class VoebbAvailability:
    checked: bool
    matches: list[SearchResult] = field(default_factory=list)
    as_of: str = ""
    note: str = ""

    @property
    def in_catalogue(self) -> bool | None:
        return bool(self.matches) if self.checked else None

    @property
    def available_now(self) -> bool | None:
        if not self.checked:
            return None
        if any(m.available for m in self.matches):
            return True
        return None if any(m.available is None for m in self.matches) else False


@dataclass
class Discovered:
    book: BookInfo
    voebb: VoebbAvailability


def match_results(book: BookInfo, results: list[SearchResult]) -> list[SearchResult]:
    """VÖBB hits that are the same work: ISBN overlap, else title + author surname."""
    isbns = set(book.isbns) | ({book.isbn} if book.isbn else set())
    want_title = normalize_title(book.title)
    want_author = surname(book.authors[0]) if book.authors else ""
    matched = []
    for result in results:
        if result.isbn and result.isbn in isbns:
            matched.append(result)
            continue
        # VÖBB titles often carry the author first ("Franz Kafka, Die Verwandlung"),
        # so look for the normalised title as a whole-word phrase anywhere.
        same_title = bool(want_title) and f" {want_title} " in f" {normalize_title(result.title)} "
        author_ok = not want_author or want_author in f"{result.author} {result.title}".casefold()
        if same_title and author_ok:
            matched.append(result)
    # exact ISBN hits first, then available ones
    return sorted(matched, key=lambda r: (r.isbn not in isbns, r.available is not True))


def is_print(result: SearchResult) -> bool:
    """A printed edition (not an audiobook CD, eBook, film ...) by media type and title."""
    return not NOT_PRINT.search(f"{result.media_type} {result.title}")


def rank_matches(
    matches: list[SearchResult], isbns: set[str] | None = None, edition: str = ""
) -> list[SearchResult]:
    """Best record first: the exact edition asked for (a scanned ISBN), then printed books,
    then the work's ISBNs, then what is on the shelf. A household reading books wants the
    book: a free audiobook CD must not beat a lent printed copy (it did for Woodwalkers)."""
    isbns = isbns or set()
    return sorted(
        matches,
        key=lambda m: (
            bool(edition) and m.isbn != edition,
            not is_print(m),
            m.isbn not in isbns,
            m.available is not True,
        ),
    )


def editions_of(matches: list[SearchResult]) -> list[dict[str, Any]]:
    """VÖBB's versions of one work for the UI: printed first, then by media type."""
    seen: set[str] = set()
    out = []
    for m in sorted(matches, key=lambda m: (not is_print(m), m.media_type.casefold())):
        if not m.item_id or m.item_id in seen:
            continue
        seen.add(m.item_id)
        out.append(
            {
                "item_id": m.item_id,
                "title": m.title,
                "media_type": m.media_type,
                "print": is_print(m),
                "available": m.available,
                "availability": m.availability,
                "year": m.year,
            }
        )
    return out


def _editions_key(item_id: str) -> str:
    return f"meta:editions:{item_id}"


@dataclass
class SeriesOverview:
    series: str
    account: str
    preferred: list[str]
    volumes: list[Volume]
    checked: int  # volumes looked up in VÖBB this call
    cap: int


def _int(value: Any) -> int | None:
    try:
        return int(str(value).strip().split(".")[0]) if value not in (None, "") else None
    except ValueError:
        return None


class DiscoveryService:
    def __init__(self, settings: Settings, voebb: VoebbService, lookup: BookLookup) -> None:
        self.settings = settings
        self.voebb = voebb
        self.lookup = lookup
        self.store = voebb.store

    async def aclose(self) -> None:
        await self.lookup.aclose()

    @cached_property
    def series_follow(self):
        from .series_follow import SeriesFollowService

        return SeriesFollowService(self)

    # ----------------------------------------------------------------- metadata

    async def book_info(
        self, *, isbn: str = "", title: str = "", author: str = ""
    ) -> BookInfo | None:
        if isbn:
            norm = normalize(isbn)
            if norm is None:
                raise ValueError(f"not a valid ISBN: {isbn!r}")
            key = f"meta:isbn:{norm}"
            if (entry := await self.store.cache_get(key)) and entry.fresh:
                return BOOK.validate_python(entry.value)
            book = await self.lookup.by_isbn(norm)  # ProviderError (outage) is never cached
            ttl = self.settings.ttl_metadata if book else NEGATIVE_TTL
            await self.store.cache_put(key, book, ttl)
            return book
        books = await self.search_books(title=title, author=author, limit=1)
        return books[0] if books else None

    async def search_books(self, *, cache_only: bool = False, **criteria: Any) -> list[BookInfo]:
        limit = criteria.pop("limit", 10)
        depth = max(limit, 10)
        normalized = {k: str(v).casefold() for k, v in criteria.items() if v}
        key = f"meta:search2:{depth}:" + json.dumps(normalized, sort_keys=True)  # 2: ranked
        if (entry := await self.store.cache_get(key)) and (entry.fresh or cache_only):
            return BOOKS.validate_python(entry.value)[:limit]
        if cache_only:
            return []
        books = await self.lookup.search(**criteria, limit=depth)
        await self.store.cache_put(
            key, books, self.settings.ttl_metadata if books else NEGATIVE_TTL
        )
        return books[:limit]

    # ---------------------------------------------------------------- VÖBB side

    async def availability(
        self, book: BookInfo, *, refresh: bool = False, edition: str = ""
    ) -> VoebbAvailability:
        """One VÖBB title search for the whole work; editions matched locally.

        ``edition``: an ISBN the user holds (scanned). If the title search does not show
        that exact edition (page 1 only, or VÖBB titles it differently), one ISBN search
        follows - VÖBB returns exactly that edition's records for it (~3 more requests)."""
        author = surname(book.authors[0]) if book.authors else ""
        query = f"{book.title} {author}".strip()
        try:
            fetched: Fetched[list[SearchResult]] = await self.voebb.search(
                query, limit=20, refresh=refresh
            )
            matches = match_results(book, fetched.data)
            if edition and query != edition and not any(m.isbn == edition for m in matches):
                exact = await self.voebb.search(edition, limit=20, refresh=refresh)
                known = {m.item_id for m in matches}
                matches = [
                    r for r in exact.data if r.item_id not in known and (r.isbn in ("", edition))
                ] + matches
        except TrafficLimited as err:
            return VoebbAvailability(checked=False, note=f"VÖBB not checked: {err}")
        except VoebbError as err:
            return VoebbAvailability(checked=False, note=f"VÖBB lookup failed: {err}")
        return VoebbAvailability(
            checked=True,
            matches=matches,
            as_of=fetched.describe(),
            note=fetched.warning or "",
        )

    async def find_in_voebb(
        self, *, isbn: str = "", title: str = "", author: str = "", refresh: bool = False
    ) -> Discovered | None:
        try:
            book = await self.book_info(isbn=isbn, title=title, author=author)
        except ProviderError as err:
            log.info("metadata unavailable, searching VÖBB directly: %s", err)
            book = None
        if book is None and (title or isbn):
            # Unknown to metadata providers - still try VÖBB with what we have.
            book = BookInfo(
                title=title or isbn,
                authors=(author,) if author else (),
                isbn=normalize(isbn) or "",
                isbns=(normalize(isbn),) if normalize(isbn) else (),
            )
        if book is None:
            return None
        edition = normalize(isbn) or ""
        return Discovered(book, await self.availability(book, refresh=refresh, edition=edition))

    async def discover(
        self,
        *,
        query: str = "",
        author: str = "",
        subject: str = "",
        similar_to_isbn: str = "",
        limit: int = 8,
        check_voebb: bool = True,
        language: str = "",
    ) -> list[Discovered]:
        """Metadata search (free) + VÖBB availability for the top N (budgeted)."""
        exclude: set[str] = set()
        if similar_to_isbn:
            seed = await self.book_info(isbn=similar_to_isbn)
            if seed is None or not seed.subjects:
                return []
            subject = subject or seed.subjects[0]
            exclude.add(seed.match_key)
        books = [
            b
            for b in await self.search_books(
                query=query, author=author, subject=subject, language=language, limit=limit + 2
            )
            if b.match_key not in exclude
        ][:limit]
        checks = self.settings.discovery_voebb_checks if check_voebb else 0
        out = []
        for index, book in enumerate(books):
            if index < checks:
                out.append(Discovered(book, await self.availability(book)))
            else:
                out.append(
                    Discovered(book, VoebbAvailability(False, note="not checked (budget cap)"))
                )
        return out

    # ---------------------------------------------------------------- wishlist

    async def resolve_wishlist(self, entry: WishlistEntry) -> WishlistEntry | None:
        """Find the VÖBB record for a wish added from metadata (one catalogue search),
        replace the pending entry with it and check its availability (one item page)."""
        if not entry.pending:
            return await self.voebb.wishlist_check(entry)
        store = self.store
        if not (entry.pending_isbn or entry.title.strip()):
            _, after = await store.wishlist_record_check(
                entry.account, entry.item_id, available=None, branches=[], error="invalid ISBN"
            )
            return after
        found = await self.find_in_voebb(
            isbn=entry.pending_isbn, title=entry.title, author=entry.author
        )
        if found is None or not found.voebb.checked:
            note = found.voebb.note if found else "VÖBB not checked"
            _, after = await store.wishlist_record_check(
                entry.account, entry.item_id, available=None, branches=[], error=note
            )
            return after
        if not found.voebb.matches:
            _, after = await store.wishlist_record_check(
                entry.account,
                entry.item_id,
                available=None,
                branches=[],
                error="not in the VÖBB catalogue yet",
            )
            return after
        isbns = set(found.book.isbns) | ({found.book.isbn} if found.book.isbn else set())
        ranked = rank_matches(found.voebb.matches, isbns, entry.pending_isbn)
        best = next((m for m in ranked if m.item_id), None)
        if best is None:
            _, after = await store.wishlist_record_check(
                entry.account,
                entry.item_id,
                available=None,
                branches=[],
                error="VÖBB did not supply a catalogue record ID",
            )
            return after
        await self.remember_editions(best.item_id, found.voebb.matches)
        part = parse_series_title(best.title)  # VÖBB knows the number when we did not
        real = await store.wishlist_add(
            entry.account,
            best.item_id,
            title=entry.title or best.title,
            author=entry.author or best.author,
            note=entry.note,
            branches=entry.branches,
            series=entry.series or (part.series if part else ""),
            series_number=entry.series_number if entry.series else (part.number if part else None),
            added_at=entry.added_at,  # keeps its place in the list
        )
        await store.wishlist_remove(entry.account, entry.item_id)
        await store.event(
            "wishlist_found", account=entry.account, item_id=best.item_id, title=real.title
        )
        return await self.voebb.wishlist_check(real)

    async def remember_editions(self, item_id: str, matches: list[SearchResult]) -> None:
        """Keep the other versions of a wish's work (from the search just made) so the
        wishlist can offer them without asking VÖBB again."""
        await self.store.cache_put(
            _editions_key(item_id), editions_of(matches), self.settings.ttl_metadata
        )

    async def editions(self, item_id: str) -> list[dict[str, Any]] | None:
        """Cached versions of the work behind ``item_id`` (None = never looked up). 0 requests."""
        entry = await self.store.cache_get(_editions_key(item_id))
        return list(entry.value) if entry and isinstance(entry.value, list) else None

    async def record_media(self, item_id: str) -> tuple[str, bool] | None:
        """(media type, printed?) of a VÖBB record from any cached item page, even an old
        one - the format does not change. None when never opened. 0 requests."""
        entry = await self.store.cache_get(f"item:{item_id}")
        if not entry:
            return None
        try:
            item = ITEM.validate_python(entry.value)
        except ValueError:
            return None
        return item.media_type, not NOT_PRINT.search(f"{item.media_type} {item.title}")

    async def find_editions(self, entry: WishlistEntry) -> list[dict[str, Any]]:
        """One catalogue search for a wish's title/author: all VÖBB versions of it."""
        found = await self.find_in_voebb(title=entry.title, author=entry.author)
        if found is None or not found.voebb.checked:
            raise VoebbError(found.voebb.note if found else "VÖBB not checked")
        matches = list(found.voebb.matches)
        if not any(m.item_id == entry.item_id for m in matches):
            # keep the wish's own record in the list, even if this search missed it
            item = await self.voebb.peek_item(entry.item_id)
            matches.append(
                SearchResult(
                    0,
                    entry.title,
                    item_id=entry.item_id,
                    media_type=item.media_type if item else "",
                )
            )
        await self.remember_editions(entry.item_id, matches)
        return editions_of(matches)

    # ------------------------------------------------------------------- series

    async def _dnb_series_volumes(self, books: list[BookInfo], series: str) -> list[BookInfo]:
        """Volumes DNB links to the series record(s) the found books point to (MARC 800/830
        $w -> ``partof``). Fills numbering gaps a title search leaves; cached like searches."""
        counts = Counter(
            record_id for book in books if in_series(book, series) for record_id in book.series_ids
        )
        ids = sorted(record_id for record_id, _n in counts.most_common(3))
        if not ids:
            return []
        key = "meta:series:" + ",".join(ids)
        if (entry := await self.store.cache_get(key)) and entry.fresh:
            found = BOOKS.validate_python(entry.value)
        else:
            found = await self.lookup.series_volumes(ids)
            await self.store.cache_put(
                key, found, self.settings.ttl_metadata if found else NEGATIVE_TTL
            )
        return [linked_series_book(book, series, ids) for book in found]

    async def series_overview(
        self,
        *,
        series: str = "",
        author: str = "",
        volumes: list[dict[str, Any]] | None = None,
        account: str = "",
        branches: list[str] | None = None,
        max_checks: int | None = None,
        language: str = "ger",
    ) -> SeriesOverview:
        """Every volume of a series and how it stands for ``account`` at VÖBB.

        ``volumes`` ({number, title, isbn?, author?}) is the reliable path - e.g. from a
        photo of the books plus the assistant's own knowledge. Without it the volumes come
        from DNB / Open Library by series name (best effort: spin-offs and special editions
        are filtered, numbering can have gaps)."""
        name = self.voebb.reader_card(self.voebb.resolve_reader(account))  # its card's branches
        preferred = branches if branches is not None else self.settings.branches_for(name)
        cap = self.settings.series_voebb_checks
        if max_checks is not None:
            cap = max(0, min(cap, max_checks))
        if volumes:
            found = [
                Volume(
                    _int(v.get("number")),
                    BookInfo(
                        title=str(v.get("title", "")).strip(),
                        authors=(str(v.get("author") or author),)
                        if (v.get("author") or author)
                        else (),
                        isbn=normalize(str(v.get("isbn", ""))) or "",
                        isbns=(normalize(str(v.get("isbn", ""))),)
                        if normalize(str(v.get("isbn", "")))
                        else (),
                        series=series,
                    ),
                )
                for v in volumes
                if str(v.get("title", "")).strip() or v.get("isbn")
            ]
            found.sort(key=lambda v: (v.number is None, v.number or 0))
        else:
            if not series:
                raise ValueError("give a series name or the list of volumes")
            books: dict[str, BookInfo] = {}
            for criteria in ({"title": series}, {"query": series}):
                for book in await self.search_books(
                    **criteria, author=author, language=language, limit=50
                ):
                    books.setdefault(book.isbn or book.match_key, book)
            for book in await self._dnb_series_volumes(list(books.values()), series):
                books.setdefault(book.isbn or f"{book.match_key}|{book.series_number}", book)
            found = group_volumes(list(books.values()), series)
        # on loan in the household right now - free, from the cached account pages
        for holder in self.voebb.account_names:
            account_data = await self.voebb.peek_account(holder)
            if account_data is None:
                continue
            for loan in account_data.loans:
                for volume in found:
                    if volume.status != "on_loan" and loan_matches(volume, loan.title):
                        volume.status = "on_loan"
                        volume.on_loan_by = self.voebb.display_name(holder)
                        volume.earliest_due = loan.due_date
        checked = 0
        stopped = ""
        for volume in found:
            if volume.status == "on_loan":
                continue
            if checked >= cap or stopped:
                volume.note = stopped or "not checked (limit per call)"
                continue
            checked += 1
            await self._check_volume(volume, preferred)
            if volume.status == "not_checked" and volume.note.startswith("VÖBB not checked"):
                stopped = volume.note  # budget or circuit breaker: stop asking
        for volume in found:  # VÖBB titles carry the number: "Woodwalkers. - [Band 5]. ..."
            if volume.number is None and (part := parse_series_title(volume.voebb_title)):
                volume.number = part.number
        return SeriesOverview(series, name, preferred, sort_volumes(found), checked, cap)

    async def _check_volume(self, volume: Volume, preferred: list[str]) -> None:
        """One catalogue search + the best match's item page (both cached)."""
        avail = await self.availability(volume.book)
        if not avail.checked:
            volume.note = avail.note
            return
        if not avail.matches:
            volume.status = "not_in_voebb"
            return
        isbns = set(volume.book.isbns) | ({volume.book.isbn} if volume.book.isbn else set())
        best = next((m for m in rank_matches(avail.matches, isbns) if m.item_id), None)
        volume.editions = editions_of(avail.matches)
        if best is None:
            volume.status = "not_in_voebb"
            return
        volume.item_id, volume.voebb_title = best.item_id, best.title
        try:
            item = (await self.voebb.item(best.item_id)).data
        except (TrafficLimited, VoebbError) as err:
            volume.note = f"VÖBB not checked: {err}"
            return
        on_shelf = sorted({c.branch for c in item.copies if c.available})
        volume.branches = on_shelf
        if any(is_preferred(b, preferred) for b in on_shelf):
            volume.status = "at_your_libraries"
        elif on_shelf:
            volume.status = "elsewhere"
        else:
            dues = [c.due_date for c in item.copies if c.due_date]
            volume.status = "all_lent"
            volume.earliest_due = min(dues) if dues else None

    # ---------------------------------------------------------- followed authors

    async def follow(self, name: str, account: str = "") -> None:
        await self.store.author_follow(self.voebb.resolve_reader(account), " ".join(name.split()))

    async def unfollow(self, name: str, account: str = "") -> bool:
        return await self.store.author_unfollow(
            self.voebb.resolve_reader(account), " ".join(name.split())
        )

    async def followed(self, account: str = "") -> list[dict[str, Any]]:
        return await self.store.authors(self.voebb.resolve_reader(account))

    async def recent_titles(self, author: str, *, years_back: int = 1) -> list[BookInfo]:
        year_from = datetime.now().year - years_back
        wanted = surname(author)
        books = await self.search_books(author=author, year_from=year_from, limit=25)
        return [
            b
            for b in books
            if (b.year or 0) >= year_from and any(surname(a) == wanted for a in b.authors)
        ]

    async def check_new_releases(self, *, notify: bool = True) -> list[Discovered]:
        """For each followed author (of every person): report titles not seen before.
        VÖBB checks are capped for the whole run; one notification per person."""
        found: list[Discovered] = []
        by_account: dict[str, list[Discovered]] = {}
        budget = self.settings.discovery_voebb_checks
        for author in await self.store.authors(None):
            try:
                titles = await self.recent_titles(author["name"])
            except Exception:
                log.exception("new-release check failed for %s", author["name"])
                continue
            known = set(author["known"])
            new = [b for b in titles if b.match_key not in known]
            first_run = author["last_checked_at"] is None
            await self.store.author_checked(
                author["account"], author["name"], sorted(known | {b.match_key for b in titles})
            )
            if first_run or not new:
                continue
            for book in new:
                if budget > 0:
                    availability = await self.availability(book)
                    budget -= 1
                else:
                    availability = VoebbAvailability(False, note="not checked (budget cap)")
                found.append(Discovered(book, availability))
                by_account.setdefault(author["account"], []).append(found[-1])
        for account, items in by_account.items():
            if notify:
                await self._notify_new_releases(account, items)
        return found

    async def _notify_new_releases(self, account: str, found: list[Discovered]) -> None:
        lines = []
        for d in found:
            state = (
                "in VÖBB, available"
                if d.voebb.available_now
                else "in VÖBB"
                if d.voebb.in_catalogue
                else "not in VÖBB yet"
                if d.voebb.checked
                else "VÖBB not checked"
            )
            lines.append(f"• {d.book.display} – {state}")
        await self.store.event(
            "new_releases", account=account, titles=[d.book.display for d in found]
        )
        await self.voebb.notifier.send(
            "new_releases",
            f"{len(found)} new book(s) by authors you follow{self.voebb.title_suffix(account)}",
            "\n".join(lines),
            **self.voebb.who(account),
            books=[
                {"title": d.book.title, "isbn": d.book.isbn, "in_voebb": d.voebb.in_catalogue}
                for d in found
            ],
        )
