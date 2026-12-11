"""Business logic shared by MCP tools, the REST API and the poller.

Everything that reads VÖBB goes through ``_cached()``:

* fresh cache hit          -> served from SQLite, no request
* miss / expired / refresh -> ONE live fetch per key at a time (single-flight)
* live fetch not possible  -> stale cache (up to ``stale_grace``) + a warning
* forced refresh shortly after a live fetch -> cache (stops agent refresh loops)

Callers always get a ``Fetched`` with ``source`` and ``fetched_at`` so the
model / HA can tell how current the data is.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import TypeAdapter

from voebb import (
    Account,
    AuthError,
    Format,
    ItemDetail,
    ParseError,
    RenewResult,
    SearchResult,
    Throttle,
    UnknownItem,
    VoebbClient,
    VoebbError,
)

from .config import Settings
from .notify import Notifier
from .store import Store, WishlistEntry

log = logging.getLogger(__name__)

MIN_REFRESH_SECONDS = 120  # a forced refresh within this window returns the cache

ACCOUNT = TypeAdapter(Account)
ITEM = TypeAdapter(ItemDetail)
RESULTS = TypeAdapter(list[SearchResult])


@dataclass
class Fetched[T]:
    data: T
    fetched_at: datetime
    source: Literal["live", "cache", "stale"]
    warning: str | None = None

    @property
    def age_minutes(self) -> int:
        return int((datetime.now(UTC) - self.fetched_at).total_seconds() // 60)

    def describe(self) -> str:
        when = self.fetched_at.astimezone().strftime("%Y-%m-%d %H:%M")
        text = f"data as of {when} ({self.source}, {self.age_minutes} min old)"
        return f"{text}. WARNING: {self.warning}" if self.warning else text


class ActionNotAllowed(Exception):
    """A write action is disabled in the gateway settings."""


@dataclass
class VoebbService:
    settings: Settings
    client: VoebbClient
    throttle: Throttle
    store: Store
    notifier: Notifier
    _flights: dict[str, asyncio.Lock] = field(default_factory=dict)
    _alerted: set[str] = field(default_factory=set)

    # ================================================================ plumbing

    async def _cached[T](
        self,
        key: str,
        ttl: float,
        fetch: Callable[[], Awaitable[T]],
        adapter: TypeAdapter[T],
        *,
        refresh: bool = False,
    ) -> Fetched[T]:
        def wrap(
            entry: Any, source: Literal["cache", "stale"], warning: str | None = None
        ) -> Fetched[T]:
            return Fetched(
                adapter.validate_python(entry.value),
                datetime.fromtimestamp(entry.fetched_at, UTC),
                source,
                warning,
            )

        entry = await self.store.cache_get(key)
        if entry and entry.fresh and not refresh:
            return wrap(entry, "cache")
        if entry and refresh and entry.age_seconds < MIN_REFRESH_SECONDS:
            return wrap(entry, "cache", None)

        started = time.time()
        lock = self._flights.setdefault(key, asyncio.Lock())
        async with lock:
            entry = await self.store.cache_get(key)
            if entry and entry.fetched_at >= started:  # someone fetched while we waited
                return wrap(entry, "cache")
            try:
                data = await fetch()
            except UnknownItem:
                raise
            except VoebbError as err:
                await self._on_error(key, err)
                if entry and entry.age_seconds < self.settings.stale_grace:
                    return wrap(entry, "stale", str(err))
                raise
            entry = await self.store.cache_put(key, data, ttl)
            return Fetched(data, datetime.fromtimestamp(entry.fetched_at, UTC), "live")

    async def _on_error(self, key: str, err: VoebbError) -> None:
        log.warning("live fetch for %s failed: %s", key, err)
        if isinstance(err, ParseError | AuthError):
            kind = "parse_error" if isinstance(err, ParseError) else "auth_error"
            await self.store.event(kind, key=key, error=str(err))
            dedupe = f"{kind}:{datetime.now().date()}"
            if dedupe not in self._alerted:
                self._alerted.add(dedupe)
                await self.notifier.send(
                    kind,
                    "VÖBB gateway needs attention",
                    f"{type(err).__name__}: {err}",
                )

    # =============================================================== catalogue

    async def search(
        self,
        query: str,
        formats: list[Format] | None = None,
        limit: int = 10,
        *,
        refresh: bool = False,
    ) -> Fetched[list[SearchResult]]:
        query = " ".join(query.split())
        fmt_key = ",".join(sorted(f.name for f in formats or []))
        key = f"search:{query.casefold()}:{fmt_key}"
        result = await self._cached(
            key,
            self.settings.ttl_search,
            lambda: self.client.search(query, formats, limit=50),
            RESULTS,
            refresh=refresh,
        )
        result.data = result.data[:limit]
        return result

    async def item(self, item_id: str, *, refresh: bool = False) -> Fetched[ItemDetail]:
        return await self._cached(
            f"item:{item_id}",
            self.settings.ttl_item,
            lambda: self.client.get_item(item_id),
            ITEM,
            refresh=refresh,
        )

    # ================================================================= account

    async def account(self, *, refresh: bool = False) -> Fetched[Account]:
        if not self.settings.has_credentials:
            raise AuthError(
                "no VÖBB card number / password configured (VOEBB_CARD_NUMBER/PASSWORD)"
            )
        return await self._cached(
            "account", self.settings.ttl_account, self.client.account, ACCOUNT, refresh=refresh
        )

    async def renew(self, barcodes: list[str] | None, *, dry_run: bool = True) -> list[RenewResult]:
        """dry_run=True only asks VÖBB whether renewal is possible."""
        if not dry_run and not self.settings.allow_renew:
            raise ActionNotAllowed("renewing is disabled (VOEBB_ALLOW_RENEW=false)")
        results = await self.client.renew(barcodes, check_only=dry_run)
        if not dry_run:
            await self.store.cache_expire("account")  # next read is live
            await self.store.event(
                "renewed",
                results=[
                    {"barcode": r.barcode, "success": r.success, "due": r.due_date} for r in results
                ],
            )
        return results

    # ================================================================ wishlist

    async def wishlist(self) -> list[WishlistEntry]:
        return await self.store.wishlist_all()

    async def wishlist_add(
        self,
        item_id: str,
        *,
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
    ) -> WishlistEntry:
        return await self.store.wishlist_add(
            item_id.strip(), title=title, author=author, note=note, branches=branches
        )

    async def wishlist_remove(self, item_id: str) -> bool:
        return await self.store.wishlist_remove(item_id.strip())

    async def wishlist_check(self, entry: WishlistEntry) -> WishlistEntry | None:
        """Check one wishlist item live (or from a fresh cache) and alert on
        'became available'. Called by the poller, one item per tick."""
        try:
            fetched = await self.item(entry.item_id)
        except VoebbError as err:
            _, after = await self.store.wishlist_record_check(
                entry.item_id, available=None, branches=[], error=str(err)
            )
            return after
        detail = fetched.data
        branches = detail.available_branches
        if entry.branches:  # only branches the user cares about
            wanted = {b.casefold() for b in entry.branches}
            branches = [b for b in branches if any(w in b.casefold() for w in wanted)]
        before, after = await self.store.wishlist_record_check(
            entry.item_id, available=bool(branches), branches=branches
        )
        if before and after and after.available and not before.available:
            title = detail.title or entry.title or entry.item_id
            await self.store.event("wishlist_available", item_id=entry.item_id, branches=branches)
            await self.notifier.send(
                "wishlist_available",
                "📚 Available at VÖBB",
                f"{title} is on the shelf at: {', '.join(branches)}",
                item_id=entry.item_id,
                branches=branches,
                url=detail.url,
            )
        return after

    # ================================================================== status

    async def status(self) -> dict[str, Any]:
        stats = self.throttle.stats()
        account = await self.store.cache_get("account")
        return {
            "requests_today": stats.used,
            "daily_budget": stats.budget,
            "remaining": stats.remaining,
            "background_limit": stats.background_limit,
            "circuit_open": stats.circuit_open,
            "paused_until": stats.open_until,
            "last_request_at": stats.last_request_at,
            "account_cache_age_minutes": int(account.age_seconds // 60) if account else None,
            "credentials_configured": self.settings.has_credentials,
            "notifications": self.notifier.enabled,
            "recent_events": await self.store.recent_events(10),
        }
