"""Traffic guard: the one place every request to voebb.de goes through.

Invariants (see docs/TRAFFIC_POLICY.md - these are the project's hard rules):

1. Concurrency 1. A single lock (``PrioritySlot``) is held for the whole HTTP exchange.
   Interactive requests (not ``BACKGROUND``) waiting for it go before waiting background
   ones, and a background request still waiting out the gap gives way to an interactive
   one that arrives meanwhile - a click never queues behind the poller.
2. Minimum gap between the end of one request and the start of the next,
   plus random jitter, so we never look like a burst (whoever goes first waits it out).
3. Daily budget (resets at local midnight, Europe/Berlin). Background work
   (poller, wishlist sweeps) may only use ``background_share`` of it, so a
   human asking something interactively always has headroom.
4. Circuit breaker: N consecutive failures (5xx, 429, timeouts) pause all
   live traffic with exponential cooldown. A Retry-After header opens it
   immediately for at least that long.
5. State survives restarts (optional JSON state file) - a crash-looping
   container must not reset its budget and hammer the site.

It also keeps the durations of the last ``LATENCY_SAMPLES`` answered requests in memory
(median / p95 in ``stats()``), reported by AdisSession via ``record_latency()``.

Nothing in this module talks HTTP; AdisSession calls ``slot()`` and reports
``success()`` / ``failure()``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import statistics
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import BudgetExhausted, CircuitOpen

log = logging.getLogger(__name__)

BERLIN = ZoneInfo("Europe/Berlin")
BACKGROUND: ContextVar[bool] = ContextVar("voebb_background", default=False)
_DAILY_SHARE: ContextVar[tuple[str, int] | None] = ContextVar("voebb_daily_share", default=None)


class PrioritySlot:
    """A mutex with two waiting lines: interactive waiters are served before background
    ones, FIFO within each line. The lock is handed over directly on release, so a
    newcomer can never overtake a waiter."""

    def __init__(self) -> None:
        self._locked = False
        self._lines: dict[bool, deque[asyncio.Future[None]]] = {False: deque(), True: deque()}
        self._preempt: asyncio.Future[None] | None = None  # set while a background holder waits

    @property
    def locked(self) -> bool:
        return self._locked

    def interactive_waiting(self) -> bool:
        return any(not f.done() for f in self._lines[False])

    async def acquire(self, background: bool, *, front: bool = False) -> None:
        if not self._locked and not any(not f.done() for q in self._lines.values() for f in q):
            self._locked = True
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        line = self._lines[background]
        line.appendleft(future) if front else line.append(future)
        if not background and self._preempt is not None and not self._preempt.done():
            self._preempt.set_result(None)  # tell a background holder in its gap wait
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                self.release()  # handed the lock just as we were cancelled: pass it on
            else:
                with suppress(ValueError):
                    line.remove(future)
            raise

    def release(self) -> None:
        for background in (False, True):
            line = self._lines[background]
            while line:
                future = line.popleft()
                if not future.done():
                    future.set_result(None)  # ownership passes straight to the waiter
                    return
        self._locked = False

    async def wait_unless_preempted(self, sleep: Awaitable[object]) -> bool:
        """Await ``sleep`` (the gap) while holding the lock as a background request; stop
        early when an interactive request starts waiting. True = preempted."""
        if self.interactive_waiting():
            close = getattr(sleep, "close", None)
            if close:
                close()  # never started
            return True
        preempt: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._preempt = preempt
        sleeper = asyncio.ensure_future(sleep)
        try:
            await asyncio.wait({sleeper, preempt}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._preempt = None
            preempt.cancel()
            if not sleeper.done():
                sleeper.cancel()
                with suppress(asyncio.CancelledError):
                    await sleeper
        return self.interactive_waiting()


@dataclass
class ThrottleState:
    day: str = ""  # ISO date the counter belongs to (Berlin time)
    used: int = 0
    consecutive_failures: int = 0
    trips: int = 0  # how often the breaker opened in a row (drives backoff)
    open_until: str | None = None  # ISO datetime, Berlin tz
    background_used: int = 0  # part of ``used`` sent by background work
    history: list = field(default_factory=list)  # [[day, used, background_used], ...] past days
    shares_used: dict[str, int] = field(default_factory=dict)


HISTORY_DAYS = 30
LATENCY_SAMPLES = 200  # answered requests kept for median / p95 (memory only)


@dataclass(frozen=True)
class ThrottleStats:
    day: str
    used: int
    budget: int
    remaining: int
    background_limit: int
    circuit_open: bool
    open_until: datetime | None
    consecutive_failures: int
    last_request_at: datetime | None
    background_used: int = 0
    history: tuple[tuple[str, int, int], ...] = ()  # past days, oldest first
    latency_median: float | None = None  # seconds, over the last LATENCY_SAMPLES requests
    latency_p95: float | None = None
    latency_samples: int = 0


class Throttle:
    def __init__(
        self,
        *,
        min_interval: float = 2.5,
        jitter: float = 1.0,
        daily_budget: int = 300,
        background_share: float = 0.7,
        failure_threshold: int = 3,
        cooldown: float = 300.0,
        max_cooldown: float = 6 * 3600.0,
        state_file: Path | None = None,
        tz: ZoneInfo = BERLIN,
        # injectable for tests
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
        sleep: Callable[[float], object] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        if daily_budget < 1:
            raise ValueError("daily_budget must be >= 1")
        self.min_interval = min_interval
        self.jitter = jitter
        self.daily_budget = daily_budget
        self.background_share = background_share
        self.failure_threshold = failure_threshold
        self.cooldown = cooldown
        self.max_cooldown = max_cooldown
        self.state_file = state_file
        self.tz = tz
        self._monotonic = monotonic
        self._now = now or (lambda: datetime.now(tz))
        self._sleep = sleep
        self._rng = rng

        self._lock = PrioritySlot()
        self._last_end: float | None = None
        self._last_request_at: datetime | None = None
        self._slot_background = False
        self._latencies: deque[float] = deque(maxlen=LATENCY_SAMPLES)
        self._state = self._load()

    # ------------------------------------------------------------------ state

    def _load(self) -> ThrottleState:
        if self.state_file and self.state_file.exists():
            try:
                return ThrottleState(**json.loads(self.state_file.read_text()))
            except (ValueError, TypeError) as err:
                log.warning("ignoring unreadable throttle state %s: %s", self.state_file, err)
        return ThrottleState()

    def _save(self) -> None:
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self._state)))
        os.replace(tmp, self.state_file)

    def _today(self) -> str:
        return self._now().astimezone(self.tz).date().isoformat()

    def _roll_day(self) -> None:
        today = self._today()
        if self._state.day != today:
            if self._state.day and self._state.used:
                self._state.history.append(
                    [self._state.day, self._state.used, self._state.background_used]
                )
                del self._state.history[:-HISTORY_DAYS]
            self._state.day = today
            self._state.used = 0
            self._state.background_used = 0
            self._state.shares_used.clear()
            self._save()

    @property
    def background_limit(self) -> int:
        return max(1, int(self.daily_budget * self.background_share))

    def _open_until(self) -> datetime | None:
        if not self._state.open_until:
            return None
        until = datetime.fromisoformat(self._state.open_until)
        return until if until > self._now() else None

    def stats(self) -> ThrottleStats:
        self._roll_day()
        open_until = self._open_until()
        median, p95 = latency_summary(self._latencies)
        return ThrottleStats(
            day=self._state.day,
            used=self._state.used,
            budget=self.daily_budget,
            remaining=max(0, self.daily_budget - self._state.used),
            background_limit=self.background_limit,
            circuit_open=open_until is not None,
            open_until=open_until,
            consecutive_failures=self._state.consecutive_failures,
            last_request_at=self._last_request_at,
            background_used=self._state.background_used,
            history=tuple((d, int(u), int(b)) for d, u, b in self._state.history),
            latency_median=median,
            latency_p95=p95,
            latency_samples=len(self._latencies),
        )

    # ----------------------------------------------------------------- checks

    @contextmanager
    def daily_share(self, name: str, limit: int) -> Iterator[None]:
        """Apply a feature's cap to each exchange in this task, including redirects."""
        token = _DAILY_SHARE.set((name, limit))
        try:
            yield
        finally:
            _DAILY_SHARE.reset(token)

    def _next_midnight(self) -> datetime:
        now = self._now().astimezone(self.tz)
        return datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), self.tz)

    def check(self, needed: int = 1, *, background: bool | None = None) -> None:
        """Raise if ``needed`` requests could not be sent right now.

        Call this before starting a multi-step flow. This is a preflight check.
        Each individual request checks the budget again before sending.
        """
        if background is None:
            background = BACKGROUND.get()
        self._roll_day()
        if (until := self._open_until()) is not None:
            raise CircuitOpen(
                f"live requests to voebb.de paused after repeated errors until {until:%H:%M}",
                retry_at=until,
            )
        limit = self.background_limit if background else self.daily_budget
        if self._state.used + needed > limit:
            kind = "background budget" if background else "daily budget"
            raise BudgetExhausted(
                f"{kind} of {limit} requests to voebb.de used up ({self._state.used} sent today)",
                retry_at=self._next_midnight(),
            )
        if share := _DAILY_SHARE.get():
            name, limit = share
            if self._state.shares_used.get(name, 0) + needed > limit:
                raise BudgetExhausted(
                    f"{name} daily budget of {limit} requests to voebb.de reached",
                    retry_at=self._next_midnight(),
                )

    # ------------------------------------------------------------------- slot

    @asynccontextmanager
    async def slot(self, *, background: bool | None = None) -> AsyncIterator[None]:
        """Hold the global request slot for one HTTP exchange.

        Budget is consumed when the request starts (a request that fails still
        hit the server).
        """
        if background is None:
            background = BACKGROUND.get()
        gap = self.min_interval + self._rng() * self.jitter
        front = False
        while True:
            await self._lock.acquire(background, front=front)
            try:
                self.check(1, background=background)
                wait = 0.0 if self._last_end is None else self._last_end + gap - self._monotonic()
                if wait > 0:
                    if background and await self._lock.wait_unless_preempted(self._sleep(wait)):
                        # an interactive request arrived during the gap: it goes first (and
                        # waits out the same gap); we line up again at the front
                        self._lock.release()
                        front = True
                        continue
                    if not background:
                        await self._sleep(wait)
                    self.check(1, background=background)
            except BaseException:
                self._lock.release()
                raise
            break
        try:
            self._state.used += 1
            if background:
                self._state.background_used += 1
            if share := _DAILY_SHARE.get():
                name, _ = share
                self._state.shares_used[name] = self._state.shares_used.get(name, 0) + 1
            self._slot_background = background
            self._last_request_at = self._now()
            self._save()
            yield
        finally:
            self._last_end = self._monotonic()
            self._slot_background = False
            self._lock.release()

    def charge(self, extra: int) -> None:
        """Count hits that did not get a slot of their own (test fakes; real redirects take
        a slot each in ``AdisSession._request``)."""
        if extra > 0:
            self._state.used += extra
            if self._slot_background:
                self._state.background_used += extra
            self._save()

    # --------------------------------------------------------------- outcomes

    def record_latency(self, seconds: float) -> None:
        """How long one answered request took (any status; not timeouts/resets)."""
        if seconds >= 0:
            self._latencies.append(seconds)

    def success(self) -> None:
        if self._state.consecutive_failures or self._state.trips:
            self._state.consecutive_failures = 0
            self._state.trips = 0
            self._save()

    def failure(self, *, retry_after: float | None = None) -> None:
        """Record a transient failure (timeout, 5xx, 429)."""
        self._state.consecutive_failures += 1
        until: datetime | None = None
        if self._state.consecutive_failures >= self.failure_threshold:
            self._state.trips += 1
            self._state.consecutive_failures = 0
            backoff = min(self.cooldown * 2 ** (self._state.trips - 1), self.max_cooldown)
            until = self._now() + timedelta(seconds=backoff)
            log.warning("circuit open for %.0fs after repeated failures", backoff)
        if retry_after:
            honoured = self._now() + timedelta(seconds=retry_after)
            until = max(until, honoured) if until else honoured
        if until:
            current = self._open_until()
            if current is None or until > current:
                self._state.open_until = until.isoformat()
        self._save()


def latency_summary(samples: Iterable[float]) -> tuple[float | None, float | None]:
    """(median, p95) in seconds; p95 by nearest rank. (None, None) without samples."""
    ordered = sorted(samples)
    if not ordered:
        return None, None
    rank = max(1, -(-95 * len(ordered) // 100))  # ceil(0.95 n)
    return statistics.median(ordered), ordered[rank - 1]


def today_berlin() -> date:
    return datetime.now(BERLIN).date()
