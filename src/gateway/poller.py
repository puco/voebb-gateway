"""Background work, all marked BACKGROUND so it can only use part of the budget.

* account: refreshed at fixed local times (default 07:40 and 18:20), then the
  session is logged out politely; due-soon alerts are sent from that data.
* wishlist: ONE item per tick (default every 20 min), only during branch
  opening hours, oldest check first, each item at most every N hours. This
  spreads requests evenly instead of bursting through the list.
* new releases: weekly, titles by followed authors (DNB/Open Library), VÖBB checks capped.
* housekeeping: log out idle sessions, purge very old cache rows.

Loops never die: every iteration catches and logs errors.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import date, datetime, timedelta

from voebb import BACKGROUND, TrafficLimited, VoebbError
from voebb.throttle import BERLIN

from .config import Settings
from .discovery import DiscoveryService
from .service import VoebbService

log = logging.getLogger(__name__)


def next_run(now: datetime, times: list) -> datetime:
    """Next occurrence of any of ``times`` (local Berlin time) after ``now``."""
    now = now.astimezone(BERLIN)
    candidates = []
    for day_offset in (0, 1):
        day = now.date() + timedelta(days=day_offset)
        candidates += [datetime.combine(day, t, BERLIN) for t in times]
    return min(c for c in candidates if c > now)


def in_active_window(now: datetime, settings: Settings) -> bool:
    now = now.astimezone(BERLIN)
    start, end = settings.active_hours
    return now.weekday() in settings.active_weekdays and start <= now.hour < end


class Poller:
    def __init__(
        self, service: VoebbService, settings: Settings, discovery: DiscoveryService | None = None
    ) -> None:
        self.service = service
        self.settings = settings
        self.discovery = discovery
        self._tasks: list[asyncio.Task] = []
        self._due_alerted: set[str] = set()

    def start(self) -> None:
        if not self.settings.poller_enabled:
            log.info("poller disabled")
            return
        loops = [self._wishlist_loop(), self._housekeeping_loop()]
        if self.settings.has_credentials:
            loops.append(self._account_loop())
        if self.discovery and self.settings.new_releases_enabled:
            loops.append(self._new_releases_loop())
        self._tasks = [asyncio.create_task(loop) for loop in loops]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # ------------------------------------------------------------------ loops

    async def _account_loop(self) -> None:
        BACKGROUND.set(True)
        while True:
            wake = next_run(datetime.now(BERLIN), self.settings.account_poll_times)
            log.info("next account poll at %s", wake.isoformat(timespec="minutes"))
            await asyncio.sleep((wake - datetime.now(BERLIN)).total_seconds())
            await self.poll_account()

    async def poll_account(self) -> None:
        try:
            fetched = await self.service.account(refresh=True)
            await self._due_soon_alerts(fetched.data.loans)
        except TrafficLimited as err:
            log.info("account poll skipped: %s", err)
        except VoebbError as err:
            log.warning("account poll failed: %s", err)
        finally:
            with contextlib.suppress(Exception):
                await self.service.client.logout_if_idle(0)

    async def _wishlist_loop(self) -> None:
        BACKGROUND.set(True)
        interval = self.settings.wishlist_interval_minutes * 60
        while True:
            await asyncio.sleep(interval)
            if not in_active_window(datetime.now(BERLIN), self.settings):
                continue
            try:
                entry = await self.service.store.wishlist_next_due(
                    self.settings.wishlist_recheck_hours * 3600
                )
                if entry:
                    await self.service.wishlist_check(entry)
            except TrafficLimited as err:
                log.info("wishlist check skipped: %s", err)
            except Exception:
                log.exception("wishlist check crashed")

    async def _new_releases_loop(self) -> None:
        """Weekly: new titles by followed authors (metadata is free; VÖBB checks capped)."""
        BACKGROUND.set(True)
        while True:
            now = datetime.now(BERLIN)
            days = (self.settings.new_releases_weekday - now.weekday()) % 7
            wake = datetime.combine(
                now.date() + timedelta(days=days), self.settings.new_releases_time, BERLIN
            )
            if wake <= now:
                wake += timedelta(days=7)
            await asyncio.sleep((wake - now).total_seconds())
            try:
                if self.discovery:
                    found = await self.discovery.check_new_releases()
                    log.info("new-release check: %d new title(s)", len(found))
            except Exception:
                log.exception("new-release check crashed")

    async def _housekeeping_loop(self) -> None:
        ticks = 0
        while True:
            await asyncio.sleep(300)
            ticks += 1
            try:
                await self.service.client.logout_if_idle()
                if ticks % 12 == 0:
                    await self.service.store.cache_purge(self.settings.stale_grace)
            except Exception:
                log.exception("housekeeping failed")

    # ----------------------------------------------------------------- alerts

    async def _due_soon_alerts(self, loans) -> None:
        if not self.service.notifier.enabled:
            return
        today = date.today()
        soon = [
            loan
            for loan in loans
            if loan.due_date and (loan.due_date - today).days <= self.settings.due_soon_days
        ]
        fresh = [
            loan
            for loan in soon
            if f"{loan.barcode}:{loan.due_date}:{today}" not in self._due_alerted
        ]
        if not fresh:
            return
        for loan in fresh:
            self._due_alerted.add(f"{loan.barcode}:{loan.due_date}:{today}")
        lines = [
            f"• {loan.title} – due {loan.due_date:%d.%m.}"
            + (" (not renewable)" if loan.renewal_blocked else "")
            for loan in fresh
        ]
        await self.service.notifier.send(
            "due_soon",
            f"{len(fresh)} VÖBB loan(s) due soon",
            "\n".join(lines),
            loans=[
                {"barcode": loan.barcode, "title": loan.title, "due": loan.due_date}
                for loan in fresh
            ],
        )
