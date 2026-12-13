from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from voebb import BudgetExhausted, CircuitOpen, Throttle
from voebb.throttle import BERLIN, LATENCY_SAMPLES


class FakeClock:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = datetime(2026, 12, 11, 10, 0, tzinfo=BERLIN)
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.mono

    def now(self) -> datetime:
        return self.wall

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


def make(clock: FakeClock, tmp_path=None, **kw) -> Throttle:
    defaults = dict(min_interval=2.0, jitter=0.0, daily_budget=10, rng=lambda: 0.0)
    defaults.update(kw)
    return Throttle(
        monotonic=clock.monotonic,
        now=clock.now,
        sleep=clock.sleep,
        state_file=(tmp_path / "state.json") if tmp_path else None,
        **defaults,
    )


async def test_enforces_min_gap_between_requests():
    clock = FakeClock()
    t = make(clock)
    async with t.slot():
        pass
    clock.advance(0.5)
    async with t.slot():
        pass
    assert clock.slept == [pytest.approx(1.5)]


async def test_no_wait_when_gap_already_passed():
    clock = FakeClock()
    t = make(clock)
    async with t.slot():
        pass
    clock.advance(5)
    async with t.slot():
        pass
    assert clock.slept == []


async def test_daily_budget_and_midnight_reset():
    clock = FakeClock()
    t = make(clock, daily_budget=2, min_interval=0)
    for _ in range(2):
        async with t.slot():
            pass
    with pytest.raises(BudgetExhausted) as info:
        async with t.slot():
            pass
    assert info.value.retry_at is not None
    clock.advance(24 * 3600)
    async with t.slot():
        pass
    assert t.stats().used == 1


async def test_background_share_keeps_headroom_for_humans():
    clock = FakeClock()
    t = make(clock, daily_budget=10, background_share=0.5, min_interval=0)
    for _ in range(5):
        async with t.slot(background=True):
            pass
    with pytest.raises(BudgetExhausted):
        async with t.slot(background=True):
            pass
    async with t.slot():  # interactive still allowed
        pass


def test_check_refuses_flows_that_cannot_finish():
    clock = FakeClock()
    t = make(clock, daily_budget=4)
    with pytest.raises(BudgetExhausted):
        t.check(5)


async def test_circuit_opens_after_consecutive_failures_and_recovers():
    clock = FakeClock()
    t = make(clock, failure_threshold=2, cooldown=60, min_interval=0)
    t.failure()
    t.failure()
    with pytest.raises(CircuitOpen):
        async with t.slot():
            pass
    clock.advance(61)
    async with t.slot():
        pass
    t.success()
    assert t.stats().circuit_open is False


def test_backoff_grows_with_repeated_trips():
    clock = FakeClock()
    t = make(clock, failure_threshold=1, cooldown=60)
    t.failure()
    first = t.stats().open_until
    clock.advance(61)
    t.failure()
    second = t.stats().open_until
    assert first and second
    assert (second - clock.wall) > (first - (clock.wall - timedelta(seconds=61)))


def test_retry_after_opens_circuit_immediately():
    clock = FakeClock()
    t = make(clock, failure_threshold=5)
    t.failure(retry_after=120)
    stats = t.stats()
    assert stats.circuit_open
    assert stats.open_until == clock.wall + timedelta(seconds=120)


async def test_state_survives_restart(tmp_path):
    clock = FakeClock()
    t = make(clock, tmp_path, min_interval=0)
    for _ in range(3):
        async with t.slot():
            pass
    t.charge(2)  # e.g. two followed redirects
    again = make(clock, tmp_path)
    assert again.stats().used == 5


async def test_history_keeps_past_days_with_background_share(tmp_path):
    clock = FakeClock()
    t = make(clock, tmp_path, daily_budget=20, min_interval=0)
    async with t.slot():
        t.charge(1)  # a followed redirect
    async with t.slot(background=True):
        t.charge(1)
    assert (t.stats().used, t.stats().background_used) == (4, 2)
    clock.advance(24 * 3600)
    async with t.slot():
        pass
    stats = make(clock, tmp_path, daily_budget=20).stats()  # survives a restart
    assert stats.history == (("2026-12-11", 4, 2),)
    assert (stats.used, stats.background_used) == (1, 0)


def test_latency_median_and_p95_over_the_last_requests():
    clock = FakeClock()
    throttle = make(clock)
    assert throttle.stats().latency_median is None and throttle.stats().latency_samples == 0
    for ms in range(1, 101):  # 1..100 ms
        throttle.record_latency(ms / 1000)
    stats = throttle.stats()
    assert stats.latency_samples == 100
    assert stats.latency_median == pytest.approx(0.0505)
    assert stats.latency_p95 == pytest.approx(0.095)
    for _ in range(LATENCY_SAMPLES):  # a ring buffer: old samples fall out
        throttle.record_latency(2.0)
    stats = throttle.stats()
    assert stats.latency_samples == LATENCY_SAMPLES
    assert stats.latency_median == stats.latency_p95 == 2.0
