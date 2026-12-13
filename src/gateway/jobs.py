"""Background jobs the web app starts and the page polls (wishlist check, loans refresh).

One job per key at a time; a second start while it runs returns the running one. State
lives in memory only (a restart forgets it - the data it produced is in the store)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class Job:
    key: str
    total: int = 0
    done: int = 0
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    error: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def running(self) -> bool:
        return self.finished_at is None

    def step(self, n: int = 1) -> None:
        self.done += n

    def as_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "done": self.done,
            "total": self.total,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "result": self.result,
        }


class Jobs:
    KEEP = 3600  # finished jobs are remembered this long (for "last refreshed" and results)

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._tasks: set[asyncio.Task] = set()

    def run(self, work: Coroutine[Any, Any, None], *, name: str) -> asyncio.Task:
        task = asyncio.create_task(work, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def get(self, key: str) -> Job | None:
        job = self._jobs.get(key)
        if job and not job.running and time.time() - (job.finished_at or 0) > self.KEEP:
            del self._jobs[key]
            return None
        return job

    def start(self, key: str, work: Callable[[Job], Awaitable[None]], total: int = 0) -> Job:
        """Run ``work(job)`` in the background unless a job with this key is running."""
        for existing in tuple(self._jobs):
            self.get(existing)
        if (job := self.get(key)) and job.running:
            return job
        job = Job(key, total=total)
        self._jobs[key] = job

        async def run() -> None:
            try:
                await work(job)
            except Exception as err:  # the page shows it; the log has the trace
                log.exception("job %s failed", key)
                job.error = str(err)[:200] or type(err).__name__
            finally:
                job.finished_at = time.time()

        job.task = self.run(run(), name=f"job:{key}")
        return job

    async def aclose(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
