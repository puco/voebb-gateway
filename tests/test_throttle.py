from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from itertools import pairwise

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


# ------------------------------------------------------------ interactive first


class GateClock(FakeClock):
    """A clock whose sleeps only end when the test opens the gate (or the sleeper is
    cancelled): a background request can be caught in the middle of its gap."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()
        self.sleeping = 0

    async def sleep(self, seconds: float) -> None:
        self.sleeping += 1
        try:
            await self.gate.wait()
        finally:
            self.sleeping -= 1
        self.slept.append(seconds)
        self.advance(seconds)


async def _settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def _request(t: Throttle, clock: FakeClock, log: list, name: str, background: bool):
    async with t.slot(background=background):
        log.append((name, clock.mono))
        await asyncio.sleep(0)


async def test_interactive_waiter_goes_before_queued_background_ones():
    clock = FakeClock()
    t = make(clock, min_interval=2.0)
    log: list = []
    release = asyncio.Event()

    async def holder():
        async with t.slot(background=True):
            log.append(("holder", clock.mono))
            await release.wait()

    tasks = [asyncio.create_task(holder())]
    await _settle()
    for name, background in (("bg1", True), ("bg2", True), ("click", False), ("bg3", True)):
        tasks.append(asyncio.create_task(_request(t, clock, log, name, background)))
        await _settle()
    release.set()
    await asyncio.gather(*tasks)
    assert [name for name, _ in log] == ["holder", "click", "bg1", "bg2", "bg3"]
    starts = [mono for _, mono in log]
    assert all(b - a >= 2.0 for a, b in pairwise(starts))  # gap kept
    assert t.stats().used == 5 and t.stats().background_used == 4


async def test_background_waiting_out_the_gap_gives_way_to_a_click():
    clock = GateClock()
    t = make(clock, min_interval=2.0)
    log: list = []
    clock.gate.set()
    await _request(t, clock, log, "first", True)
    clock.gate.clear()
    poll = asyncio.create_task(_request(t, clock, log, "poll", True))
    await _settle()
    assert clock.sleeping == 1  # the poller holds the slot, waiting out the gap
    click = asyncio.create_task(_request(t, clock, log, "click", False))
    await _settle()
    assert clock.sleeping == 1  # the poller gave way; the click now waits out the gap
    clock.gate.set()
    await asyncio.gather(poll, click)
    assert [name for name, _ in log] == ["first", "click", "poll"]
    starts = [mono for _, mono in log]
    assert starts[1] - starts[0] >= 2.0 and starts[2] - starts[1] >= 2.0


async def test_preempted_background_keeps_its_place_before_other_background():
    clock = GateClock()
    t = make(clock, min_interval=2.0)
    log: list = []
    clock.gate.set()
    await _request(t, clock, log, "first", True)
    clock.gate.clear()
    tasks = [asyncio.create_task(_request(t, clock, log, "bg1", True))]
    await _settle()
    tasks.append(asyncio.create_task(_request(t, clock, log, "bg2", True)))
    await _settle()
    tasks.append(asyncio.create_task(_request(t, clock, log, "click", False)))
    await _settle()
    clock.gate.set()
    await asyncio.gather(*tasks)
    assert [name for name, _ in log] == ["first", "click", "bg1", "bg2"]


async def test_a_cancelled_waiter_does_not_block_the_slot():
    clock = FakeClock()
    t = make(clock, min_interval=0)
    log: list = []
    release = asyncio.Event()

    async def holder():
        async with t.slot():
            await release.wait()

    hold = asyncio.create_task(holder())
    await _settle()
    gone = asyncio.create_task(_request(t, clock, log, "gone", False))
    later = asyncio.create_task(_request(t, clock, log, "later", True))
    await _settle()
    gone.cancel()
    await _settle()
    release.set()
    await asyncio.gather(hold, later)
    assert gone.cancelled() and [name for name, _ in log] == ["later"]
    async with t.slot():  # free again
        pass


async def test_priority_keeps_budget_and_background_share():
    clock = FakeClock()
    t = make(clock, daily_budget=6, background_share=0.5, min_interval=1.0)
    log: list = []
    release = asyncio.Event()

    async def holder():
        async with t.slot():
            await release.wait()

    tasks = [asyncio.create_task(holder())]
    await _settle()
    for name, background in (("bg1", True), ("bg2", True), ("click", False)):
        tasks.append(asyncio.create_task(_request(t, clock, log, name, background)))
        await _settle()
    release.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert [name for name, _ in log] == ["click", "bg1"]  # bg2: background share used up
    assert isinstance(results[2], BudgetExhausted)
    assert (t.stats().used, t.stats().background_used) == (3, 1)
