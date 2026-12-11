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
    BranchInfo,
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

from .config import Settings
from .notify import Notifier
from .pickup import Fees, PickupOption, is_preferred, plan_pickup
from .store import Store, WishlistEntry, pending_key

log = logging.getLogger(__name__)

MIN_REFRESH_SECONDS = 120  # a forced refresh within this window returns the cache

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

    @property
    def age_minutes(self) -> int:
        return int((datetime.now(UTC) - self.fetched_at).total_seconds() // 60)

    def describe(self) -> str:
        when = self.fetched_at.astimezone().strftime("%Y-%m-%d %H:%M")
        text = f"data as of {when} ({self.source}, {self.age_minutes} min old)"
        return f"{text}. WARNING: {self.warning}" if self.warning else text


class ActionNotAllowed(Exception):
    """A write action is disabled in the gateway settings."""


class UnknownAccount(ValueError):
    """An account name that is not configured (VOEBB_ACCOUNTS)."""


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
    _flights: dict[str, asyncio.Lock] = field(default_factory=dict)
    _alerted: set[str] = field(default_factory=set)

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
        cfg = self.settings.account_configs.get(account)
        return cfg.display_name if cfg else account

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

    async def peek_item(self, item_id: str) -> ItemDetail | None:
        """A fresh cached item page, or None - never asks VÖBB."""
        entry = await self.store.cache_get(f"item:{item_id}")
        return ITEM.validate_python(entry.value) if entry and entry.fresh else None

    async def item(self, item_id: str, *, refresh: bool = False) -> Fetched[ItemDetail]:
        return await self._cached(
            f"item:{item_id}",
            self.settings.ttl_item,
            lambda: self.client.get_item(item_id),
            ITEM,
            refresh=refresh,
        )

    # ================================================================= account

    async def account(self, account: str = "", *, refresh: bool = False) -> Fetched[Account]:
        name = self.resolve(account)
        client = self.client_for(name)

        async def fetch() -> Account:
            data = await client.account()
            await self.store.history_record(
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
            return data

        return await self._cached(
            f"account:{name}", self.settings.ttl_account, fetch, ACCOUNT, refresh=refresh
        )

    async def all_accounts(
        self, *, refresh: bool = False
    ) -> dict[str, Fetched[Account] | VoebbError]:
        """Every configured card, one after the other (never in parallel: each may log in).
        A failing card does not hide the others - its entry is the error."""
        out: dict[str, Fetched[Account] | VoebbError] = {}
        for name in self.settings.account_configs:
            try:
                out[name] = await self.account(name, refresh=refresh)
            except VoebbError as err:
                out[name] = err
        return out

    async def renew(
        self, barcodes: list[str] | None, account: str = "", *, dry_run: bool = True
    ) -> list[RenewResult]:
        """dry_run=True only asks VÖBB whether renewal is possible."""
        name = self.resolve(account)
        if not dry_run and not self.settings.allow_renew_for(name):
            raise ActionNotAllowed(f"renewing is disabled for {name!r} (VOEBB_ALLOW_RENEW=false)")
        results = await self.client_for(name).renew(barcodes, check_only=dry_run)
        if not dry_run:
            await self.store.cache_expire(f"account:{name}")  # next read is live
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
        branches = s.branches_for(name)
        _, options = await self.pickup_plan(item_id, name)
        pickup_branch = pickup_branch or (branches[0] if branches else "")
        orderable = [o for o in options if o.needs_order]
        option = next(
            (
                o
                for o in orderable
                if pickup_branch and pickup_branch.casefold() in o.pickup_branch.casefold()
            ),
            orderable[0] if orderable else None,
        )
        if option is None:
            raise ActionNotAllowed("no orderable copy found for this title")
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
            current = (await self.account(name)).data
            title = (await self.item(item_id)).data.title.casefold()
            if any(loan.title.casefold() == title for loan in current.loans):
                raise ActionNotAllowed("you already have this title on loan")
        except (AuthError, ActionNotAllowed):
            raise
        except VoebbError as err:
            result["warning"] = f"could not check current loans: {err}"
        if dry_run:
            try:
                preview: OrderPreview = await client.order(
                    item_id, option.pickup_branch, confirm=False
                )
                result["preview"] = preview
            except VoebbError as err:  # NotSupportedYet until M4 is captured
                result["preview"] = None
                result["note"] = (
                    f"VÖBB confirmation page not available: {err}. Fee is our estimate."
                )
            return result
        if not s.allow_order_for(name):
            raise ActionNotAllowed(f"ordering is disabled for {name!r} (VOEBB_ALLOW_ORDER=false)")
        since = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        if await self.store.count_events("ordered", since) >= s.max_orders_per_day:
            raise ActionNotAllowed(f"daily order limit of {s.max_orders_per_day} reached")
        placed = await client.order(item_id, option.pickup_branch, confirm=True)
        await self.store.cache_expire(f"reservations:{name}")
        await self.store.event(
            "ordered", account=name, item_id=item_id, pickup=option.pickup_branch, fee=option.fee
        )
        await self.notifier.send(
            "ordered",
            f"VÖBB order placed ({self.display_name(name)})",
            f"{placed.title} -> {placed.pickup_branch or 'home'}",
            item_id=item_id,
            fee=placed.fee or option.fee,
            **self.who(name),
        )
        result["preview"] = placed
        return result

    async def reading_history(self, limit: int = 100, account: str = "") -> list[dict[str, Any]]:
        return await self.store.history(self.resolve(account), limit)

    # ================================================================ wishlist

    async def wishlist(self, account: str = "") -> list[WishlistEntry]:
        """One person's wishlist; ``account="all"`` = everyone's."""
        if account.strip().casefold() == "all":
            return await self.store.wishlist_all(None)
        return await self.store.wishlist_all(self.resolve(account))

    async def wishlist_add(
        self,
        item_id: str,
        account: str = "",
        *,
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
    ) -> WishlistEntry:
        return await self.store.wishlist_add(
            self.resolve(account),
            item_id.strip(),
            title=title,
            author=author,
            note=note,
            branches=branches,
        )

    async def wishlist_add_book(
        self,
        account: str = "",
        *,
        isbn: str = "",
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
    ) -> WishlistEntry:
        """Wish for a book known only from metadata (Discover). The VÖBB record is looked
        up later by DiscoveryService.resolve_wishlist (one catalogue search)."""
        if not (isbn or title):
            raise ValueError("Give an ISBN or a title.")
        key = pending_key(isbn=isbn, title=title, author=author)
        return await self.store.wishlist_add(
            self.resolve(account), key, title=title, author=author, note=note, branches=branches
        )

    async def wishlist_remove(self, item_id: str, account: str = "") -> bool:
        return await self.store.wishlist_remove(self.resolve(account), item_id.strip())

    async def wishlist_check(self, entry: WishlistEntry) -> WishlistEntry | None:
        """Check one wishlist item live (or from a fresh cache) and alert on
        'became available'. Called by the poller, one item per tick."""
        if entry.pending:  # no VÖBB record yet - DiscoveryService.resolve_wishlist finds it
            return entry
        try:
            fetched = await self.item(entry.item_id)
        except VoebbError as err:
            _, after = await self.store.wishlist_record_check(
                entry.account, entry.item_id, available=None, branches=[], error=str(err)
            )
            return after
        detail = fetched.data
        branches = detail.available_branches
        if entry.branches:  # only branches the user cares about (same rule as favourites)
            branches = [b for b in branches if is_preferred(b, entry.branches)]
        before, after = await self.store.wishlist_record_check(
            entry.account, entry.item_id, available=bool(branches), branches=branches
        )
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
        if len(self.settings.account_configs) > 1:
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
            "account_cache_age_minutes": ages.get(self.settings.default_account),
            "accounts": ages,
            "credentials_configured": self.settings.has_credentials,
            "notifications": self.notifier.enabled,
            "recent_events": await self.store.recent_events(10),
            "canary": (c.value if (c := await self.store.cache_get("canary")) else None),
        }
