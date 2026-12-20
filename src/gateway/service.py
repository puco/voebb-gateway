"""Business logic shared by MCP tools, the REST API and the poller.

Everything that reads VÖBB goes through ``_cached()``:

* fresh cache hit          -> served from SQLite, no request
* miss / expired / refresh -> ONE live fetch per key at a time (single-flight)
* live fetch not possible  -> stale cache (up to ``stale_grace``) + a warning
* forced refresh shortly after a live fetch -> cache (stops agent refresh loops)
* ``swr=True`` (opt-in, the SPA's JSON API): an expired entry within ``stale_grace`` is
  returned at once (``source="stale"``, ``refreshing=True``) and ONE background refresh
  is scheduled (single-flight, BACKGROUND budget, failures only logged + a pause)

Every live write of a cache key is announced to ``listeners`` (key -> None), so the
event stream can tell the SPA what to refetch.

Callers always get a ``Fetched`` with ``source`` and ``fetched_at`` so the
model / HA can tell how current the data is.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Any, Literal
from weakref import WeakValueDictionary

from pydantic import TypeAdapter

from books.isbn import normalize
from voebb import (
    BACKGROUND,
    Account,
    AuthError,
    BranchInfo,
    Copy,
    Format,
    ItemDetail,
    NetworkError,
    OrderPreview,
    ParseError,
    RenewResult,
    Reservation,
    SearchResult,
    Throttle,
    TrafficLimited,
    UnknownItem,
    VoebbClient,
    VoebbError,
)
from voebb.client import PAGE_SIZE
from voebb.errors import OrderOutcomeUnknown
from voebb.models import HOME_DELIVERY
from voebb.parsers import game_kind
from voebb.session import item_url
from voebb.throttle import BERLIN, today_berlin

from .config import Settings
from .jobs import Job, JobRunner
from .notify import Notifier
from .pickup import (
    Fees,
    PickupOption,
    is_magazin,
    is_preferred,
    magazin_pickup,
    plan_pickup,
    split_available,
)
from .places import Places, same_branch, site_of
from .return_check import last_return_check, queue_due_return_check, start_return_check
from .series import parse_series_title
from .store import Store, WishlistEntry, pending_key
from .visit import miss_key, record_shelf_returns, shelf_branch, shelf_copy_views, wishes_at

log = logging.getLogger(__name__)

MIN_REFRESH_SECONDS = 120  # a forced refresh within this window returns the cache
SWR_RETRY_SECONDS = 300  # a failed background revalidation of a key waits this long
STARTED_AT = datetime.now(UTC)  # process start (imported once at startup): gateway uptime

ACCOUNT = TypeAdapter(Account)
ITEM = TypeAdapter(ItemDetail)
RESULTS = TypeAdapter(list[SearchResult])
RESERVATIONS = TypeAdapter(list[Reservation])
DIRECTORY = TypeAdapter(list[BranchInfo])


@dataclass
class Fetched[T]:
    data: T
    fetched_at: datetime
    source: Literal["live", "cache", "stale"]
    warning: str | None = None
    refreshing: bool = False  # stale-while-revalidate: a background refresh is under way

    @property
    def age_minutes(self) -> int:
        return int((datetime.now(UTC) - self.fetched_at).total_seconds() // 60)

    def describe(self) -> str:
        when = self.fetched_at.astimezone().strftime("%Y-%m-%d %H:%M")
        text = f"data as of {when} ({self.source}, {self.age_minutes} min old)"
        return f"{text}. WARNING: {self.warning}" if self.warning else text


def _merge_pages(
    parts: list[Fetched[list[SearchResult]]], limit: int
) -> Fetched[list[SearchResult]]:
    """Result pages fetched (or cached) at different times as one list: hits in order
    without repeats, dated by the oldest page, "stale" if any page is."""
    seen: set[int] = set()
    hits = []
    for part in parts:
        for hit in part.data:
            if hit.position not in seen:
                seen.add(hit.position)
                hits.append(hit)
    oldest = min(parts, key=lambda p: p.fetched_at)
    sources = {p.source for p in parts}
    source: Literal["live", "cache", "stale"] = (
        "stale" if "stale" in sources else "live" if "live" in sources else "cache"
    )
    warning = next((p.warning for p in parts if p.warning), None)
    return Fetched(hits[:limit], oldest.fetched_at, source, warning)


class ActionNotAllowed(Exception):
    """A write action is disabled in the gateway settings."""


class CacheMiss(LookupError):
    """A cache-only lookup has no fresh result."""


class UnknownAccount(ValueError):
    """An account name that is not configured (VOEBB_ACCOUNTS)."""


@dataclass(frozen=True)
class Reader:
    """Someone whose reading and wishes are tracked (docs/READERS.md)."""

    id: str
    name: str
    cards: tuple[str, ...] = ()
    sub: str | None = None  # linked Pocket ID login
    login_name: str = ""


@dataclass
class VoebbService:
    """``client`` serves the catalogue (no login needed); ``clients`` holds one client per
    configured card. All of them share ``throttle``: one budget for the whole household."""

    settings: Settings
    client: VoebbClient
    throttle: Throttle
    store: Store
    notifier: Notifier
    clients: dict[str, VoebbClient] = field(default_factory=dict)
    places: Places | None = None
    _flights: WeakValueDictionary[str, asyncio.Lock] = field(default_factory=WeakValueDictionary)
    _trip_locks: WeakValueDictionary[str, asyncio.Lock] = field(default_factory=WeakValueDictionary)
    _alerted: dict[tuple[str, str], date] = field(default_factory=dict)
    _readers: dict[str, Reader] | None = None  # load_readers(); until then: one per card
    # called with a cache key whenever its data changed (live fetch, expiry after a write)
    listeners: list[Callable[[str], object]] = field(default_factory=list)
    _revalidating: dict[str, asyncio.Task] = field(default_factory=dict)
    _revalidate_pause: dict[str, float] = field(default_factory=dict)  # key -> monotonic

    # ================================================================ accounts

    @property
    def account_names(self) -> list[str]:
        return self.settings.account_names

    def resolve(self, account: str = "") -> str:
        """'' -> the default account; otherwise the name, validated."""
        name = (account or "").strip().casefold() or self.settings.default_account
        if name not in self.account_names:
            raise UnknownAccount(
                f"unknown account {account!r}; configured: {', '.join(self.account_names)}"
            )
        return name

    def display_name(self, account: str) -> str:
        """A card's or a reader's display name."""
        cfg = self.settings.account_configs.get(account)
        if cfg:
            return cfg.display_name
        reader = self.readers_by_id.get(account)
        return reader.name if reader else account

    # ================================================================= readers

    @property
    def readers_by_id(self) -> dict[str, Reader]:
        if self._readers is None:  # not loaded (tests, CLI): one reader per card
            configs = self.settings.account_configs
            return {
                n: Reader(n, configs[n].display_name if n in configs else n, (n,))
                for n in self.account_names
            }
        return self._readers

    @property
    def readers(self) -> list[Reader]:
        return list(self.readers_by_id.values())

    async def load_readers(self) -> None:
        """Seed one reader per card (id = card name; existing per-card wishes and read marks
        stay theirs) and load everyone. Call after store.open() and after every change."""
        for name in self.account_names:
            await self.store.reader_put(name, self.display_name(name), cards=[name], only_new=True)
        self._readers = {
            r["id"]: Reader(r["id"], r["name"], tuple(r["cards"]), r["sub"], r["login_name"])
            for r in await self.store.readers()
        }

    def resolve_reader(self, reader: str = "") -> str:
        """'' -> the default reader (the default card's); else an id or a name."""
        want = (reader or "").strip().casefold()
        readers = self.readers_by_id
        if not want:
            default = self.settings.default_account
            return default if default in readers else next(iter(readers), default)
        if want in readers:
            return want
        for r in readers.values():
            if r.name.casefold() == want:
                return r.id
        raise UnknownAccount(f"unknown reader {reader!r}; known: {', '.join(readers) or 'none'}")

    def reader_for_sub(self, sub: str | None) -> str:
        """The reader linked to a login, or ''."""
        if not sub:
            return ""
        return next((r.id for r in self.readers if r.sub == sub), "")

    def reader_card(self, reader: str) -> str:
        """The card a reader borrows with (alerts, branches); the default card if none."""
        found = self.readers_by_id.get(reader)
        cards = [c for c in (found.cards if found else ()) if c in self.account_names]
        return cards[0] if cards else self.settings.default_account

    def reader_branches(self, reader: str) -> list[str]:
        return self.settings.branches_for(self.reader_card(reader))

    def card_readers(self, card: str) -> list[str]:
        """Readers who borrow with this card."""
        return [r.id for r in self.readers if card in r.cards]

    async def reader_login(self, sub: str, name: str, login_name: str = "") -> str:
        """The reader of a login: already linked, else an unlinked reader with the same name,
        else a new one. Returns the reader id."""
        if found := self.reader_for_sub(sub):
            return found
        for r in self.readers:
            if not r.sub and name and r.name.casefold() == name.casefold():
                await self.store.reader_link(r.id, sub, login_name)
                await self.load_readers()
                return r.id
        reader_id = await self.reader_create(name or login_name or "Reader")
        await self.store.reader_link(reader_id, sub, login_name)
        await self.load_readers()
        return reader_id

    async def reader_create(self, name: str, cards: list[str] | None = None) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name.casefold()))
        base = base.encode("ascii", "ignore").decode().strip("-") or "reader"
        taken = set(self.readers_by_id) | set(self.account_names) | {"all"}
        reader_id, n = base, 2
        while reader_id in taken:
            reader_id, n = f"{base}-{n}", n + 1
        cards = [c for c in cards or [] if c in self.account_names]
        await self.store.reader_put(reader_id, name.strip()[:60], cards=cards)
        await self.load_readers()
        return reader_id

    async def reader_update(self, reader: str, name: str, cards: list[str]) -> None:
        reader = self.resolve_reader(reader)
        cards = [c for c in cards if c in self.account_names]
        await self.store.reader_put(reader, name.strip()[:60] or reader, cards=cards)
        await self.load_readers()

    async def reader_link(self, reader: str, sub: str | None, login_name: str = "") -> None:
        await self.store.reader_link(self.resolve_reader(reader), sub, login_name)
        await self.load_readers()

    async def reader_delete(self, reader: str) -> None:
        reader = self.resolve_reader(reader)
        if reader in self.account_names:
            raise ValueError("a card's own reader stays (rename it instead)")
        await self.store.reader_delete(reader)
        await self.load_readers()

    def client_for(self, account: str) -> VoebbClient:
        """The logged-in client of a configured card (AuthError when there is none)."""
        name = self.resolve(account)
        client = self.clients.get(name)
        if client is None:
            raise AuthError(
                "no VÖBB card configured (VOEBB_CARD_NUMBER/PASSWORD or VOEBB_ACCOUNTS)"
            )
        return client

    def all_clients(self) -> list[VoebbClient]:
        """Every distinct client (the catalogue client may also be an account's)."""
        seen: dict[int, VoebbClient] = {id(self.client): self.client}
        for client in self.clients.values():
            seen.setdefault(id(client), client)
        return list(seen.values())

    def who(self, account: str) -> dict[str, str]:
        """Notification/event fields naming the person."""
        return {"account": account, "display_name": self.display_name(account)}

    # ================================================================ plumbing

    def trip_lock(self, key: str) -> asyncio.Lock:
        """Serialize bag updates and renewals for the same library site."""
        return self._trip_locks.setdefault(key, asyncio.Lock())

    def changed(self, *keys: str) -> None:
        """Tell the listeners (event stream) that these cache keys have new data."""
        for key in keys:
            for listener in self.listeners:
                try:
                    listener(key)
                except Exception:  # a listener must never break a fetch
                    log.exception("cache listener failed for %s", key)

    async def expire(self, key: str) -> None:
        """Mark a cache entry stale after a write (next read is live) and announce it."""
        await self.store.cache_expire(key)
        self.changed(key)

    async def aclose(self) -> None:
        """Cancel background revalidations still running (shutdown)."""
        tasks = tuple(self._revalidating.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _cached[T](
        self,
        key: str,
        ttl: float,
        fetch: Callable[[], Awaitable[T]],
        adapter: TypeAdapter[T],
        *,
        refresh: bool = False,
        swr: bool = False,
        cache_only: bool = False,
        require_live: bool = False,
    ) -> Fetched[T]:
        def wrap(
            entry: Any,
            source: Literal["cache", "stale"],
            warning: str | None = None,
            refreshing: bool = False,
        ) -> Fetched[T]:
            return Fetched(
                adapter.validate_python(entry.value),
                datetime.fromtimestamp(entry.fetched_at, UTC),
                source,
                warning,
                refreshing,
            )

        entry = await self.store.cache_get(key)
        if entry and entry.fresh and not refresh:
            return wrap(entry, "cache")
        if entry and entry.fresh and refresh and entry.age_seconds < MIN_REFRESH_SECONDS:
            return wrap(entry, "cache", None)
        if cache_only:
            raise CacheMiss(key)
        if swr and not refresh and entry and entry.age_seconds < self.settings.stale_grace:
            # expired but usable: answer now, refresh behind the scenes (one at a time)
            return wrap(entry, "stale", None, self._revalidate(key, ttl, fetch, adapter))

        started = time.time()
        lock = self._flights.setdefault(key, asyncio.Lock())
        async with lock:
            entry = await self.store.cache_get(key)
            if require_live and entry and entry.age_seconds < MIN_REFRESH_SECONDS:
                if entry.fresh:
                    return wrap(entry, "cache")
                raise ActionNotAllowed(
                    f"{key} was read too recently for a fresh check. "
                    f"Wait {max(1, MIN_REFRESH_SECONDS - int(entry.age_seconds))} seconds and try again."
                )
            if not require_live and entry and entry.fresh and entry.fetched_at >= started:
                return wrap(entry, "cache")
            try:
                data = await fetch()
            except UnknownItem:
                raise
            except VoebbError as err:
                await self._on_error(key, err)
                if not require_live and entry and entry.age_seconds < self.settings.stale_grace:
                    return wrap(entry, "stale", str(err))
                raise
            entry = await self.store.cache_put(key, data, ttl)
            self.changed(key)
            return Fetched(data, datetime.fromtimestamp(entry.fetched_at, UTC), "live")

    def _revalidate[T](
        self,
        key: str,
        ttl: float,
        fetch: Callable[[], Awaitable[T]],
        adapter: TypeAdapter[T],
    ) -> bool:
        """Schedule ONE background refresh of ``key`` (stale-while-revalidate). Not when one
        is already running, nor within SWR_RETRY_SECONDS of a failed one - so a page that
        keeps reading a stale key never turns into a request loop. True when a refresh is
        running after this call."""
        if key in self._revalidating:
            return True
        if time.monotonic() < self._revalidate_pause.get(key, 0.0):
            return False

        async def run() -> None:
            BACKGROUND.set(True)  # this task's own context: the poller's budget share
            ok = False
            try:
                fetched = await self._cached(key, ttl, fetch, adapter)
                ok = fetched.source != "stale"  # _cached logged it and fed the breaker
            except (TrafficLimited, VoebbError) as err:
                log.info("background refresh of %s skipped: %s", key, err)
            except Exception:
                log.exception("background refresh of %s failed", key)
            finally:
                self._revalidating.pop(key, None)
                if not ok:
                    self._revalidate_pause[key] = time.monotonic() + SWR_RETRY_SECONDS

        self._revalidating[key] = asyncio.create_task(run(), name=f"revalidate:{key}")
        return True

    async def _on_error(self, key: str, err: VoebbError) -> None:
        log.warning("live fetch for %s failed: %s", key, err)
        if isinstance(err, ParseError | AuthError):
            kind = "parse_error" if isinstance(err, ParseError) else "auth_error"
            await self.store.event(kind, key=key, error=str(err))
            dedupe = (kind, key if isinstance(err, AuthError) else "")
            today = today_berlin()
            if self._alerted.get(dedupe) != today:
                self._alerted = {k: day for k, day in self._alerted.items() if day == today}
                self._alerted[dedupe] = today
                await self.notifier.send(
                    kind,
                    "VÖBB gateway needs attention",
                    f"{type(err).__name__}: {err}",
                )

    # ================================================================== canary

    async def canary(self) -> dict[str, Any]:
        """Read a known search and a known item page live (~5 requests, no cache) and check
        that the parsers still find what they must. A failure is an event + a notification,
        so a VÖBB layout change shows up before someone needs the gateway. Traffic limits
        and network trouble count as 'skipped', not as a failure."""
        s = self.settings
        result: dict[str, Any] = {"at": datetime.now(UTC).timestamp(), "ok": False}
        try:
            self.throttle.check(5, background=True)
            hits = await self.client.search(s.canary_query, limit=10)
            if not any(h.item_id and h.title for h in hits):
                raise ParseError(f"search {s.canary_query!r}: no result with id and title")
            item = await self.client.get_item(s.canary_item)
            if not item.title or not item.copies:
                raise ParseError(f"item {s.canary_item}: no title or no copies")
            if not any(c.branch for c in item.copies):
                raise ParseError(f"item {s.canary_item}: copies without a branch")
            result.update(ok=True, results=len(hits), copies=len(item.copies))
        except (TrafficLimited, NetworkError) as err:
            result.update(skipped=True, error=str(err))
        except VoebbError as err:  # parse errors, unknown item, odd screens
            result.update(error=f"{type(err).__name__}: {err}")
            await self.store.event("canary_failed", error=result["error"])
            await self.notifier.send(
                "canary_failed", "VÖBB gateway: daily check failed", result["error"]
            )
        await self.store.cache_put("canary", result, 30 * 24 * 3600)
        return result

    # ======================================================== branch directory

    async def branch_directory(self, *, refresh: bool = False) -> Fetched[list[BranchInfo]]:
        """VÖBB's 'Kontakt und Standorte' (all branches: hours, service hours, special
        hours, notices). Cached a week; ~3 requests on a miss."""
        return await self._cached(
            "branch_directory",
            self.settings.ttl_branch_directory,
            self.client.branch_directory,
            DIRECTORY,
            refresh=refresh,
        )

    async def cached_branch_directory(self) -> tuple[list[BranchInfo], float] | None:
        """The last directory read, however old (no request), with its fetch time."""
        entry = await self.store.cache_get("branch_directory")
        return (DIRECTORY.validate_python(entry.value), entry.fetched_at) if entry else None

    # =============================================================== catalogue

    async def search(
        self,
        query: str,
        formats: list[Format] | None = None,
        limit: int = 10,
        *,
        scope: str = "",
        pages: int = 1,
        refresh: bool = False,
        cache_only: bool = False,
    ) -> Fetched[list[SearchResult]]:
        """A catalogue search, ``pages`` result pages of 22 hits (capped by
        ``search_max_pages``). Each page is cached on its own (``search:…:p2``), so "Show
        more" only fetches the new page: 2 requests while VÖBB's session still shows the
        page before it, see :meth:`search_cost`. ``scope`` = one branch's search scope: its
        result list's availability then refers to that branch (docs/GAMES.md)."""
        query = " ".join(query.split())
        base = self._search_key(query, formats, scope)
        pages = self._search_pages(pages)
        if pages > 1:  # several page steps: all of them or none (hard rule 4)
            cost = await self.search_cost(query, formats, scope=scope, pages=pages)
            if refresh:
                cost = 3 + 2 * bool(formats) + 2 * (pages - 1)
            if cost and not cache_only:
                self.throttle.check(cost)
        # (one page is one client call: it checks itself, and a refusal falls back to stale)
        extra = {"scope": scope} if scope else {}
        first = await self._cached(
            base,
            self.settings.ttl_search,
            lambda: self.client.search(query, formats, limit=50, **extra),
            RESULTS,
            refresh=refresh,
            cache_only=cache_only,
        )
        parts = [first]
        for number in range(2, pages + 1):
            if len(parts[-1].data) < PAGE_SIZE:
                break  # the previous page was the last one
            parts.append(
                await self._cached(
                    f"{base}:p{number}",
                    self.settings.ttl_search,
                    lambda n=number: self.client.search_page(query, formats, n, scope=scope),
                    RESULTS,
                    refresh=refresh,
                    cache_only=cache_only,
                )
            )
        return _merge_pages(parts, limit)

    async def search_cost(
        self,
        query: str,
        formats: list[Format] | None = None,
        *,
        scope: str = "",
        pages: int = 1,
        walk: bool = False,
    ) -> int:
        """Worst-case VÖBB requests to show ``pages`` result pages now; 0 when all are
        cached. Every page from the first one missing in the cache on is counted.
        ``walk``: assume VÖBB's session no longer shows this list (another search runs
        first), so a missing page means searching again and clicking through."""
        query = " ".join(query.split())
        base = self._search_key(query, formats, scope)
        pages = self._search_pages(pages)
        for number in range(1, pages + 1):
            entry = await self.store.cache_get(base if number == 1 else f"{base}:p{number}")
            if entry is None or not entry.fresh:
                break
            if len(RESULTS.validate_python(entry.value)) < PAGE_SIZE:
                return 0  # a short page is the last one: nothing more to fetch
        else:
            return 0
        fmt = 2 if formats else 0
        if number == 1:
            first = 3 + fmt
        elif walk:
            first = 3 + fmt + 2 * (number - 1)
        else:
            first = self.client.search_page_cost(query, formats, number, scope=scope)
        return first + 2 * (pages - number)

    async def search_in(
        self,
        query: str,
        formats: list[Format] | None,
        scopes: list[str],
        *,
        pages: int = 1,
    ) -> dict[str, Fetched[list[SearchResult]]]:
        """The same search scoped to each of ``scopes`` (caller caps the number), every
        list's availability for its branch. The budget is checked for all of them first.
        The scope whose list VÖBB's session still shows goes first (2 requests a page)."""
        costs = {
            s: await self.search_cost(query, formats, scope=s, pages=pages, walk=True)
            for s in scopes
        }
        near = {s: await self.search_cost(query, formats, scope=s, pages=pages) for s in scopes}
        order = sorted(scopes, key=lambda s: near[s] >= costs[s])  # stable
        total = sum(near[s] if i == 0 else costs[s] for i, s in enumerate(order))
        if total:
            self.throttle.check(total)
        out = {}
        for s in order:
            out[s] = await self.search(query, formats, PAGE_SIZE * pages, scope=s, pages=pages)
        return {s: out[s] for s in scopes}

    def _search_pages(self, pages: int) -> int:
        return max(1, min(pages, self.settings.search_max_pages))

    @staticmethod
    def _search_key(query: str, formats: list[Format] | None, scope: str) -> str:
        fmt_key = ",".join(sorted(f.name for f in formats or []))
        key = f"search:{query.casefold()}:{fmt_key}"
        return f"{key}:@{scope}" if scope else key

    async def peek_item(self, item_id: str) -> ItemDetail | None:
        """A fresh cached item page, or None - never asks VÖBB."""
        entry = await self.store.cache_get(f"item:{item_id}")
        return ITEM.validate_python(entry.value) if entry and entry.fresh else None

    async def item(
        self,
        item_id: str,
        *,
        refresh: bool = False,
        swr: bool = False,
        cache_only: bool = False,
        require_live: bool = False,
    ) -> Fetched[ItemDetail]:
        async def fetch() -> ItemDetail:
            detail = await self.client.get_item(item_id)
            await record_shelf_returns(self, item_id, detail.copies)
            return detail

        return await self._cached(
            f"item:{item_id}",
            self.settings.ttl_item,
            fetch,
            ITEM,
            refresh=refresh or require_live,
            swr=swr,
            cache_only=cache_only,
            require_live=require_live,
        )

    async def cached_item(self, item_id: str) -> Fetched[ItemDetail] | None:
        """Last item page and its fetch time, including expired entries. Never fetches."""
        entry = await self.store.cache_get(f"item:{item_id}")
        if entry is None:
            return None
        try:
            detail = ITEM.validate_python(entry.value)
        except ValueError:
            return None
        return Fetched(
            detail,
            datetime.fromtimestamp(entry.fetched_at, UTC),
            "cache" if entry.fresh else "stale",
        )

    async def wishes_at(self, branch: str, *, reader: str = "") -> dict[str, Any]:
        """Find the household's wishes at a site. Misses are personal to the chosen reader."""
        branch = branch.strip()
        if not branch:
            raise ValueError("give the branch you plan to visit")
        return await wishes_at(self, branch, self.resolve_reader(reader))

    async def not_on_shelf(self, reader: str, record_id: str, branch: str) -> dict[str, Any]:
        """Check the item interactively within the refresh guard, then record the shelf miss."""
        reader = self.resolve_reader(reader)
        item_id = _record_id(record_id)
        places = self.places or Places(self.settings, self.store)
        cached = await self.cached_item(item_id)
        branch = await shelf_branch(self, branch, places, cached.data.copies if cached else ())
        key = miss_key(reader, item_id, branch)
        async with self._flights.setdefault(key, asyncio.Lock()):
            miss = await self.store.cache_get(key)
            fetched = await self.cached_item(item_id) if miss and miss.fresh else None
            if fetched is None:
                token = BACKGROUND.set(False)
                try:
                    fetched = await self.item(item_id, require_live=True)
                finally:
                    BACKGROUND.reset(token)
                miss = await self.store.cache_put(
                    key, fetched.fetched_at.timestamp(), self.settings.shelf_miss_minutes * 60
                )
            checked_at = fetched.fetched_at.timestamp()
            miss_check = miss.fetched_at if miss.value is True else miss.value
            if checked_at < miss_check:
                fetched = replace(
                    fetched,
                    source="stale",
                    warning="the item page has not refreshed since the miss",
                )

        detail = fetched.data
        copies = await shelf_copy_views(self, reader, item_id, detail.copies)
        alternatives = {
            c.branch: c
            for c in reversed(copies)
            if c.available
            and not c.not_on_shelf
            and not is_magazin(c)
            and not same_branch(c.branch, branch)
        }
        if checked_at >= miss_check:
            split = split_available(
                tuple(alternatives),
                self.reader_branches(reader),
                lambda other: places.distance_between(branch, other),
            )
            next_branch = next(iter(split.mine + split.other), None)
        else:
            next_branch = None
        return {
            "reader": reader,
            "item_id": item_id,
            "branch": branch,
            "url": detail.url or item_url(item_id),
            "checked_at": checked_at,
            "source": fetched.source,
            "warning": fetched.warning,
            "miss_expires_at": miss.expires_at,
            "copies": copies,
            "next_branch": next_branch,
            "next_copy": alternatives.get(next_branch),
        }

    # ================================================================= account

    async def peek_account(self, account: str = "") -> Account | None:
        """A fresh cached account, or None without making a network request."""
        entry = await self.store.cache_get(f"account:{self.resolve(account)}")
        return ACCOUNT.validate_python(entry.value) if entry and entry.fresh else None

    async def cached_account(self, account: str) -> Account | None:
        """Read a pre-check account snapshot, including expired entries."""
        entry = await self.store.cache_get(f"account:{self.resolve(account)}")
        return ACCOUNT.validate_python(entry.value) if entry else None

    async def account(
        self,
        account: str = "",
        *,
        refresh: bool = False,
        swr: bool = False,
        require_live: bool = False,
        cache_only: bool = False,
    ) -> Fetched[Account]:
        name = self.resolve(account)
        client = self.client_for(name)

        async def fetch() -> Account:
            data = await client.account()
            if (
                require_live
                and data.summary.loans is not None
                and data.summary.loans > len(data.loans)
            ):
                return data  # Missing rows are insufficient evidence of returned loans.
            returned = await self.store.history_record(
                name,
                [
                    {
                        "barcode": loan.barcode,
                        "title": loan.title,
                        "author": loan.author,
                        "media_type": loan.media_type,
                        "library": loan.library,
                    }
                    for loan in data.loans
                ],
            )
            if returned:
                await self._loans_returned(name, returned)
            return data

        return await self._cached(
            f"account:{name}",
            self.settings.ttl_account,
            fetch,
            ACCOUNT,
            refresh=refresh or require_live,
            swr=swr,
            require_live=require_live,
            cache_only=cache_only,
        )

    async def _loans_returned(self, account: str, rows: list[dict[str, Any]]) -> None:
        """Loans gone since the last read: returned and registered by the library. One
        event + notification per account read (docs/HOME_ASSISTANT.md, ``loans_returned``)."""
        titles = [r["title"] for r in rows]
        await self.store.event("loans_returned", account=account, titles=titles)
        count = len(titles)
        await self.notifier.send(
            "loans_returned",
            f"VÖBB: {count} {'loan' if count == 1 else 'loans'} returned"
            f"{self.title_suffix(account)}",
            "\n".join(titles),
            titles=titles,
            **self.who(account),
        )

    async def all_accounts(
        self, *, refresh: bool = False, swr: bool = False
    ) -> dict[str, Fetched[Account] | VoebbError]:
        """Every configured card, one after the other (never in parallel: each may log in).
        A failing card does not hide the others - its entry is the error."""
        out: dict[str, Fetched[Account] | VoebbError] = {}
        for name in self.settings.account_configs:
            try:
                out[name] = await self.account(name, refresh=refresh, swr=swr)
            except VoebbError as err:
                out[name] = err
        return out

    async def return_check(self, branch: str, jobs: JobRunner, *, origin: str = "") -> Job:
        """Start a tracked refresh and compare the household's loans against its return plan."""
        branch = branch.strip()
        if not branch:
            raise ValueError("give the branch where you returned the loans")
        if not self.settings.has_credentials:
            raise AuthError("no VÖBB cards configured for the return check")
        return await start_return_check(self, jobs, branch, origin=origin)

    async def last_return_check(self, branch: str) -> dict[str, Any] | None:
        return await last_return_check(self, branch)

    async def queue_due_return_check(self, jobs: JobRunner) -> Job | None:
        return await queue_due_return_check(self, jobs)

    async def renew(
        self, barcodes: list[str] | None, account: str = "", *, dry_run: bool = True
    ) -> list[RenewResult]:
        """dry_run=True only asks VÖBB whether renewal is possible."""
        name = self.resolve(account)
        if not dry_run and not self.settings.allow_renew_for(name):
            raise ActionNotAllowed(f"renewing is disabled for {name!r} (VOEBB_ALLOW_RENEW=false)")
        results = await self.client_for(name).renew(barcodes, check_only=dry_run)
        if not dry_run:
            await self.expire(f"account:{name}")  # next read is live
            await self.store.event(
                "renewed",
                account=name,
                results=[
                    {"barcode": r.barcode, "success": r.success, "due": r.due_date} for r in results
                ],
            )
        return results

    # ========================================================== pickup & orders

    @property
    def fees(self) -> Fees:
        s = self.settings
        return Fees(s.fee_holding, s.fee_transport, s.fee_return_transport, s.fee_home_delivery)

    async def pickup_plan(
        self, item_id: str, account: str = "", *, refresh: bool = False
    ) -> tuple[Fetched[ItemDetail], list[PickupOption]]:
        name = self.resolve(account)
        fetched = await self.item(item_id, refresh=refresh)
        options = plan_pickup(
            fetched.data,
            self.settings.branches_for(name),
            self.fees,
            allow_home_delivery=self.settings.allow_home_delivery,
        )
        return fetched, options

    async def reservations(
        self, account: str = "", *, refresh: bool = False
    ) -> Fetched[list[Reservation]]:
        name = self.resolve(account)
        return await self._cached(
            f"reservations:{name}",
            self.settings.ttl_account,
            self.client_for(name).reservations,
            RESERVATIONS,
            refresh=refresh,
        )

    async def order_item(
        self, item_id: str, pickup_branch: str = "", account: str = "", *, dry_run: bool = True
    ) -> dict[str, Any]:
        """Order/reserve a title on one person's card. dry_run=True never submits the final
        confirmation.

        Guards (enforced here, not just in prompts): opt-in setting (per account), per-order
        fee cap, daily order cap (for the whole household), duplicate check against the
        person's current loans.
        """
        s = self.settings
        name = self.resolve(account)
        client = self.client_for(name)
        if not dry_run:
            self._require_ordering(name)
        fetched, options = await self.pickup_plan(item_id, name)
        if not dry_run and fetched.source == "stale":
            raise ActionNotAllowed("could not check current availability for this order")
        pickup_branch = pickup_branch.strip().casefold()
        orderable = [o for o in options if o.needs_order]
        if not orderable:
            raise ActionNotAllowed("no orderable copy found for this title")
        if pickup_branch:
            exact = [o for o in orderable if self._order_destination(o).casefold() == pickup_branch]
            matches = exact or [
                o for o in orderable if pickup_branch in self._order_destination(o).casefold()
            ]
            if len(matches) != 1:
                raise ActionNotAllowed("the requested pickup branch must match one order option")
            option = matches[0]
        else:
            option = orderable[0]
        destination = self._order_destination(option)
        if option.kind == "home_delivery" and not s.allow_home_delivery:
            raise ActionNotAllowed("home delivery is disabled (VOEBB_ALLOW_HOME_DELIVERY=false)")
        if option.fee > s.max_order_fee:
            raise ActionNotAllowed(
                f"this option costs {option.fee:.2f} €, above the limit of {s.max_order_fee:.2f} € "
                "(VOEBB_MAX_ORDER_FEE)"
            )
        result: dict[str, Any] = {
            "dry_run": dry_run,
            "account": name,
            "option": option,
            "expected_fee": option.fee,
        }
        try:
            current = await self._order_account(name, fetched.data.title, dry_run=dry_run)
        except (AuthError, ActionNotAllowed):
            raise
        except VoebbError as err:
            if not dry_run:
                raise
            result["warning"] = f"could not check current loans: {err}"
        if dry_run:
            try:
                preview: OrderPreview = await client.order(item_id, destination, confirm=False)
                result["preview"] = preview
            except VoebbError as err:  # NotSupportedYet until M4 is captured
                result["preview"] = None
                result["note"] = (
                    f"VÖBB confirmation page not available: {err}. Fee is our estimate."
                )
            return result
        result.update(
            await self._submit_order(
                name, fetched.data, destination, option.fee, option.kind, current
            )
        )
        return result

    @staticmethod
    def _order_destination(option: PickupOption) -> str:
        return HOME_DELIVERY if option.kind == "home_delivery" else option.pickup_branch

    def magazin_copy(self, detail: ItemDetail, near: str = "") -> Copy | None:
        """An available Magazin copy at the requested site, or anywhere if omitted."""
        copies = [c for c in detail.copies if c.available and is_magazin(c)]
        if near:
            copies = [c for c in copies if site_of(c.branch) == site_of(near)]
        return copies[0] if copies else None

    async def order_magazin(
        self, item_id: str, account: str = "", near: str = "", *, dry_run: bool = True
    ) -> dict[str, Any]:
        """Order a Magazin copy to the pickup shelf of its own library ("Bereitstellung"):
        no transport, no Express - expected fee 0 €. dry_run=True only checks the guards
        from cached data (no VÖBB request); the real order is one VÖBB order flow, its final
        POST never retried. Same guards as order_item: opt-in per card, daily cap,
        duplicate check against current loans."""
        s = self.settings
        name = self.resolve(account)
        if dry_run:
            detail = await self.peek_item(item_id)
        else:
            self._require_ordering(name)
            fetched = await self.item(item_id, refresh=True)
            if fetched.source == "stale":
                raise ActionNotAllowed("could not check current availability for this order")
            detail = fetched.data
        if detail is None:
            raise ActionNotAllowed("check this title's availability before ordering")
        copy = self.magazin_copy(detail, near)
        if copy is None:
            raise ActionNotAllowed("no Magazin copy of this title is available right now")
        pickup = magazin_pickup(copy)
        result: dict[str, Any] = {
            "dry_run": dry_run,
            "account": name,
            "item_id": item_id,
            "title": detail.title,
            "item_copy": copy,
            "pickup": pickup,
            "expected_fee": 0.0,
            "allowed": s.allow_order_for(name),
        }
        current = await self._order_account(name, detail.title, dry_run=dry_run, cache_only=dry_run)
        result["orders_today"] = await self.orders_today()
        if dry_run:
            return result
        result.update(await self._submit_order(name, detail, pickup, 0.0, "magazin", current))
        return result

    def _require_ordering(self, account: str) -> None:
        if not self.settings.allow_order_for(account):
            raise ActionNotAllowed(
                f"ordering is disabled for {account!r} (VOEBB_ALLOW_ORDER=false)"
            )

    @staticmethod
    def _order_day_start() -> float:
        return datetime.now(BERLIN).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    async def orders_today(self) -> int:
        return await self.store.order_count(self._order_day_start())

    async def item_orders_today(self, item_id: str) -> list[dict[str, Any]]:
        """Today's orders of one record (any card): placed, pending or unverified."""
        return await self.store.orders_of_item(self._order_day_start(), item_id)

    async def _order_account(
        self, name: str, title: str, *, dry_run: bool, cache_only: bool = False
    ) -> Account | None:
        if cache_only:
            current = await self.peek_account(name)
        else:
            fetched = await self.account(name, refresh=not dry_run)
            if fetched.source == "stale" and not dry_run:
                raise ActionNotAllowed("could not check current loans for this order")
            current = fetched.data
        if current and any(loan.title.casefold() == title.casefold() for loan in current.loans):
            raise ActionNotAllowed("this card already has this title on loan")
        return current

    async def _submit_order(
        self, name: str, detail: ItemDetail, pickup: str, fee: float, kind: str, current: Account
    ) -> dict[str, Any]:
        client = self.client_for(name)
        event_id = await self.store.reserve_order(
            self._order_day_start(),
            self.settings.max_orders_per_day,
            account=name,
            item_id=detail.item_id,
            pickup=pickup,
            fee=fee,
            order=kind,
            title=detail.title,
            media=detail.media_type,
            isbn=detail.isbn,
        )
        if event_id is None:
            if await self.orders_today() >= self.settings.max_orders_per_day:
                raise ActionNotAllowed(
                    f"daily order limit of {self.settings.max_orders_per_day} reached"
                )
            raise ActionNotAllowed("this card already attempted an order for this title today")
        try:
            placed = await client.order(detail.item_id, pickup, confirm=True)
        except OrderOutcomeUnknown as err:
            placed = OrderPreview(detail.item_id, detail.title, pickup, message=str(err))
        except VoebbError:
            await self.store.finish_order(event_id, "order_refused", verified=False)
            raise
        # The page after "Weiter" has not been captured yet (ROADMAP M4), so the wording
        # check rarely fires; more orders/reservations/Bereitstellungen than in the account
        # read just before the POST confirm any kind of order.
        verified = placed.placed or (
            current is not None and self._order_counters_increased(current, placed)
        )
        outcome = "ordered" if verified else "order_unknown"
        message = placed.message
        if not verified:
            message = "VÖBB did not confirm the order. Check your account before ordering again."
            placed = replace(placed, message=message)
        await self.store.finish_order(event_id, outcome, verified=verified)
        await self.expire(f"account:{name}")
        await self.expire(f"reservations:{name}")
        if verified:
            with suppress(Exception):
                await self.notifier.send(
                    "ordered",
                    f"VÖBB order placed ({self.display_name(name)})",
                    f"{detail.title} -> {placed.pickup_branch}",
                    item_id=detail.item_id,
                    fee=placed.fee if placed.fee is not None else fee,
                    **self.who(name),
                )
        return {"verified": verified, "message": message, "preview": placed}

    @staticmethod
    def _order_counters_increased(current: Account, placed: OrderPreview) -> bool:
        if placed.summary is None:
            return False
        fields = ("orders", "reservations", "ready_for_pickup")
        comparable = [
            (getattr(current.summary, key), getattr(placed.summary, key)) for key in fields
        ]
        return (
            sum(
                after - before
                for before, after in comparable
                if before is not None and after is not None
            )
            > 0
        )

    async def reading_history(self, limit: int = 100, account: str = "") -> list[dict[str, Any]]:
        return await self.store.history(self.resolve(account), limit)

    # ============================================================= watched games

    async def watch_game(
        self, record_id: str, reader: str = "", *, notify: bool = True, dry_run: bool = False
    ) -> dict[str, Any]:
        """Validate a catalogue record and start watching it, using its current state as baseline."""
        reader = self.resolve_reader(reader)
        item_id = _record_id(record_id)
        async with self._flights.setdefault(f"watch:{item_id}", asyncio.Lock()):
            fetched = await self._watched_item(item_id)
            if fetched.source == "stale":
                raise NetworkError(fetched.warning or "game availability could not be refreshed")
            detail = fetched.data
            kind = game_kind(detail.media_type, detail.title)
            if not kind:
                raise ValueError(f"{item_id}: the catalogue record is not a game")
            created = None
            if not dry_run:
                self.resolve_reader(reader)  # the reader may have been deleted during the fetch
                created = await self.store.watch_game(
                    reader, item_id, detail.title, kind, notify, _game_branch_state(detail.copies)
                )
                self.changed(f"watched_games:{reader}")
            return {
                **self._watched_game_view(reader, item_id, detail, fetched.fetched_at.timestamp()),
                "title": detail.title,
                "kind": kind,
                "notify": notify,
                "created_at": created,
                "dry_run": dry_run,
            }

    async def unwatch_game(
        self, record_id: str, reader: str = "", *, dry_run: bool = False
    ) -> dict[str, Any]:
        reader = self.resolve_reader(reader)
        item_id = _record_id(record_id)
        async with self._flights.setdefault(f"watch:{item_id}", asyncio.Lock()):
            if dry_run:
                found = await self.store.watched_games(reader=reader, item_id=item_id)
                return {"dry_run": True, "would_remove": bool(found)}
            removed = await self.store.unwatch_game(reader, item_id)
            if removed:
                self.changed(f"watched_games:{reader}")
            return {"dry_run": False, "removed": removed}

    async def list_watched_games(
        self, reader: str = "", *, refresh: bool = False
    ) -> dict[str, Any]:
        """Show the last item page for each watch. A requested refresh is capped per round."""
        reader = self.resolve_reader(reader)
        errors = await self.check_watched_games(reader=reader, refresh=True) if refresh else {}
        games = []
        for row in await self.store.watched_games(reader=reader):
            entry = await self.store.cache_get(f"item:{row['item_id']}")
            games.append(
                {
                    **{k: row[k] for k in ("title", "kind", "notify", "created_at")},
                    **self._watched_game_view(
                        reader,
                        row["item_id"],
                        ITEM.validate_python(entry.value) if entry else None,
                        entry.fetched_at if entry else None,
                    ),
                }
            )
        as_of = min((g["checked_at"] for g in games if g["checked_at"]), default=None)
        return {
            "reader": reader,
            "as_of": as_of,
            "count": len(games),
            "games": games,
            "errors": errors,
        }

    def _watched_game_view(
        self, reader: str, item_id: str, detail: ItemDetail | None, checked_at: float | None
    ) -> dict[str, Any]:
        copies = detail.copies if detail else ()
        preferred = self.reader_branches(reader)
        local = [c for c in copies if is_preferred(c.branch, preferred)]
        all_lent = bool(copies) and all(c.lent for c in copies)
        return {
            "reader": reader,
            "item_id": item_id,
            "url": (detail.url if detail else "") or item_url(item_id),
            "on_shelf": [c for c in local if c.available and not is_magazin(c)],
            "earliest_due_date": min((c.due_date for c in copies if c.due_date), default=None)
            if all_lent
            else None,
            "outside_copies": len(copies) - len(local) if detail else None,
            "checked_at": datetime.fromtimestamp(checked_at, UTC)
            if checked_at is not None
            else None,
            "stale": checked_at is None
            or time.time() - checked_at >= self.settings.ttl_watched_game,
        }

    async def _watched_item(self, item_id: str, *, refresh: bool = False) -> Fetched[ItemDetail]:
        entry = await self.store.cache_get(f"item:{item_id}")
        if not refresh and entry and entry.age_seconds < self.settings.ttl_watched_game:
            return Fetched(
                ITEM.validate_python(entry.value),
                datetime.fromtimestamp(entry.fetched_at, UTC),
                "cache",
            )
        return await self.item(item_id, refresh=True)

    async def check_watched_games(
        self, *, reader: str | None = None, refresh: bool = False
    ) -> dict[str, str]:
        """Check the oldest watches first, sharing one item fetch across readers."""
        age = MIN_REFRESH_SECONDS if refresh else self.settings.game_watch_interval_minutes * 60
        before = time.time() - age
        limit = self.settings.game_watch_max_per_round
        errors: dict[str, str] = {}
        for item_id in await self.store.watched_games_due(before, limit, reader):
            async with self._flights.setdefault(f"watch:{item_id}", asyncio.Lock()):
                rows = await self.store.watched_games(item_id=item_id)
                if not any(
                    (reader is None or row["account"] == reader)
                    and row["last_attempt_at"] <= before
                    for row in rows
                ):
                    continue
                await self.store.watched_game_attempt(item_id)
                try:
                    fetched = await self._watched_item(item_id, refresh=refresh)
                except TrafficLimited as err:
                    errors[item_id] = str(err)
                    break
                except VoebbError as err:
                    errors[item_id] = str(err)
                    continue
                if fetched.source == "stale":
                    errors[item_id] = fetched.warning or "game availability could not be refreshed"
                    break
                await self._watched_game_changes(rows, fetched.data)
        return errors

    async def _watched_game_changes(self, rows: list[dict[str, Any]], detail: ItemDetail) -> None:
        state = _game_branch_state(detail.copies)
        for row in rows:
            reader, before = row["account"], row["branch_state"]
            known = {
                b: before.get(b) if available is None else available
                for b, available in state.items()
            }
            await self.store.watched_game_state(reader, row["item_id"], known)
            if not row["notify"]:
                continue
            preferred = self.reader_branches(reader)
            for branch, available in state.items():
                if not available or before.get(branch) or not is_preferred(branch, preferred):
                    continue
                copy = next(
                    c
                    for c in detail.copies
                    if c.branch == branch and c.available and not is_magazin(c)
                )
                payload = {
                    "reader": reader,
                    **self.who(reader),
                    "item_id": row["item_id"],
                    "branch": branch,
                    "shelf_mark": copy.shelf_mark,
                    "url": detail.url or item_url(row["item_id"]),
                }
                title = detail.title or row["title"]
                await self.store.event("game_available", title=title, **payload)
                await self.notifier.send(
                    "game_available",
                    title,
                    f"On the shelf at {branch} ({copy.shelf_mark})",
                    **payload,
                )

    # ================================================================ wishlist

    async def wishlist(self, account: str = "") -> list[WishlistEntry]:
        """One person's wishlist; ``account="all"`` = everyone's."""
        if account.strip().casefold() == "all":
            return await self.store.wishlist_all(None)
        return await self.store.wishlist_all(self.resolve_reader(account))

    async def wishlist_add(
        self,
        item_id: str,
        account: str = "",
        *,
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
        series: str = "",
        series_number: int | None = None,
    ) -> WishlistEntry:
        """``branches``: only alert for these; None = the reader's preferred branches (like
        the web app), [] = any branch in Berlin."""
        reader = self.resolve_reader(account)
        entry = await self.store.wishlist_add(
            reader,
            item_id.strip(),
            title=title,
            author=author,
            note=note,
            branches=self.reader_branches(reader) if branches is None else branches,
            **_series_of(title, series, series_number),
        )
        self.changed(f"wishlist:{reader}")
        return entry

    async def wishlist_add_book(
        self,
        account: str = "",
        *,
        isbn: str = "",
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
        series: str = "",
        series_number: int | None = None,
    ) -> WishlistEntry:
        """Wish for a book known only from metadata (Discover). The VÖBB record is looked
        up later by DiscoveryService.resolve_wishlist (one catalogue search). ``branches``
        as in :meth:`wishlist_add`."""
        if not (isbn or title):
            raise ValueError("Give an ISBN or a title.")
        if isbn and not normalize(isbn):
            raise ValueError(f"not a valid ISBN: {isbn!r}")
        key = pending_key(isbn=isbn, title=title, author=author)
        reader = self.resolve_reader(account)
        entry = await self.store.wishlist_add(
            reader,
            key,
            title=title,
            author=author,
            note=note,
            branches=self.reader_branches(reader) if branches is None else branches,
            **_series_of(title, series, series_number),
        )
        self.changed(f"wishlist:{reader}")
        return entry

    async def wishlist_remove(self, item_id: str, account: str = "") -> bool:
        reader = self.resolve_reader(account)
        removed = await self.store.wishlist_remove(reader, item_id.strip())
        if removed:
            self.changed(f"wishlist:{reader}")
        return removed

    async def wishlist_check(
        self, entry: WishlistEntry, *, refresh: bool = False
    ) -> WishlistEntry | None:
        """Check one wishlist item live (or from a fresh cache) and alert on
        'became available'. Called by the poller, one item per tick, and by "Check now"
        (``refresh``: ask VÖBB even when the cached item page is still fresh)."""
        if entry.pending:  # no VÖBB record yet - DiscoveryService.resolve_wishlist finds it
            return entry
        try:
            fetched = await self.item(entry.item_id, refresh=refresh)
            if fetched.source == "stale":
                raise NetworkError(fetched.warning or "item availability could not be refreshed")
        except VoebbError as err:
            _, after = await self.store.wishlist_record_check(
                entry.account, entry.item_id, available=None, branches=[], error=str(err)
            )
            self.changed(f"wishlist:{entry.account}")
            return after
        detail = fetched.data
        branches = detail.available_branches
        if entry.branches:  # only branches the user cares about (same rule as favourites)
            branches = [b for b in branches if is_preferred(b, entry.branches)]
        before, after = await self.store.wishlist_record_check(
            entry.account, entry.item_id, available=bool(branches), branches=branches
        )
        self.changed(f"wishlist:{entry.account}")
        if before and after and after.available and not before.available:
            title = detail.title or entry.title or entry.item_id
            await self.store.event(
                "wishlist_available",
                account=entry.account,
                item_id=entry.item_id,
                branches=branches,
            )
            await self.notifier.send(
                "wishlist_available",
                f"📚 Available at VÖBB{self.title_suffix(entry.account)}",
                f"{title} is on the shelf at: {', '.join(branches)}",
                item_id=entry.item_id,
                branches=branches,
                url=detail.url,
                **self.who(entry.account),
            )
        return after

    def title_suffix(self, account: str) -> str:
        """' for Anna' in notification titles - only when several people share the gateway."""
        if len(self.readers_by_id) > 1:
            return f" for {self.display_name(account)}"
        return ""

    # ================================================================== status

    async def accounts_info(self) -> list[dict[str, Any]]:
        """Configured people with what the cache knows - no live request."""
        out = []
        for name in self.account_names:
            cfg = self.settings.account_configs.get(name)
            entry = await self.store.cache_get(f"account:{name}")
            info: dict[str, Any] = {
                "name": name,
                "display_name": self.display_name(name),
                "default": name == self.settings.default_account,
                "card_configured": cfg is not None,
                "preferred_branches": self.settings.branches_for(name),
                "cache_age_minutes": int(entry.age_seconds // 60) if entry else None,
            }
            if entry:
                data = ACCOUNT.validate_python(entry.value)
                info["loans"] = len(data.loans)
                info["next_due"] = data.next_due
                info["card_valid_until"] = data.summary.card_valid_until
            out.append(info)
        return out

    async def status(self) -> dict[str, Any]:
        stats = self.throttle.stats()
        ages = {}
        for name in self.settings.account_configs:
            entry = await self.store.cache_get(f"account:{name}")
            ages[name] = int(entry.age_seconds // 60) if entry else None
        return {
            "requests_today": stats.used,
            "background_today": stats.background_used,
            "daily_budget": stats.budget,
            # past days, newest first: watch this for a week before tuning TTLs / polls
            "requests_by_day": [
                {"day": d, "requests": u, "background": b} for d, u, b in reversed(stats.history)
            ],
            "remaining": stats.remaining,
            "background_limit": stats.background_limit,
            "circuit_open": stats.circuit_open,
            "paused_until": stats.open_until,
            "last_request_at": stats.last_request_at,
            # how fast voebb.de answers: the last requests since the gateway started
            "latency_ms": {
                "median": _ms(stats.latency_median),
                "p95": _ms(stats.latency_p95),
                "samples": stats.latency_samples,
            },
            "started_at": STARTED_AT,
            "uptime_seconds": int((datetime.now(UTC) - STARTED_AT).total_seconds()),
            "account_cache_age_minutes": ages.get(self.settings.default_account),
            "accounts": ages,
            "credentials_configured": self.settings.has_credentials,
            "notifications": self.notifier.enabled,
            "recent_events": await self.store.recent_events(10),
            "canary": (c.value if (c := await self.store.cache_get("canary")) else None),
        }


def _record_id(record_id: str) -> str:
    record_id = record_id.strip()
    if not record_id.isascii() or not record_id.isalnum():
        raise ValueError("give a VÖBB catalogue record id")
    return record_id


def _game_branch_state(copies: tuple[Copy, ...]) -> dict[str, bool | None]:
    state: dict[str, bool | None] = {}
    for copy in copies:
        available = False if is_magazin(copy) else copy.available
        if copy.branch not in state or (not state[copy.branch] and available is not None):
            state[copy.branch] = available
    return state


def _series_of(title: str, series: str, number: int | None) -> dict[str, Any]:
    """A wish's series: as given (Series page), else read from a VÖBB title
    ("Woodwalkers. - [Band 5]. Feindliche Spuren")."""
    if not series and (part := parse_series_title(title)):
        series, number = part.series, part.number
    return {"series": series.strip()[:200], "series_number": number if series else None}


def _ms(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds * 1000)
