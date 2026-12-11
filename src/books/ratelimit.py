"""Polite per-provider rate limiting (separate from the VÖBB Throttle and its budget).

Simpler than voebb.Throttle on purpose: metadata APIs are real APIs that publish limits,
we just must not exceed them (Open Library: 1 req/s anonymous, 3 req/s identified).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager


class RateLimiter:
    def __init__(
        self,
        min_interval: float,
        *,
        daily_cap: int | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self.min_interval = min_interval
        self.daily_cap = daily_cap
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last: float | None = None
        self._day = time.strftime("%Y-%m-%d")
        self.used_today = 0

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        async with self._lock:
            today = time.strftime("%Y-%m-%d")
            if today != self._day:
                self._day, self.used_today = today, 0
            if self.daily_cap is not None and self.used_today >= self.daily_cap:
                raise RateLimited(f"daily cap of {self.daily_cap} requests reached")
            if self._last is not None:
                wait = self._last + self.min_interval - self._monotonic()
                if wait > 0:
                    await self._sleep(wait)
            self.used_today += 1
            try:
                yield
            finally:
                self._last = self._monotonic()


class RateLimited(Exception):
    """Our own limiter refused (no request sent)."""
