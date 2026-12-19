"""Reader subscriptions and the catalogue evidence behind their series overviews."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from books import BookInfo, ProviderError, surname
from voebb import ItemDetail, SearchResult, VoebbError

from .discovery import BOOKS, editions_of, is_print, match_results
from .pickup import is_preferred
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
    linked_series_book,
    parse_series_title,
    series_progress,
    sub_series_key,
    volume_key,
    volume_title,
)
from .service import ITEM, RESULTS, ActionNotAllowed, CacheMiss, Fetched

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

    def as_dict(self, *, detail: bool = False) -> dict[str, Any]:
        next_volume = self.next_volume
        if next_volume:
            status = next_volume.status
        elif not self.volumes:
            status = "no_volumes"
        elif any(
            v.number is not None and not v.read and v.status == "on_loan" for v in self.volumes
        ):
            status = "on_loan"
        elif any(not volume.read for volume in self.volumes):
            status = "no_numbered_unread"
        else:
            status = "complete"
        summary = {
            "series": self.series,
            "follow": asdict(self.follow),
            "next_volume": _public_volume(next_volume) if next_volume else None,
            "status": status,
            "suggest_in_order": self.suggest_in_order,
            "as_of": self.as_of,
            "warning": self.warning,
        }
        if detail:
            summary.update(
                account=self.account,
                preferred=self.preferred,
                volumes=[_public_volume(v) for v in self.volumes],
                unnumbered=[v.key for v in self.volumes if v.number is None],
                pickup_run=[_public_volume(v) for v in self.pickup_run],
                checked=self.checked,
                cap=self.cap,
            )
        return summary


def _public_volume(volume: FollowedVolume) -> dict[str, Any]:
    return {
        "key": volume.key,
        "series": volume.series,
        "number": volume.number,
        "title": volume.book.title,
        "isbn": volume.book.isbn,
        "status": volume.status,
        "item_id": volume.item_id,
        "voebb_title": volume.voebb_title,
        "branches": volume.branches,
        "shelf_copies": [
            {**asdict(copy), "item_id": volume.shelf_items[copy.branch]}
            for copy in volume.shelf_copies
        ],
        "earliest_due": volume.earliest_due,
        "on_loan_by": volume.on_loan_by,
        "read": volume.read,
        "next": volume.next,
        "after": volume.after,
        "watched": volume.watched,
        "other_language": volume.other_language,
        "edition_languages": volume.edition_languages,
        "as_of": volume.as_of,
    }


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
    prefixes: set[str]

    def progress(self) -> SeriesProgress:
        read = set()
        for volume in self.volumes:
            books = volume.books or [volume.book]
            fields = [
                dict(
                    title=volume_title(book.title, self.prefixes),
                    author=book.authors[0] if book.authors else "",
                )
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
    if not any(not PUBLISHER_SERIES.search(s.name) for s in item.series) and (
        part := parse_series_title(item.title)
    ):
        book = BookInfo(
            part.title,
            authors=(item.author,) if item.author else (),
            isbn=item.isbn,
            language=next(iter(_item_languages(item, [])), ""),
            series=part.series,
            series_number=str(part.number),
        )
        if in_series(book, series):
            return book
    return None


def _query(title: str, author: str) -> str:
    return f"{title} {surname(author)}".strip()


def _volume_matches(
    volume: Volume, books: list[BookInfo], hits: list[SearchResult], work: SeriesWork
) -> Iterator[SearchResult]:
    exact_isbns = {isbn for b in books for isbn in (b.isbn, *b.isbns) if isbn}
    for hit in hits:
        if not hit.item_id or not is_print(hit) or SERIES_MEDIA.search(hit.media_type):
            continue
        if hit.isbn in exact_isbns:
            yield hit
            continue
        part = parse_series_title(hit.title)
        if part and (
            part.number != volume.number
            or sub_series_key(part.series) != sub_series_key(volume.series or work.follow.name)
        ):
            continue
        title = title_key(volume_title(hit.title, work.prefixes))
        for book in books:
            author = surname(book.authors[0]) if book.authors else ""
            if title == title_key(volume_title(book.title, work.prefixes)) and (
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
            self._allow_write()
            await self.store.series_follow(reader, key, name, **changes)
        rows = await self.store.series_follows(reader, key=key)
        current = SeriesFollow.from_row(rows[0]) if rows else SeriesFollow(reader, key, name)
        return replace(current, name=name, **changes)

    async def unfollow_series(self, reader: str, key: str, *, dry_run: bool = False) -> bool:
        reader, key = self.voebb.resolve_reader(reader), self._key(key)
        if dry_run:
            return bool(await self.store.series_follows(reader, key=key))
        self._allow_write()
        return await self.store.series_unfollow(reader, key)

    def _allow_write(self) -> None:
        if not self.settings.allow_follow_series:
            raise ActionNotAllowed(
                "Series subscription writes are disabled by VOEBB_ALLOW_FOLLOW_SERIES"
            )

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

    async def _series_metadata(
        self, follow: SeriesFollow, *, cached_only: bool = False
    ) -> tuple[list[BookInfo], list[str]]:
        books: dict[BookInfo, None] = {}
        for term in ("title", "query"):
            try:
                found = await self.discovery.search_books(
                    **{term: follow.name}, author=follow.author, limit=50, cache_only=cached_only
                )
            except ProviderError as err:
                log.info("series metadata unavailable for %s: %s", follow.series_key, err)
                return await self._series_metadata(follow, cached_only=True)
            books.update(dict.fromkeys(found))
        links = Counter(
            link
            for book in books
            if not PUBLISHER_SERIES.search(book.series) and in_series(book, follow.name)
            for link in book.series_ids
        )
        ids = follow.dnb_series_ids or sorted(link for link, _ in links.most_common(3))
        return list(books), ids if self.settings.dnb_enabled else []

    async def _linked_books(self, record_id: str, *, cached_only: bool = False) -> list[BookInfo]:
        key = f"meta:series-partof:{record_id}"
        if cached_only:  # Older bibliographic records still identify volumes.
            entry = await self.store.cache_get(key)
            return BOOKS.validate_python(entry.value) if entry else []
        return (
            await self.voebb._cached(
                key,
                WEEK,
                lambda: self.discovery.lookup.series_volumes([record_id], strict=True),
                BOOKS,
            )
        ).data

    async def _series_linked_books(
        self, follow: SeriesFollow, record_id: str, *, cached_only: bool = False
    ) -> list[BookInfo]:
        books = await self._linked_books(record_id, cached_only=cached_only)
        # A linked series record can have another language's display name. Its ID is
        # sufficient evidence of membership, and its name alone gives no relation to a sequel.
        return [linked_series_book(book, follow.name, [record_id]) for book in books]

    async def _remember_item(self, item: ItemDetail) -> None:
        key = f"meta:series-item:{item.item_id}"
        entry = await self.store.cache_get(key)
        record = replace(item, copies=())
        if not entry or not entry.fresh or ITEM.validate_python(entry.value) != record:
            await self.store.cache_put(key, record, self.settings.ttl_metadata)

    @staticmethod
    def _matches_key(follow: SeriesFollow, volume: Volume) -> str:
        author = volume.book.authors[0] if volume.book.authors else follow.author
        return "meta:series-matches:" + json.dumps(
            [
                volume_key(volume, follow.name),
                author.casefold(),
                follow.language,
                volume.book.title,
            ]
        )

    def _no_match_key(self, follow: SeriesFollow, volume: Volume) -> str:
        return "miss:" + self._matches_key(follow, volume)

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
        self,
        follow: SeriesFollow,
        checks: CatalogueChecks,
        *,
        discover: bool = False,
        metadata: tuple[list[BookInfo], list[str]] | None = None,
        background: bool = False,
    ) -> SeriesWork:
        seeds, ids = metadata if metadata is not None else await self._series_metadata(follow)
        books = [linked_series_book(book, follow.name, ids) for book in seeds]
        for record_id in ids:
            try:
                books.extend(
                    await self._series_linked_books(follow, record_id, cached_only=background)
                )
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
            hits = [hit for book, hit in merged if book in known]
            pinned = await self.store.cache_get(self._matches_key(follow, volume))
            if pinned and pinned.fresh:
                hits.extend(RESULTS.validate_python(pinned.value))
            matches[volume_key(volume, follow.name)] = hits
            volume.editions = editions_of(hits)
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
        prefixes = {sub_series_key(follow.name)} | {
            sub_series_key(v.series) for v in volumes if v.series
        }

        def own_titles(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [{**row, "title": volume_title(row["title"], prefixes)} for row in rows]

        return SeriesWork(
            replace(follow, dnb_series_ids=ids or follow.dnb_series_ids),
            self.voebb.reader_branches(follow.reader),
            volumes,
            matches,
            ReadLog(own_titles(borrowed), own_titles(marks)),
            ReadLog(own_titles(loans), []),
            prefixes,
        )

    async def _check_volume(
        self, work: SeriesWork, volume: Volume, checks: CatalogueChecks, *, refresh: bool = False
    ) -> Volume:
        if volume.number is None or volume.status == "on_loan":
            return volume
        matches = list(work.matches.get(volume_key(volume, work.follow.name), []))
        miss_key = self._no_match_key(work.follow, volume)
        if not matches and (miss := await self.store.cache_get(miss_key)) and miss.fresh:
            return replace(volume, status="not_in_voebb", as_of=miss.value)
        books = volume.books or [volume.book]
        language = work.follow.language
        match_languages = {}
        for match in matches:
            bibliographic = await self.store.cache_get(f"meta:series-item:{match.item_id}")
            item = (
                ITEM.validate_python(bibliographic.value)
                if bibliographic and bibliographic.fresh
                else ItemDetail(match.item_id, match.title, isbn=match.isbn)
            )
            match_languages[match.item_id] = _item_languages(item, books)
        key = self._matches_key(work.follow, volume)
        pinned = await self.store.cache_get(key)
        tried_title = pinned and pinned.fresh
        if not matches or (
            language
            and not tried_title
            and not any(language in languages for languages in match_languages.values())
        ):
            book = volume.book
            query = _query(
                volume_title(book.title, work.prefixes), book.authors[0] if book.authors else ""
            )
            found = await checks.get(self.voebb.search, query, limit=20)
            if found:
                discovered = list(_volume_matches(volume, books, found.data, work))
                matches.extend(discovered)
                if discovered or matches:
                    await self.store.cache_put(key, discovered, self.settings.ttl_metadata)
                if not matches and volume.status == "not_checked":
                    as_of = found.describe()
                    await self.store.cache_put(
                        miss_key, as_of, self.settings.series_no_match_days * 86400
                    )
                    volume = replace(volume, status="not_in_voebb", as_of=as_of)

        hits = {m.item_id: m for m in matches if m.item_id}
        isbn_languages = {
            b.isbn: (_ISO_ALIASES.get(b.language, b.language),)
            for b in books
            if b.isbn and b.language
        }
        editions = []
        fetched = {}
        ordered = sorted(
            hits.values(),
            key=lambda m: (
                bool(language)
                and language not in match_languages.get(m.item_id, isbn_languages.get(m.isbn, ())),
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
        chosen = catalogue_volume(volume, editions, language, work.preferred)
        return replace(
            chosen,
            editions=editions_of(list(hits.values())),
            holdings_complete=bool(hits) and len(fetched) == len(hits),
            as_of=fetched[chosen.item_id].describe() if chosen.item_id in fetched else chosen.as_of,
        )

    async def _overview(
        self, follow: SeriesFollow, checks: CatalogueChecks, *, discover: bool, refresh: bool
    ) -> FollowedSeriesOverview:
        initial = checks.used
        work = await self._prepare(follow, checks, discover=discover)
        work.progress()  # Mark loans before inspecting any availability.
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

    async def poll(self, *, shelf: bool) -> None:
        """Check due subscriptions. Called by Poller with its background budget."""
        now = time.time()
        cap = min(self.settings.discovery_voebb_checks, self.settings.series_poll_voebb_checks)
        checks = CatalogueChecks(max(0, cap))
        cached = CatalogueChecks(0)
        to_check = []
        for row in await self.store.series_follows():
            shelf_needed = shelf and row["notify_shelf"]
            if not (row["notify_new"] or shelf_needed):
                continue
            follow = SeriesFollow.from_row(row)
            due = row["last_new_check"] is None or now - row["last_new_check"] >= WEEK
            if not (due or shelf_needed or row["pending_volume_keys"]):
                continue
            if due and not await self.store.series_poll_update(row, last_new_check=now):
                continue
            metadata = await self._series_metadata(
                follow, cached_only=not due or (not shelf_needed and bool(follow.dnb_series_ids))
            )
            ids = metadata[1]
            if due and ids:
                if ids != row["dnb_series_ids"] and not await self.store.series_poll_update(
                    row, dnb_series_ids=ids
                ):
                    continue
                await self._check_new_volumes(row, follow, ids)
            work = await self._prepare(follow, cached, metadata=metadata, background=True)
            progress = work.progress()
            if row["notify_new"] and row["pending_volume_keys"]:
                await self._notify_new_volumes(row, work, progress)
            if not shelf_needed:
                continue
            ttl = 60 * self.settings.series_shelf_recheck_minutes
            for volume in progress.volumes:
                if not volume.watched:
                    continue
                if not work.matches[volume.key]:
                    miss = await self.store.cache_get(self._no_match_key(follow, volume))
                    if miss and miss.fresh:
                        continue
                state = row["shelf_state"].get(volume.key, {})
                if now - state.get("checked_at", 0) >= ttl:
                    to_check.append((state.get("attempted_at", 0), row, work, volume))

        # Least recently attempted across readers, including partial catalogue lookups.
        for _, row, work, volume in sorted(to_check, key=lambda args: args[0]):
            if checks.warning:
                break
            index = next(
                i
                for i, v in enumerate(work.volumes)
                if volume_key(v, work.follow.name) == volume.key
            )
            used = checks.used
            observed = await self._check_volume(work, work.volumes[index], checks)
            if checks.used == used and not observed.as_of:
                continue
            work.volumes[index] = observed
            if not any(v.key == volume.key and v.watched for v in work.progress().volumes):
                continue
            await self._record_shelf(
                row, work, volume.key, observed, now, failed=bool(checks.warning)
            )

    async def _check_new_volumes(
        self, row: dict[str, Any], follow: SeriesFollow, ids: list[str]
    ) -> None:
        books = []
        try:
            for record_id in ids:
                books.extend(await self._series_linked_books(follow, record_id))
        except ProviderError as err:
            log.info("followed series %s: %s", follow.series_key, err)
            return  # Do not initialize a baseline from a partial response.
        if not row["notify_new"]:
            return
        seen = {
            volume_key(v, follow.name)
            for v in group_volumes(books, follow.name, limit=None)
            if v.number is not None
        }
        previous = row["known_volume_keys"]
        pending = set(row["pending_volume_keys"])
        if previous is not None:
            pending.update(seen.difference(previous))
        await self.store.series_poll_update(
            row,
            known_volume_keys=sorted(seen.union(previous or [])),
            pending_volume_keys=sorted(pending),
        )

    async def _notify_new_volumes(
        self, row: dict[str, Any], work: SeriesWork, progress: SeriesProgress
    ) -> None:
        pending = set(row["pending_volume_keys"]).intersection(v.key for v in progress.volumes)
        events = []
        for volume in progress.volumes:
            if volume.key not in pending:
                continue
            if volume.read or volume.watched or volume.number is None or volume.status == "on_loan":
                pending.remove(volume.key)
            if volume.watched:
                events.append(("series_new_volume", self._event_volume(work, volume.key, volume)))
        if pending != set(row["pending_volume_keys"]):
            await self._notify(row, events, pending_volume_keys=sorted(pending))

    async def _record_shelf(
        self,
        row: dict[str, Any],
        work: SeriesWork,
        key: str,
        volume: Volume,
        now: float,
        *,
        failed: bool,
    ) -> None:
        if volume.number is None or volume.status == "on_loan":
            return
        state = row["shelf_state"].get(key, {})
        language = work.follow.language
        checked = volume.holdings_known and (not language or language in volume.edition_languages)
        state = {**state, "attempted_at": now}
        events = []
        if checked:
            by_branch = {
                copy.branch: copy
                for copy in reversed(volume.shelf_copies)
                if is_preferred(copy.branch, work.preferred)
            }
            before = set(state.get("branches", [])) if state.get("language") == language else set()
            for branch in sorted(by_branch.keys() - before):
                copy = by_branch[branch]
                events.append(
                    (
                        "series_next_available",
                        {
                            **self._event_volume(work, key, volume),
                            "title": volume.voebb_title or volume.book.title,
                            "branch": branch,
                            "shelf_mark": copy.shelf_mark,
                            "item_id": volume.shelf_items[branch],
                            "language": language or next(iter(volume.edition_languages), ""),
                        },
                    )
                )
            unknown = (
                before.intersection(volume.unknown_branches) if volume.holdings_complete else before
            )
            state.update(
                branches=sorted(by_branch.keys() | unknown), checked_at=now, language=language
            )
        elif failed or (volume.as_of and volume.status != "not_in_voebb"):
            # A completed lookup with no matching language/holding can wait the normal TTL.
            state["checked_at"] = now
        await self._notify(row, events, shelf_state={**row["shelf_state"], key: state})

    def _event_volume(self, work: SeriesWork, key: str, volume: Volume) -> dict[str, Any]:
        follow = work.follow
        reader = self.voebb.readers_by_id.get(follow.reader)
        return {
            "account": follow.reader,
            "display_name": reader.name if reader else follow.reader,
            "reader": follow.reader,
            "series_key": follow.series_key,
            "series": follow.name,
            "sub_series": volume.series,
            "volume_key": key,
            "volume": volume.number,
            "title": volume.book.title,
        }

    async def _notify(
        self, row: dict[str, Any], events: list[tuple[str, dict[str, Any]]], **changes: Any
    ) -> None:
        if await self.store.series_poll_update(row, events=events, **changes):
            for kind, event in events:
                title = event["title"]
                message = f"{event['display_name']} · {event['series']}"
                if kind == "series_next_available":
                    message += f" · {event['branch']} · {event['shelf_mark']}"
                else:
                    message += " · New volume in DNB"
                await self.voebb.notifier.send(
                    kind, title, message, **{k: v for k, v in event.items() if k != "title"}
                )
