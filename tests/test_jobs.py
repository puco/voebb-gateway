"""Tracked jobs (gateway.jobs) and the event bus (gateway.events), docs/SPA_API.md."""

from __future__ import annotations

import asyncio
import time
from contextlib import aclosing

import pytest

from gateway.events import EventBus, parse_last_event_id
from gateway.jobs import RESTARTED, Job, JobNotCancellable, JobRunner
from gateway.store import Store
from voebb import BACKGROUND


@pytest.fixture
async def store(tmp_path):
    store = Store(tmp_path / "g.sqlite3")
    await store.open()
    try:
        yield store
    finally:
        await store.close()


@pytest.fixture
async def runner(store):
    runner = JobRunner(store, EventBus(start=0))
    await runner.start()
    try:
        yield runner
    finally:
        await runner.aclose()


async def _finished(runner: JobRunner, *jobs: Job) -> None:
    for _ in range(200):
        if all(not j.running for j in jobs):
            return
        await asyncio.sleep(0.005)
    raise AssertionError("jobs did not finish")


async def test_jobs_run_one_at_a_time_interactive_before_background(runner):
    log: list[tuple[str, str, bool]] = []
    gate = asyncio.Event()

    def work(name: str):
        async def run(job: Job) -> None:
            log.append(("start", name, BACKGROUND.get()))
            await gate.wait()
            await job.step()
            log.append(("end", name, BACKGROUND.get()))

        return run

    first = await runner.submit("refresh_loans", work("first"), total=1)
    await asyncio.sleep(0.01)
    poll = await runner.submit("scan_games", work("poll"), background=True)
    a = await runner.submit("check_wishes", work("a"))
    b = await runner.submit("check_wishes", work("b"))
    assert first.state == "running" and (poll.state, a.state, b.state) == ("queued",) * 3
    gate.set()
    await _finished(runner, first, poll, a, b)
    assert [x for x in log if x[0] == "start"] == [
        ("start", "first", False),
        ("start", "a", False),
        ("start", "b", False),
        ("start", "poll", True),  # background last, with the background budget
    ]
    for start, end in zip(log[::2], log[1::2], strict=True):  # never two at once
        assert start[0] == "start" and end == ("end", *start[1:])
    assert first.state == "done" and first.done == 1 and first.finished_at


async def test_same_key_joins_the_queued_or_running_job(runner):
    gate = asyncio.Event()

    async def work(job: Job) -> None:
        await gate.wait()

    one = await runner.submit("refresh_loans", work, key="loans")
    two = await runner.submit("refresh_loans", work, key="loans")
    assert one is two and runner.get("loans") is one
    gate.set()
    await _finished(runner, one)
    three = await runner.submit("refresh_loans", work, key="loans")
    assert three is not one  # finished: a new run
    await _finished(runner, three)


async def test_progress_and_outcome_are_stored_and_published(runner, store):
    seen: list = []

    async def listen() -> None:
        async for event in runner.bus.stream():
            seen.append(event)

    listener = asyncio.create_task(listen())
    await asyncio.sleep(0)

    async def work(job: Job) -> None:
        for _ in range(2):
            await job.step()
        job.result["new"] = 1

    job = await runner.submit(
        "check_wishes", work, total=2, args={"branch": "AGB"}, origin="/app/visit"
    )
    await _finished(runner, job)
    await asyncio.sleep(0.01)
    listener.cancel()
    states = [(e.data["state"], e.data["done"]) for e in seen if e.type == "job"]
    assert states == [("queued", 0), ("running", 0), ("running", 1), ("running", 2), ("done", 2)]
    row = await store.job_get(job.id)
    assert row["state"] == "done" and row["result"] == {"new": 1}
    assert row["args"] == {"branch": "AGB"} and row["origin"] == "/app/visit"
    assert [j.id for j in await runner.list(active=False)] == [job.id]
    assert await runner.list(active=True) == []


async def test_failures_are_kept_with_their_message(runner):
    async def boom(job: Job) -> None:
        raise RuntimeError("VÖBB said no")

    async def refused(job: Job) -> None:
        job.error = "budget used up"

    a = await runner.submit("renew", boom)
    b = await runner.submit("check_wishes", refused)
    await _finished(runner, a, b)
    assert (a.state, a.error) == ("failed", "VÖBB said no")
    assert (b.state, b.error) == ("failed", "budget used up")


async def test_only_queued_jobs_can_be_cancelled(runner):
    gate = asyncio.Event()
    ran: list[str] = []

    async def work(job: Job) -> None:
        ran.append(job.id)
        await gate.wait()

    running = await runner.submit("refresh_loans", work)
    await asyncio.sleep(0.01)
    queued = await runner.submit("check_wishes", work)
    with pytest.raises(JobNotCancellable):
        await runner.cancel(running.id)
    cancelled = await runner.cancel(queued.id)
    assert cancelled.state == "cancelled" and cancelled.finished_at
    gate.set()
    await _finished(runner, running)
    await asyncio.sleep(0.02)
    assert ran == [running.id]  # the cancelled one never ran
    with pytest.raises(JobNotCancellable):
        await runner.cancel(queued.id)


async def test_restart_marks_unfinished_jobs_failed_and_never_reruns_them(store):
    now = time.time()
    for job_id, state in (("1", "running"), ("2", "queued"), ("3", "done")):
        await store.job_put(
            {"id": job_id, "kind": "renew", "state": state, "created_at": now, "args": {}}
        )
    old = {"id": "0", "kind": "renew", "state": "done", "created_at": now - 10 * 86400}
    await store.job_put(old)
    runner = JobRunner(store, EventBus())
    await runner.start()
    try:
        rows = {r["id"]: r for r in await store.jobs()}
        assert rows["1"]["state"] == rows["2"]["state"] == "failed"
        assert rows["1"]["error"] == RESTARTED and rows["3"]["state"] == "done"
        assert "0" not in rows  # pruned after KEEP_DAYS
        assert await runner.list(active=True) == []
        assert (await runner.find("1")).error == RESTARTED
    finally:
        await runner.aclose()


def test_job_ids_sort_by_time(store):
    runner = JobRunner(store)
    ids = [runner._new_id() for _ in range(50)]
    assert ids == sorted(ids) and len(set(ids)) == 50


# ----------------------------------------------------------------- event bus


def test_since_replays_from_the_ring_or_reports_a_gap():
    bus = EventBus(size=3, start=100)
    for n in range(5):
        bus.publish("invalidate", {"keys": [f"k{n}"]})
    assert bus.last_id == 105
    assert [e.id for e in bus.since(103)] == [104, 105]
    assert bus.since(105) == []
    assert bus.since(101) is None  # 102 fell out of the ring
    assert bus.since(50) is None  # from before this process


async def test_stream_replays_missed_events_then_follows_live():
    bus = EventBus(start=0)
    bus.publish("job", {"id": "a"})
    bus.publish("job", {"id": "b"})
    got: list = []

    async def read() -> None:
        async with aclosing(bus.stream(last_id=1)) as stream:
            async for event in stream:
                got.append(event)
                if len(got) == 2:
                    return

    reader = asyncio.create_task(read())
    await asyncio.sleep(0)
    bus.invalidate(["account:anna", "account:anna", ""])
    await asyncio.wait_for(reader, 1)
    assert [(e.id, e.type) for e in got] == [(2, "job"), (3, "invalidate")]
    assert got[-1].data == {"keys": ["account:anna"]}
    assert bus.subscribers == 0  # unsubscribed when the reader stopped


async def test_stream_with_an_unknown_id_starts_with_a_reset():
    bus = EventBus(start=1000)
    stream = bus.stream(last_id=5)
    first = await anext(stream)
    assert first.type == "reset"
    await stream.aclose()


async def test_a_subscriber_that_falls_behind_gets_a_reset(monkeypatch):
    from gateway import events

    monkeypatch.setattr(events, "QUEUE_SIZE", 2)
    bus = EventBus(start=0)
    stream = bus.stream()
    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0)
    for n in range(5):
        bus.publish("job", {"n": n})
    assert (await pending).type == "reset"  # its backlog was dropped: refetch everything
    bus.publish("job", {"n": 5})
    assert (await anext(stream)).data == {"n": 5}
    await stream.aclose()


def test_parse_last_event_id():
    assert parse_last_event_id("42") == 42
    assert parse_last_event_id("") is None and parse_last_event_id("x") is None
    assert parse_last_event_id(None) is None
