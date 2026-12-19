"""Background work, all marked BACKGROUND so it can only use part of the budget.

* account: refreshed at fixed local times (default 07:40 and 18:20), then the
  session is logged out politely; due-soon alerts are sent from that data.
  With several cards the logins are staggered (STAGGER apart), never back to back.
* wishlist: ONE item per tick (default every 20 min), only during branch
  opening hours, oldest check first, each item at most every N hours. This
  spreads requests evenly instead of bursting through the list.
* covers: after each account poll, ISBNs for new loans via metadata (free), then a few
  exact-edition matches via VÖBB (``covers_voebb_daily_requests``), images prefetched.
* new releases: weekly, titles by followed authors (DNB/Open Library), VÖBB checks capped.
* followed series: bounded shelf checks during opening hours and weekly DNB checks.
* games: one branch scan per tick (every ``game_scan_interval_minutes``, in opening hours)
  when its last scan is older than ``game_refresh_days``, then a few game covers
  (docs/GAMES.md).
* return checks: one scheduled follow-up after the branch opens, using the job runner.
* canary: daily, one known search + one known item page (~5 requests) so a VÖBB layout
  change raises an alert before anyone needs the gateway.
* branch directory: VÖBB's 'Kontakt und Standorte' (hours, service hours, special hours,
  notices), re-read weekly (~3 requests).
* housekeeping: log out idle sessions, purge very old cache rows.

Loops never die: every iteration catches and logs errors.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import date, datetime, time, timedelta

from voebb import BACKGROUND, Loan, TrafficLimited, VoebbError
from voebb.throttle import BERLIN, today_berlin

from .config import Settings
from .covers import CoverService
from .discovery import DiscoveryService
from .games import GamesService
from .jobs import JobRunner
from .places import Places
from .service import VoebbService

log = logging.getLogger(__name__)

STAGGER = timedelta(minutes=15)  # between two cards' logins at the same poll time


def account_schedule(settings: Settings) -> list[tuple[time, str]]:
    """(local time, account) pairs: each poll time, shifted by STAGGER per further card."""
    schedule = []
    for t in settings.account_poll_times:
        base = datetime.combine(date(2000, 1, 3), t)
        for i, name in enumerate(settings.account_configs):
            schedule.append(((base + i * STAGGER).time(), name))
    return sorted(schedule)


def next_account_poll(now: datetime, schedule: list[tuple[time, str]]) -> tuple[datetime, str]:
    """The next (when, account) of ``schedule`` after ``now``."""
    now = now.astimezone(BERLIN)
    candidates = [
        (datetime.combine(now.date() + timedelta(days=d), t, BERLIN), name)
        for d in (0, 1)
        for t, name in schedule
    ]
    return min(c for c in candidates if c[0] > now)


def in_active_window(now: datetime, settings: Settings) -> bool:
    now = now.astimezone(BERLIN)
    start, end = settings.active_hours
    return now.weekday() in settings.active_weekdays and start <= now.hour < end


class Poller:
    def __init__(
        self,
        service: VoebbService,
        settings: Settings,
        discovery: DiscoveryService | None = None,
        covers: CoverService | None = None,
        games: GamesService | None = None,
        places: Places | None = None,
        jobs: JobRunner | None = None,
    ) -> None:
        self.service = service
        self.settings = settings
        self.discovery = discovery
        self.covers = covers
        self.games = games
        self.places = places
        self.jobs = jobs
        self._tasks: list[asyncio.Task] = []
        self._due_alerted: set[tuple[str, str, date | None]] = set()
        self._due_alert_day: date | None = None

    def start(self) -> None:
        if not self.settings.poller_enabled:
            log.info("poller disabled")
            return
        loops = [self._wishlist_loop(), self._housekeeping_loop()]
        if self.places is not None:
            loops.append(self._directory_loop())
        if self.settings.has_credentials and self.settings.account_poll_times:
            loops.append(self._account_loop())
        if self.discovery and self.settings.new_releases_enabled:
            loops.append(self._new_releases_loop())
        if self.discovery:
            loops.append(self._series_loop())
        if self.settings.canary_enabled:
            loops.append(self._canary_loop())
        if self.games and self.settings.games_enabled:
            loops.append(self._games_loop())
        if self.settings.game_watch_max_per_round:
            loops.append(self._game_watch_loop())
        if self.jobs is not None:
            loops.append(self._return_check_loop(self.jobs))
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
        schedule = account_schedule(self.settings)
        while True:
            wake, name = next_account_poll(datetime.now(BERLIN), schedule)
            log.info("next account poll (%s) at %s", name, wake.isoformat(timespec="minutes"))
            await asyncio.sleep((wake - datetime.now(BERLIN)).total_seconds())
            try:
                await self.poll_account(name)
            except Exception:
                log.exception("account poll (%s) crashed", name)

    async def poll_account(self, account: str = "") -> None:
        name = self.service.resolve(account)
        try:
            fetched = await self.service.account(name, refresh=True)
        except TrafficLimited as err:
            log.info("account poll (%s) skipped: %s", name, err)
            return
        except VoebbError as err:
            log.warning("account poll (%s) failed: %s", name, err)
            return
        finally:
            with contextlib.suppress(Exception):
                await self.service.client_for(name).logout_if_idle(0)
        if fetched.source != "stale":
            await self._due_soon_alerts(name, fetched.data.loans)
            await self.update_covers(name, fetched.data.loans)

    async def update_covers(self, account: str, loans: tuple[Loan, ...]) -> None:
        """After a poll: covers via metadata (free), then exact editions (capped VÖBB)."""
        if not (self.covers and self.settings.covers_enabled):
            return
        try:
            await self.covers.resolve_metadata(loans)
            pinned = await self.covers.resolve_exact(loans)
            await self.covers.prefetch_images(loans)
            if pinned:
                log.info("covers (%s): %d loan(s) matched to their exact edition", account, pinned)
        except Exception:
            log.exception("cover update (%s) crashed", account)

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
                if entry and entry.pending and self.discovery:
                    await self.discovery.resolve_wishlist(entry)  # find its VÖBB record
                elif entry:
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

    async def _series_loop(self) -> None:
        interval = self.settings.wishlist_interval_minutes * 60
        while True:
            await asyncio.sleep(interval)
            try:
                await self.poll_followed_series(
                    shelf=in_active_window(datetime.now(BERLIN), self.settings)
                )
            except Exception:
                log.exception("followed-series check crashed")

    async def poll_followed_series(self, *, shelf: bool = True) -> None:
        if self.discovery:
            token = BACKGROUND.set(True)
            try:
                with self.service.throttle.daily_share(
                    "series poll", self.settings.series_poll_daily_requests
                ):
                    await self.discovery.series_follow.poll(shelf=shelf)
            finally:
                BACKGROUND.reset(token)

    async def _games_loop(self) -> None:
        """Weekly games index: at most one branch per tick, so the scans of several
        branches spread over the day instead of bursting."""
        BACKGROUND.set(True)
        interval = self.settings.game_scan_interval_minutes * 60
        await asyncio.sleep(min(interval, 600))  # let the app settle after a restart
        while True:
            if in_active_window(datetime.now(BERLIN), self.settings) and self.games:
                try:
                    await self.games.background_tick()
                except Exception:
                    log.exception("games scan crashed")
            await asyncio.sleep(interval)

    async def _game_watch_loop(self) -> None:
        BACKGROUND.set(True)
        interval = self.settings.game_watch_interval_minutes * 60
        while True:
            await asyncio.sleep(interval)
            if in_active_window(datetime.now(BERLIN), self.settings):
                try:
                    errors = await self.service.check_watched_games()
                    if errors:
                        log.info("games watch could not check: %s", errors)
                except Exception:
                    log.exception("games watch round failed")

    async def _return_check_loop(self, jobs: JobRunner) -> None:
        BACKGROUND.set(True)
        while True:
            try:
                await self.service.queue_due_return_check(jobs)
            except Exception:
                log.exception("scheduled return check could not be queued")
            await asyncio.sleep(60)

    async def _canary_loop(self) -> None:
        BACKGROUND.set(True)
        while True:
            now = datetime.now(BERLIN)
            wake = datetime.combine(now.date(), self.settings.canary_time, BERLIN)
            if wake <= now:
                wake += timedelta(days=1)
            await asyncio.sleep((wake - now).total_seconds())
            try:
                result = await self.service.canary()
                log.info("canary: %s", "ok" if result["ok"] else result.get("error"))
            except Exception:
                log.exception("canary crashed")

    async def _directory_loop(self) -> None:
        """VÖBB's branch directory (hours, service hours, notices): re-read when older than
        ``ttl_branch_directory`` (a week), during active hours; ~3 background requests."""
        BACKGROUND.set(True)
        while True:
            try:
                if in_active_window(datetime.now(BERLIN), self.settings):
                    fetched = await self.service.branch_directory()
                    if fetched.source == "live" and self.places is not None:
                        checked = datetime.now(BERLIN).date().isoformat()
                        n = self.places.apply_directory(fetched.data, checked)
                        log.info("branch directory read: %d branches matched", n)
            except TrafficLimited as err:
                log.info("branch directory skipped: %s", err)
            except VoebbError as err:
                log.warning("branch directory failed: %s", err)
            except Exception:
                log.exception("branch directory crashed")
            await asyncio.sleep(6 * 3600)

    async def _housekeeping_loop(self) -> None:
        BACKGROUND.set(True)
        ticks = 0
        while True:
            await asyncio.sleep(300)
            ticks += 1
            try:
                for client in self.service.all_clients():
                    await client.logout_if_idle()
                if ticks % 12 == 0:
                    await self.service.store.cache_purge(self.settings.stale_grace)
            except Exception:
                log.exception("housekeeping failed")

    # ----------------------------------------------------------------- alerts

    async def _due_soon_alerts(self, account: str, loans) -> None:
        if not self.service.notifier.enabled:
            return
        today = today_berlin()
        if self._due_alert_day != today:
            self._due_alerted.clear()
            self._due_alert_day = today
        soon = [
            loan
            for loan in loans
            if loan.due_date and (loan.due_date - today).days <= self.settings.due_soon_days
        ]
        fresh = [
            loan for loan in soon if (account, loan.barcode, loan.due_date) not in self._due_alerted
        ]
        if not fresh:
            return
        for loan in fresh:
            self._due_alerted.add((account, loan.barcode, loan.due_date))
        lines = [
            f"• {loan.title} – due {loan.due_date:%d.%m.}"
            + (" (not renewable)" if loan.renewal_blocked else "")
            for loan in fresh
        ]
        await self.service.notifier.send(
            "due_soon",
            f"{len(fresh)} VÖBB loan(s) due soon{self.service.title_suffix(account)}",
            "\n".join(lines),
            **self.service.who(account),
            loans=[
                {"barcode": loan.barcode, "title": loan.title, "due": loan.due_date}
                for loan in fresh
            ],
        )
