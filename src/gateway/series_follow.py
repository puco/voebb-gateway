"""Reader subscriptions and the catalogue evidence behind their series overviews."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from books import BookInfo, ProviderError, surname
from voebb import ItemDetail, SearchResult, VoebbError

from .discovery import BOOKS, editions_of, is_print, match_results
from .pickup import is_magazin, is_preferred
from .readlog import ReadLog, is_game, title_key
from .series import (
    PUBLISHER_SERIES,
    SERIES_MEDIA,
    CatalogueEdition,
    FollowedVolume,
    SeriesProgress,
    Volume,
    catalogue_volume,
    group_volumes,
    in_series,
    parse_series_title,
    series_progress,
    sub_series_key,
    volume_key,
)
from .service import ITEM, RESULTS, CacheMiss, Fetched

if TYPE_CHECKING:
    from .discovery import DiscoveryService

log = logging.getLogger(__name__)
WEEK = 7 * 24 * 3600

# VÖBB prints German language names on the item page. DNB uses bibliographic ISO 639-2.
_LANGUAGES = {
    "deutsch": "ger", "englisch": "eng", "französisch": "fre", "spanisch": "spa",
    "italienisch": "ita", "türkisch": "tur", "slowakisch": "slo", "tschechisch": "cze",
    "polnisch": "pol", "ukrainisch": "ukr", "russisch": "rus", "arabisch": "ara",
    "portugiesisch": "por", "japanisch": "jpn", "chinesisch": "chi", "koreanisch": "kor",
    "niederländisch": "dut", "dänisch": "dan", "schwedisch": "swe", "norwegisch": "nor",
    "finnisch": "fin", "griechisch": "gre", "rumänisch": "rum", "ungarisch": "hun",
    "persisch": "per", "hebräisch": "heb", "kurdisch": "kur", "vietnamesisch": "vie",
}  # fmt: skip
_ISO_ALIASES = dict(
    deu="ger",
    fra="fre",
    slk="slo",
    ces="cze",
    zho="chi",
    nld="dut",
    ell="gre",
    ron="rum",
    fas="per",
)


@dataclass
class SeriesFollow:
    reader: str
    series_key: str
    name: str
    author: str = ""
    dnb_series_ids: list[str] = field(default_factory=list)
    language: str = ""
    in_order: bool = False
    watch_ahead: int = 1
    notify_shelf: bool = True
    notify_new: bool = True
    created_at: float | None = None
    updated_at: float | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> SeriesFollow:
        return cls(**{name: row[name] for name in cls.__dataclass_fields__})


@dataclass
class FollowedSeriesOverview:
    series: str
    account: str  # the reader's card, as in SeriesOverview
    preferred: list[str]
    volumes: list[FollowedVolume]
    checked: int  # VÖBB search or item calls spent from this overview's allowance
    cap: int
    follow: SeriesFollow
    next_volume: FollowedVolume | None
    pickup_run: list[FollowedVolume]
    suggest_in_order: bool
    as_of: str
    warning: str = ""


class UnknownFollowedSeries(ValueError):
    """This reader does not follow the requested series."""


@dataclass
class CatalogueChecks:
    cap: int
    used: int = 0
    warning: str = ""

    async def get[T](
        self, fetch: Callable[..., Awaitable[Fetched[T]]], *args: Any, **kwargs: Any
    ) -> Fetched[T] | None:
        """Read a fresh cached result for free. Bound all cache misses for the whole call."""
        try:
            return await fetch(*args, **kwargs, cache_only=True)
        except CacheMiss:
            pass
        if self.used >= self.cap or self.warning:
            return None
        self.used += 1
        try:
            result = await fetch(*args, **kwargs)
        except VoebbError as err:
            self.warning = str(err)
            return None
        if result.source == "stale":
            self.warning = result.warning or "VÖBB data is stale"
            return None
        return result


@dataclass
class SeriesWork:
    follow: SeriesFollow
    preferred: list[str]
    volumes: list[Volume]
    matches: dict[str, list[SearchResult]]
    marks: ReadLog
    loans: ReadLog

    def progress(self) -> SeriesProgress:
        read = set()
        for volume in self.volumes:
            books = volume.books or [volume.book]
            fields = [
                dict(title=_own_title(book.title), author=book.authors[0] if book.authors else "")
                for book in books
            ]
            identifiers = (
                [{"item_id": volume.item_id}]
                + [{"item_id": m["item_id"]} for m in volume.editions]
                + [{"isbn": isbn} for b in books for isbn in (b.isbn, *b.isbns) if isbn]
                + fields
            )
            if any(self.marks.find(**field) for field in identifiers):
                read.add(volume_key(volume, self.follow.name))
            if hits := next((h for field in identifiers if (h := self.loans.find(**field))), []):
                volume.status = "on_loan"
                volume.on_loan_by = hits[0].account
        return series_progress(
            self.volumes,
            read,
            series=self.follow.name,
            in_order=self.follow.in_order,
            watch_ahead=self.follow.watch_ahead,
            language=self.follow.language,
        )


def _own_title(title: str) -> str:
    part = parse_series_title(title)
    return part.title if part else title


def _item_languages(item: ItemDetail, books: list[BookInfo]) -> tuple[str, ...]:
    languages = [
        code
        for line in item.languages
        for label in re.split(r"\s*[,;/]\s*", line.casefold())
        if (code := _LANGUAGES.get(label) or (label if re.fullmatch(r"[a-z]{3}", label) else ""))
    ]
    if not item.languages and item.isbn:
        languages = [b.language for b in books if b.isbn == item.isbn and b.language]
    return tuple(dict.fromkeys(_ISO_ALIASES.get(code, code) for code in languages))


def _catalogue_book(item: ItemDetail, series: str) -> BookInfo | None:
    for statement in item.series:
        if PUBLISHER_SERIES.search(statement.name):
            continue
        book = BookInfo(
            item.title,
            authors=(item.author,) if item.author else (),
            isbn=item.isbn,
            language=next(iter(_item_languages(item, [])), ""),
            series=statement.name,
            series_number=statement.number,
        )
        if in_series(book, series):
            return book
    if (
        not any(not PUBLISHER_SERIES.search(s.name) for s in item.series)
        and (part := parse_series_title(item.title))
        and sub_series_key(part.series) == sub_series_key(series)
    ):
        return BookInfo(
            part.title,
            authors=(item.author,) if item.author else (),
            isbn=item.isbn,
            language=next(iter(_item_languages(item, [])), ""),
            series=series,
            series_number=str(part.number),
        )
    return None


def _query(title: str, author: str) -> str:
    return f"{title} {surname(author)}".strip()


def _volume_matches(volume: Volume, books: list[BookInfo], hits: list[SearchResult]):
    exact_isbns = {isbn for b in books for isbn in (b.isbn, *b.isbns) if isbn}
    for hit in hits:
        if not is_print(hit) or SERIES_MEDIA.search(hit.media_type):
            continue
        if hit.isbn in exact_isbns:
            yield hit
            continue
        part = parse_series_title(hit.title)
        if part and volume.number is not None and part.number != volume.number:
            continue
        title = title_key(_own_title(hit.title))
        for book in books:
            author = surname(book.authors[0]) if book.authors else ""
            if title == title_key(_own_title(book.title)) and (
                not author or author in hit.author.casefold()
            ):
                yield hit
                break
            if match_results(book, [hit]):
                yield hit
                break


class SeriesFollowService:
    def __init__(self, discovery: DiscoveryService) -> None:
        self.discovery = discovery
        self.voebb = discovery.voebb
        self.store = discovery.store
        self.settings = discovery.settings

    async def follow_series(
        self,
        series: str,
        reader: str = "",
        *,
        author: str | None = None,
        dnb_series_ids: list[str] | None = None,
        language: str | None = None,
        in_order: bool | None = None,
        watch_ahead: int | None = None,
        notify_shelf: bool | None = None,
        notify_new: bool | None = None,
        dry_run: bool = False,
    ) -> SeriesFollow:
        """Follow or update a series. Omitted settings keep their current values."""
        if language is not None:
            language = language.strip().lower()
            if language and not re.fullmatch(r"[a-z]{3}", language):
                raise ValueError("language must be a three-letter ISO 639-2 code or empty")
            language = _ISO_ALIASES.get(language, language)
        if watch_ahead is not None and watch_ahead < 0:
            raise ValueError("watch_ahead must be zero or a positive integer")
        if dnb_series_ids is not None:
            if any(not re.fullmatch(r"[0-9A-Za-z]+", i) for i in dnb_series_ids):
                raise ValueError(
                    "DNB series IDs must be alphanumeric (without the (DE-101) prefix)"
                )
            dnb_series_ids = sorted(set(dnb_series_ids))
        name = " ".join(series.split())
        key = self._key(name)
        reader = self.voebb.resolve_reader(reader)
        options = dict(
            author=" ".join(author.split()) if author is not None else None,
            dnb_series_ids=dnb_series_ids,
            language=language,
            in_order=in_order,
            watch_ahead=watch_ahead,
            notify_shelf=notify_shelf,
            notify_new=notify_new,
        )
        changes = {field: value for field, value in options.items() if value is not None}
        if not dry_run:
            await self.store.series_follow(reader, key, name, **changes)
        rows = await self.store.series_follows(reader, key=key)
        current = SeriesFollow.from_row(rows[0]) if rows else SeriesFollow(reader, key, name)
        return replace(current, name=name, **changes)

    async def unfollow_series(self, reader: str, key: str, *, dry_run: bool = False) -> bool:
        reader, key = self.voebb.resolve_reader(reader), self._key(key)
        if dry_run:
            return bool(await self.store.series_follows(reader, key=key))
        return await self.store.series_unfollow(reader, key)

    @staticmethod
    def _key(text: str) -> str:
        key = sub_series_key(text)
        if not key or PUBLISHER_SERIES.search(text):
            raise ValueError("give a story series name")
        return key

    async def list_followed_series(
        self, reader: str = "", *, refresh: bool = False
    ) -> list[FollowedSeriesOverview]:
        """Reader's subscriptions and current progress, sharing a VÖBB cap across the list."""
        reader = self.voebb.resolve_reader(reader)
        checks = CatalogueChecks(max(0, self.settings.discovery_voebb_checks) if refresh else 0)
        return [
            await self._overview(
                SeriesFollow.from_row(row), checks, discover=refresh, refresh=refresh
            )
            for row in await self.store.series_follows(reader)
        ]

    async def followed_series_overview(
        self, reader: str, key: str, *, refresh: bool = False
    ) -> FollowedSeriesOverview:
        reader, key = self.voebb.resolve_reader(reader), self._key(key)
        rows = await self.store.series_follows(reader, key=key)
        if not rows:
            raise UnknownFollowedSeries(f"{reader} does not follow {key!r}")
        checks = CatalogueChecks(max(0, self.settings.discovery_voebb_checks))
        return await self._overview(
            SeriesFollow.from_row(rows[0]), checks, discover=True, refresh=refresh
        )

    async def _series_metadata(self, follow: SeriesFollow) -> tuple[list[BookInfo], list[str]]:
        books: dict[BookInfo, None] = {}
        for term in ("title", "query"):
            try:
                found = await self.discovery.search_books(
                    **{term: follow.name}, author=follow.author, limit=50
                )
            except ProviderError as err:
                log.info("series metadata unavailable for %s: %s", follow.series_key, err)
                break
            books.update(dict.fromkeys(found))
        links = Counter(
            link for book in books if in_series(book, follow.name) for link in book.series_ids
        )
        ids = follow.dnb_series_ids or [link for link, _ in links.most_common(3)]
        return list(books), ids if self.settings.dnb_enabled else []

    async def _linked_books(self, record_id: str) -> list[BookInfo]:
        return (
            await self.voebb._cached(
                f"meta:series-partof:{record_id}",
                WEEK,
                lambda: self.discovery.lookup.series_volumes([record_id], strict=True),
                BOOKS,
            )
        ).data

    async def _remember_item(self, item: ItemDetail) -> None:
        key = f"meta:series-item:{item.item_id}"
        entry = await self.store.cache_get(key)
        record = replace(item, copies=())
        if not entry or not entry.fresh or ITEM.validate_python(entry.value) != record:
            await self.store.cache_put(key, record, self.settings.ttl_metadata)

    async def _catalogue_series(
        self, follow: SeriesFollow, checks: CatalogueChecks, *, discover: bool
    ) -> list[tuple[BookInfo, SearchResult]]:
        query = _query(follow.name, follow.author)
        key = "meta:series-results:" + json.dumps(query.casefold())
        cached = await self.store.cache_get(key)
        previous = RESULTS.validate_python(cached.value) if cached and cached.fresh else []
        # The search snapshot supplies candidate record IDs after its short availability TTL.
        result = await (checks if discover else CatalogueChecks(0)).get(
            self.voebb.search, query, limit=20
        )
        candidates = list(
            {hit.item_id: hit for hit in [*previous, *(result.data if result else [])]}.values()
        )
        if result and candidates != previous:
            await self.store.cache_put(key, candidates, self.settings.ttl_metadata)

        found = []
        for hit in candidates:
            if not hit.item_id or not is_print(hit) or SERIES_MEDIA.search(hit.media_type):
                continue
            entry = await self.store.cache_get(f"meta:series-item:{hit.item_id}")
            item = ITEM.validate_python(entry.value) if entry and entry.fresh else None
            if (page := await self.voebb.peek_item(hit.item_id)) is not None:
                item = page
                await self._remember_item(page)
            if item is None and discover:
                detail = await checks.get(self.voebb.item, hit.item_id)
                if detail:
                    item = detail.data
                    await self._remember_item(item)
            if item is None:
                item = ItemDetail(hit.item_id, hit.title, hit.author, isbn=hit.isbn)
            if book := _catalogue_book(item, follow.name):
                found.append((book, hit))
        return found

    async def _prepare(
        self, follow: SeriesFollow, checks: CatalogueChecks, *, discover: bool = False
    ) -> SeriesWork:
        books, ids = await self._series_metadata(follow)
        for record_id in ids:
            try:
                books.extend(await self._linked_books(record_id))
            except ProviderError as err:
                log.info("cannot read DNB series record %s: %s", record_id, err)
        catalogue = await self._catalogue_series(follow, checks, discover=discover)
        # When a real series statement exists on both editions, DNB takes precedence.
        dnb_by_isbn = {
            b.isbn: b
            for b in books
            if b.isbn and b.series and b.series_number and in_series(b, follow.name)
        }
        merged = [(dnb_by_isbn.get(book.isbn, book), hit) for book, hit in catalogue]
        replace_isbns = {book.isbn for book, _ in merged if book.isbn}
        combined = [b for b in books if not b.isbn or b.isbn not in replace_isbns]
        combined.extend(book for book, _ in merged)
        volumes = group_volumes(
            list(dict.fromkeys(combined)), follow.name, limit=None, language=follow.language
        )
        matches: dict[str, list[SearchResult]] = {}
        for volume in volumes:
            known = set(volume.books)
            matches[volume_key(volume, follow.name)] = [
                hit for book, hit in merged if book in known
            ]
        marks = await self.store.read_marks(follow.reader)
        history = await self.store.history_all()
        # A returned loan is evidence only when the card belongs to this reader alone.
        # Reviewed loans use the explicit read mark (or the household's "nobody" answer).
        borrowed = [
            row
            for row in history
            if row["returned_at"] is not None
            and row["review"] in (None, "pending")
            and self.voebb.card_readers(row["account"]) == [follow.reader]
            and not is_game(row["media_type"])
        ]
        loans = [row for row in history if row["returned_at"] is None]
        return SeriesWork(
            replace(follow, dnb_series_ids=ids or follow.dnb_series_ids),
            self.voebb.reader_branches(follow.reader),
            volumes,
            matches,
            ReadLog(borrowed, marks),
            ReadLog(loans, []),
        )

    async def _check_volume(
        self, work: SeriesWork, volume: Volume, checks: CatalogueChecks, *, refresh: bool = False
    ) -> Volume:
        matches = list(work.matches.get(volume_key(volume, work.follow.name), []))
        books = volume.books or [volume.book]
        isbn_languages = {book.isbn: book.language for book in books if book.isbn and book.language}
        if not matches or (
            work.follow.language
            and not any(isbn_languages.get(match.isbn) == work.follow.language for match in matches)
        ):
            book = volume.book
            query = _query(_own_title(book.title), book.authors[0] if book.authors else "")
            found = await checks.get(self.voebb.search, query, limit=20)
            if found:
                matches.extend(_volume_matches(volume, books, found.data))
                if not matches and volume.status == "not_checked":
                    volume = replace(volume, status="not_in_voebb", as_of=found.describe())

        hits = {m.item_id: m for m in matches if m.item_id}
        editions = []
        fetched = {}
        ordered = sorted(
            hits.values(),
            key=lambda m: (
                bool(work.follow.language) and isbn_languages.get(m.isbn) != work.follow.language,
                m.available is not True,
            ),
        )
        for match in ordered:
            detail = await checks.get(self.voebb.item, match.item_id, refresh=refresh)
            if detail is None:
                continue
            edition = CatalogueEdition(detail.data, _item_languages(detail.data, books))
            editions.append(edition)
            fetched[match.item_id] = detail
            await self._remember_item(detail.data)
            if (not work.follow.language or work.follow.language in edition.languages) and any(
                c.available and not is_magazin(c) and is_preferred(c.branch, work.preferred)
                for c in detail.data.copies
            ):
                break
        chosen = catalogue_volume(volume, editions, work.follow.language, work.preferred)
        return replace(
            chosen,
            editions=editions_of(list(hits.values())),
            as_of=fetched[chosen.item_id].describe() if chosen.item_id in fetched else chosen.as_of,
        )

    async def _overview(
        self, follow: SeriesFollow, checks: CatalogueChecks, *, discover: bool, refresh: bool
    ) -> FollowedSeriesOverview:
        initial = checks.used
        work = await self._prepare(follow, checks, discover=discover)
        cached = CatalogueChecks(0)
        for i, volume in enumerate(work.volumes):
            work.volumes[i] = await self._check_volume(work, volume, cached)
        if discover:
            watched = {state.key for state in work.progress().volumes if state.watched}
            for i, volume in enumerate(work.volumes):
                if volume_key(volume, follow.name) in watched:
                    work.volumes[i] = await self._check_volume(
                        work, volume, checks, refresh=refresh
                    )
        progress = work.progress()
        return FollowedSeriesOverview(
            follow.name,
            self.voebb.reader_card(follow.reader),
            work.preferred,
            progress.volumes,
            checks.used - initial,
            checks.cap,
            work.follow,
            progress.next_volume,
            progress.pickup_run,
            progress.suggest_in_order,
            datetime.now(UTC).isoformat(),
            checks.warning,
        )
