"""Event bus for the SPA's event stream (``GET /web/api/events``, docs/SPA_API.md).

In memory, one per process. Every event gets a monotonic integer id; the last ``size``
events stay in a ring buffer, so a client that reconnects with ``Last-Event-ID`` gets what
it missed. If its id is older than the buffer (or from before a restart: ids start at the
boot time in milliseconds) it gets one ``reset`` event instead and refetches everything.

Event types:

* ``job`` - a job row changed (queued, progress, finished; gateway.jobs)
* ``invalidate`` - ``{"keys": ["account:anna", ...]}``: cached data changed, refetch views
  that show it (cache key convention ``<kind>:<account>``, docs/MULTI_ACCOUNT.md)
* ``reset`` - the stream cannot replay what was missed: refetch everything

Publishing never blocks and never raises: a subscriber that falls too far behind gets a
``reset`` and its backlog is dropped.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

RING_SIZE = 500  # events kept for Last-Event-ID replay
QUEUE_SIZE = 1000  # per subscriber; beyond that it gets a reset


@dataclass(frozen=True)
class Event:
    id: int
    type: str
    data: dict[str, Any] = field(default_factory=dict)


class EventBus:
    def __init__(self, size: int = RING_SIZE, *, start: int | None = None) -> None:
        # ids continue from the boot time (ms): ids of an earlier process are always lower
        self._last = int(time.time() * 1000) if start is None else start
        self.boot_id = self._last
        self._ring: deque[Event] = deque(maxlen=size)
        self._subscribers: set[asyncio.Queue[Event]] = set()

    @property
    def last_id(self) -> int:
        return self._last

    @property
    def subscribers(self) -> int:
        return len(self._subscribers)

    def publish(self, type_: str, data: dict[str, Any] | None = None) -> Event:
        self._last += 1
        event = Event(self._last, type_, data or {})
        self._ring.append(event)
        for queue in tuple(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # too slow: drop its backlog, tell it to refetch
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(Event(self._last, "reset"))
        return event

    def invalidate(self, keys: Iterable[str]) -> Event | None:
        keys = list(dict.fromkeys(k for k in keys if k))
        return self.publish("invalidate", {"keys": keys}) if keys else None

    def since(self, last_id: int) -> list[Event] | None:
        """Events after ``last_id``; None when they are no longer all known (gap)."""
        if last_id >= self._last:
            return []
        if last_id < self.boot_id:
            return None  # from before this process started
        if self._ring and last_id < self._ring[0].id - 1:
            return None  # fell out of the ring buffer
        return [e for e in self._ring if e.id > last_id]

    async def stream(self, last_id: int | None = None) -> AsyncIterator[Event]:
        """Live events, after replaying those missed since ``last_id`` (a ``reset`` if
        that is not possible). Subscribes before replaying, so nothing falls between."""
        queue: asyncio.Queue[Event] = asyncio.Queue(QUEUE_SIZE)
        self._subscribers.add(queue)
        try:
            sent = self._last if last_id is None else last_id
            if last_id is not None:
                missed = self.since(last_id)
                if missed is None:
                    yield Event(self._last, "reset")
                    sent = self._last
                else:
                    for event in missed:
                        yield event
                        sent = event.id
            while True:
                event = await queue.get()
                if event.id <= sent and event.type != "reset":
                    continue  # already replayed
                sent = event.id
                yield event
        finally:
            self._subscribers.discard(queue)


def parse_last_event_id(value: str | None) -> int | None:
    """The Last-Event-ID header (or ``?last_event_id=``) as an int; None if absent or bad."""
    try:
        return int((value or "").strip()) if value and value.strip() else None
    except ValueError:
        return None
