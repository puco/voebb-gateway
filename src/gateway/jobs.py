"""Tracked jobs: every action that talks to VÖBB for a person (docs/SPA_API.md).

A job is queued, then run by the ``JobRunner`` - one at a time, in order, interactive jobs
before background ones (VÖBB access is serial anyway: one throttle, one budget). Each job
is a row in the ``jobs`` table (state, progress, result) and every change is published on
the event bus (``job`` events), so the SPA shows it as a button with a progress ring, across
views and reloads.

* One queued/running job per ``key``: a second start (another click, tab or phone) joins it.
* Only queued jobs can be cancelled; a running one finishes (VÖBB flows are not stopped
  halfway).
* At startup, jobs a previous process left queued or running are marked failed ("gateway
  restarted") - never run again: renewals and orders must not repeat (hard rules 2, 9).
* Finished jobs are pruned after ``KEEP_DAYS``.

The web pages' JSON status endpoints keep their shape through ``Job.as_dict()``.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, Literal

from voebb import BACKGROUND

from .events import EventBus
from .store import Store

log = logging.getLogger(__name__)

JobState = Literal["queued", "running", "done", "failed", "cancelled"]
ACTIVE = ("queued", "running")
KEEP_DAYS = 3  # finished jobs stay in the table this long
RESTARTED = "gateway restarted"

Work = Callable[["Job"], Awaitable[None]]

# job kinds and the icon the SPA's job button suggests for each (lucide names)
KIND_ICONS = {
    "refresh_loans": "rotate-cw",
    "check_wishes": "search-check",
    "renew": "refresh-ccw",
    "order": "package",
    "scan_games": "gamepad-2",
    "return_check": "package-check",
    "canary": "activity",
    "find_editions": "search",
    "check_series": "search-check",
}


def kind_icon(kind: str) -> str:
    return KIND_ICONS.get(kind, "loader")


class JobNotFound(LookupError):
    pass


class JobNotCancellable(ValueError):
    """Only queued jobs can be cancelled."""


@dataclass
class Job:
    id: str
    kind: str
    key: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    account: str = ""
    state: JobState = "queued"
    background: bool = False
    done: int = 0
    total: int = 0
    result: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    origin: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    _runner: JobRunner | None = field(default=None, repr=False, compare=False)
    # the submitting request's context (its language for messages), run in a copy of it
    _context: contextvars.Context | None = field(default=None, repr=False, compare=False)

    @property
    def running(self) -> bool:
        """Not finished yet (queued or running) - the web pages' meaning."""
        return self.state in ACTIVE

    async def step(self, n: int = 1) -> None:
        """Progress: ``n`` more of ``total`` done (stored and published)."""
        self.done += n
        if self._runner:
            await self._runner.save(self)

    def row(self) -> dict[str, Any]:
        """The job as stored and as the SPA gets it."""
        return {
            "id": self.id,
            "kind": self.kind,
            "key": self.key,
            "args": self.args,
            "account": self.account,
            "state": self.state,
            "background": self.background,
            "done": self.done,
            "total": self.total,
            "result": self.result,
            "error": self.error,
            "origin": self.origin,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    def as_dict(self) -> dict[str, Any]:
        """The shape the server-rendered pages poll (``started_at`` = when it was asked for)."""
        return {
            "id": self.id,
            "state": self.state,
            "running": self.running,
            "done": self.done,
            "total": self.total,
            "started_at": self.created_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "result": self.result,
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Job:
        return cls(**{k: row[k] for k in Job.__dataclass_fields__ if k in row})


class JobRunner:
    KEEP = 3600  # get(key): a finished job is still shown this long (web pages)

    def __init__(self, store: Store, bus: EventBus | None = None) -> None:
        self.store = store
        self.bus = bus or EventBus()
        self._queue: list[Job] = []
        self._work: dict[str, Work] = {}
        self._jobs: dict[str, Job] = {}  # this process's jobs (active + recent)
        self._by_key: dict[str, Job] = {}  # latest job per key
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._current: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()  # run(): untracked helpers
        self._last_id = 0

    # ------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Fail what a previous process left unfinished, prune old jobs, start the worker."""
        if n := await self.store.jobs_fail_unfinished(RESTARTED):
            log.warning("%d job(s) left unfinished by the last run marked failed", n)
        await self.store.jobs_prune(time.time() - KEEP_DAYS * 86400)
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._loop(), name="job-runner")

    async def aclose(self) -> None:
        tasks = [t for t in (self._worker, self._current, *self._tasks) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def run(self, work: Coroutine[Any, Any, None], *, name: str) -> asyncio.Task:
        """An untracked helper task (no VÖBB job: e.g. resolving a wish in the background)."""
        task = asyncio.create_task(work, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # -------------------------------------------------------------- submit

    def _new_id(self) -> str:
        micros = max(time.time_ns() // 1000, self._last_id + 1)  # strictly increasing
        self._last_id = micros
        return f"{micros:016d}"

    async def submit(
        self,
        kind: str,
        work: Work,
        *,
        key: str = "",
        total: int = 0,
        args: dict[str, Any] | None = None,
        account: str = "",
        origin: str = "",
        background: bool = False,
        result: dict[str, Any] | None = None,
    ) -> Job:
        """Queue ``work(job)``; returns the job (the running one with the same ``key``, if
        any - it is joined, not started twice)."""
        if key and (existing := self.get(key)) and existing.running:
            return existing
        job = Job(
            id=self._new_id(),
            kind=kind,
            key=key,
            args=dict(args or {}),
            account=account,
            background=background,
            total=total,
            result=dict(result or {}),
            origin=origin[:200],
            _runner=self,
            _context=contextvars.copy_context(),
        )
        self._jobs[job.id] = job
        if key:
            self._by_key[key] = job
        self._work[job.id] = work
        self._queue.append(job)
        await self.save(job)
        self._ensure_worker()
        self._wake.set()
        return job

    # ---------------------------------------------------------------- read

    def get(self, key: str) -> Job | None:
        """The latest job with this key from this process (finished ones for KEEP)."""
        job = self._by_key.get(key)
        if job and not job.running and time.time() - (job.finished_at or 0) > self.KEEP:
            del self._by_key[key]
            return None
        return job

    async def find(self, job_id: str) -> Job | None:
        if job := self._jobs.get(job_id):
            return job
        row = await self.store.job_get(job_id)
        return Job.from_row(row) if row else None

    async def list(self, *, active: bool = False, limit: int = 50) -> list[Job]:
        return [
            self._jobs.get(row["id"]) or Job.from_row(row)
            for row in await self.store.jobs(active=active, limit=limit)
        ]

    # -------------------------------------------------------------- cancel

    async def cancel(self, job_id: str) -> Job:
        job = await self.find(job_id)
        if job is None:
            raise JobNotFound(job_id)
        if job.state != "queued" or job not in self._queue:
            raise JobNotCancellable(
                f"job {job_id} is {job.state}; only queued jobs can be cancelled"
            )
        self._queue.remove(job)
        self._work.pop(job.id, None)
        job.state = "cancelled"
        job.finished_at = time.time()
        await self.save(job)
        return job

    # ----------------------------------------------------------------- run

    async def save(self, job: Job) -> None:
        """Store the row and publish it."""
        await self.store.job_put(job.row())
        self.bus.publish("job", job.row())

    def _next(self) -> Job | None:
        for background in (False, True):
            for job in self._queue:
                if job.background == background:
                    return job
        return None

    async def _loop(self) -> None:
        while True:
            job = self._next()
            if job is None:
                self._wake.clear()
                await self._wake.wait()
                continue
            self._queue.remove(job)
            await self._execute(job, self._work.pop(job.id))

    async def _execute(self, job: Job, work: Work) -> None:
        job.state = "running"
        job.started_at = time.time()
        await self.save(job)

        async def call() -> None:
            BACKGROUND.set(job.background)  # this task's own context
            await work(job)

        self._current = asyncio.create_task(
            call(), name=f"job:{job.kind}:{job.id}", context=job._context
        )
        job._context = None
        try:
            await self._current
        except asyncio.CancelledError:
            job.state, job.error = "failed", "gateway stopped"
            job.finished_at = time.time()
            with suppress(Exception):  # else the next start marks it failed anyway
                await asyncio.shield(self.save(job))
            raise
        except Exception as err:  # the job shows it; the log has the trace
            log.exception("job %s (%s) failed", job.id, job.kind)
            job.error = job.error or str(err)[:200] or type(err).__name__
        finally:
            self._current = None
        if job.state == "running":
            job.state = "failed" if job.error else "done"
            job.finished_at = time.time()
            await self.save(job)
        if len(self._jobs) > 200:  # keep this process's memory small
            for old in [j for j in self._jobs.values() if not j.running][:100]:
                self._jobs.pop(old.id, None)
        await self.store.jobs_prune(time.time() - KEEP_DAYS * 86400)
