"""BookLookup: ask providers in order, merge what they know, never fail on one provider.

Order: DNB (authoritative for German titles) -> Open Library (editions, covers, English)
-> Google Books (only to fill a missing description, if a key is configured).
"""

from __future__ import annotations

import logging

from . import isbn as isbnlib
from .models import BookInfo, merge
from .providers import DnbSru, GoogleBooks, OpenLibrary, Provider, ProviderError
from .ratelimit import RateLimited

log = logging.getLogger(__name__)


class BookLookup:
    def __init__(self, providers: list[Provider]) -> None:
        self.providers = providers

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.providers]

    async def aclose(self) -> None:
        for provider in self.providers:
            close = getattr(provider, "aclose", None)
            if close:
                await close()

    async def by_isbn(self, raw_isbn: str, *, with_description: bool = True) -> BookInfo | None:
        isbn = isbnlib.normalize(raw_isbn)
        if isbn is None:
            raise ValueError(f"not a valid ISBN: {raw_isbn!r}")
        result: BookInfo | None = None
        asked = failed = 0
        for provider in self.providers:
            if isinstance(provider, GoogleBooks) and result and result.description:
                continue  # Google is only a description fallback
            asked += 1
            try:
                found = await provider.by_isbn(isbn)
            except (ProviderError, RateLimited) as err:
                log.info("metadata provider %s failed: %s", provider.name, err)
                failed += 1
                continue
            if found:
                result = found if result is None else merge(result, found)
        if result is None and asked and failed == asked:
            raise ProviderError(
                "all metadata providers failed"
            )  # don't let callers cache 'not found'
        if result and with_description and not result.description:
            result = await self._ol_description(result)
        return result

    async def search(
        self,
        *,
        query: str = "",
        title: str = "",
        author: str = "",
        subject: str = "",
        year_from: int | None = None,
        limit: int = 10,
        language: str = "",
    ) -> list[BookInfo]:
        """Search all providers, merge records of the same work (title + author surname).
        ``language``: ISO 639-2 code, filtered at each provider."""
        merged: dict[str, BookInfo] = {}
        asked = failed = 0
        for provider in self.providers:
            if isinstance(provider, GoogleBooks) and merged:
                continue
            asked += 1
            try:
                found = await provider.search(
                    query=query,
                    title=title,
                    author=author,
                    subject=subject,
                    year_from=year_from,
                    limit=limit,
                    language=language,
                )
            except (ProviderError, RateLimited) as err:
                log.info("metadata provider %s failed: %s", provider.name, err)
                failed += 1
                continue
            for book in found:
                key = book.match_key
                merged[key] = merge(merged[key], book) if key in merged else book
        if not merged and asked and failed == asked:
            raise ProviderError("all metadata providers failed")
        return list(merged.values())[:limit]

    async def series_volumes(self, series_ids: list[str], *, limit: int = 100) -> list[BookInfo]:
        """Volumes DNB links to the given series records (free; empty without DNB)."""
        dnb = next((p for p in self.providers if isinstance(p, DnbSru)), None)
        books: list[BookInfo] = []
        for record_id in series_ids if dnb else []:
            try:
                books += await dnb.part_of(record_id, limit=limit)
            except (ProviderError, RateLimited) as err:
                log.info("dnb series volumes failed: %s", err)
        return books

    async def _ol_description(self, book: BookInfo) -> BookInfo:
        ol = next((p for p in self.providers if isinstance(p, OpenLibrary)), None)
        if ol is None or not book.openlibrary_work:
            return book
        try:
            text = await ol.description(book.openlibrary_work)
        except (ProviderError, RateLimited):
            return book
        from dataclasses import replace

        return replace(book, description=text) if text else book
