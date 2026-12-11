"""SQLite persistence: response cache, wishlist, and an event log.

One file (data/gateway.sqlite3), easy to back up. aiosqlite keeps it off the
event loop. Schema changes: bump SCHEMA_VERSION and add a migration step.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic_core import to_jsonable_python

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    fetched_at  REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS wishlist (
    item_id             TEXT PRIMARY KEY,
    title               TEXT NOT NULL DEFAULT '',
    author              TEXT NOT NULL DEFAULT '',
    note                TEXT NOT NULL DEFAULT '',
    branches            TEXT NOT NULL DEFAULT '[]',  -- only alert for these (empty = any)
    added_at            REAL NOT NULL,
    last_checked_at     REAL,
    available           INTEGER,                     -- NULL = never checked / unknown
    available_branches  TEXT NOT NULL DEFAULT '[]',
    available_since     REAL,
    last_error          TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       REAL NOT NULL,
    kind     TEXT NOT NULL,
    payload  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS loan_history (
    key           TEXT PRIMARY KEY,              -- barcode, or title|author when missing
    title         TEXT NOT NULL,
    author        TEXT NOT NULL DEFAULT '',
    media_type    TEXT NOT NULL DEFAULT '',
    library       TEXT NOT NULL DEFAULT '',
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL,
    returned_at   REAL                           -- inferred: absent from a later poll
);
CREATE TABLE IF NOT EXISTS followed_authors (
    name             TEXT PRIMARY KEY,
    added_at         REAL NOT NULL,
    last_checked_at  REAL,
    known            TEXT NOT NULL DEFAULT '[]'  -- match keys of titles already reported
);
"""


@dataclass
class CacheEntry:
    value: Any  # JSON-decoded
    fetched_at: float
    expires_at: float

    @property
    def fresh(self) -> bool:
        return time.time() < self.expires_at

    @property
    def age_seconds(self) -> float:
        return time.time() - self.fetched_at


@dataclass
class WishlistEntry:
    item_id: str
    title: str = ""
    author: str = ""
    note: str = ""
    branches: list[str] = field(default_factory=list)
    added_at: float = 0.0
    last_checked_at: float | None = None
    available: bool | None = None
    available_branches: list[str] = field(default_factory=list)
    available_since: float | None = None
    last_error: str | None = None


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.executescript(SCHEMA)
        await self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        await self._db.commit()

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Store not opened")
        return self._db

    # ------------------------------------------------------------------ cache

    async def cache_get(self, key: str) -> CacheEntry | None:
        async with self.db.execute(
            "SELECT value, fetched_at, expires_at FROM cache WHERE key = ?", (key,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return CacheEntry(json.loads(row["value"]), row["fetched_at"], row["expires_at"])

    async def cache_put(self, key: str, value: Any, ttl: float) -> CacheEntry:
        now = time.time()
        payload = json.dumps(to_jsonable_python(value))
        await self.db.execute(
            "INSERT OR REPLACE INTO cache (key, value, fetched_at, expires_at) VALUES (?, ?, ?, ?)",
            (key, payload, now, now + ttl),
        )
        await self.db.commit()
        return CacheEntry(json.loads(payload), now, now + ttl)

    async def cache_expire(self, key: str) -> None:
        """Mark an entry stale (keeps the value as fallback)."""
        await self.db.execute("UPDATE cache SET expires_at = 0 WHERE key = ?", (key,))
        await self.db.commit()

    async def cache_purge(self, older_than: float) -> None:
        await self.db.execute("DELETE FROM cache WHERE fetched_at < ?", (time.time() - older_than,))
        await self.db.commit()

    # --------------------------------------------------------------- wishlist

    @staticmethod
    def _wish(row: aiosqlite.Row) -> WishlistEntry:
        return WishlistEntry(
            item_id=row["item_id"],
            title=row["title"],
            author=row["author"],
            note=row["note"],
            branches=json.loads(row["branches"]),
            added_at=row["added_at"],
            last_checked_at=row["last_checked_at"],
            available=None if row["available"] is None else bool(row["available"]),
            available_branches=json.loads(row["available_branches"]),
            available_since=row["available_since"],
            last_error=row["last_error"],
        )

    async def wishlist_all(self) -> list[WishlistEntry]:
        async with self.db.execute("SELECT * FROM wishlist ORDER BY added_at") as cur:
            return [self._wish(r) for r in await cur.fetchall()]

    async def wishlist_get(self, item_id: str) -> WishlistEntry | None:
        async with self.db.execute("SELECT * FROM wishlist WHERE item_id = ?", (item_id,)) as cur:
            row = await cur.fetchone()
        return self._wish(row) if row else None

    async def wishlist_add(
        self,
        item_id: str,
        *,
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
    ) -> WishlistEntry:
        await self.db.execute(
            """INSERT INTO wishlist (item_id, title, author, note, branches, added_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(item_id) DO UPDATE SET
                 title = COALESCE(NULLIF(excluded.title, ''), title),
                 author = COALESCE(NULLIF(excluded.author, ''), author),
                 note = excluded.note, branches = excluded.branches""",
            (item_id, title, author, note, json.dumps(branches or []), time.time()),
        )
        await self.db.commit()
        entry = await self.wishlist_get(item_id)
        assert entry is not None
        return entry

    async def wishlist_remove(self, item_id: str) -> bool:
        cur = await self.db.execute("DELETE FROM wishlist WHERE item_id = ?", (item_id,))
        await self.db.commit()
        return cur.rowcount > 0

    async def wishlist_next_due(self, min_age_seconds: float) -> WishlistEntry | None:
        """The entry checked longest ago (never-checked first), if old enough."""
        async with self.db.execute(
            """SELECT * FROM wishlist
               WHERE last_checked_at IS NULL OR last_checked_at < ?
               ORDER BY last_checked_at IS NOT NULL, last_checked_at LIMIT 1""",
            (time.time() - min_age_seconds,),
        ) as cur:
            row = await cur.fetchone()
        return self._wish(row) if row else None

    async def wishlist_record_check(
        self,
        item_id: str,
        *,
        available: bool | None,
        branches: list[str],
        error: str | None = None,
    ) -> tuple[WishlistEntry | None, WishlistEntry | None]:
        """Store a check result; returns (before, after) for change detection."""
        before = await self.wishlist_get(item_id)
        if before is None:
            return None, None
        now = time.time()
        since = before.available_since
        if available and not before.available:
            since = now
        elif not available:
            since = None
        await self.db.execute(
            """UPDATE wishlist SET last_checked_at = ?, available = ?, available_branches = ?,
                   available_since = ?, last_error = ? WHERE item_id = ?""",
            (
                now,
                None if available is None else int(available),
                json.dumps(branches),
                since,
                error,
                item_id,
            ),
        )
        await self.db.commit()
        return before, await self.wishlist_get(item_id)

    # ------------------------------------------------------------ loan history

    async def history_record(self, loans: list[dict[str, str]]) -> None:
        """Upsert the currently borrowed items; mark vanished ones as returned."""
        now = time.time()
        keys = []
        for loan in loans:
            key = loan.get("barcode") or f"{loan['title']}|{loan.get('author', '')}"
            keys.append(key)
            await self.db.execute(
                """INSERT INTO loan_history (key, title, author, media_type, library, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET last_seen = excluded.last_seen, returned_at = NULL""",
                (
                    key,
                    loan["title"],
                    loan.get("author", ""),
                    loan.get("media_type", ""),
                    loan.get("library", ""),
                    now,
                    now,
                ),
            )
        marks = ",".join("?" * len(keys)) or "''"
        await self.db.execute(
            f"UPDATE loan_history SET returned_at = ? WHERE returned_at IS NULL AND key NOT IN ({marks})",
            (now, *keys),
        )
        await self.db.commit()

    async def history(self, limit: int = 200) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM loan_history ORDER BY first_seen DESC LIMIT ?", (limit,)
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]

    # -------------------------------------------------------- followed authors

    async def authors(self) -> list[dict[str, Any]]:
        async with self.db.execute("SELECT * FROM followed_authors ORDER BY name") as cur:
            rows = await cur.fetchall()
        return [{**dict(r), "known": json.loads(r["known"])} for r in rows]

    async def author_follow(self, name: str) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO followed_authors (name, added_at) VALUES (?, ?)",
            (name, time.time()),
        )
        await self.db.commit()

    async def author_unfollow(self, name: str) -> bool:
        cur = await self.db.execute("DELETE FROM followed_authors WHERE name = ?", (name,))
        await self.db.commit()
        return cur.rowcount > 0

    async def author_checked(self, name: str, known: list[str]) -> None:
        await self.db.execute(
            "UPDATE followed_authors SET last_checked_at = ?, known = ? WHERE name = ?",
            (time.time(), json.dumps(known), name),
        )
        await self.db.commit()

    # ----------------------------------------------------------------- events

    async def event(self, kind: str, **payload: Any) -> None:
        await self.db.execute(
            "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
            (time.time(), kind, json.dumps(to_jsonable_python(payload))),
        )
        await self.db.commit()

    async def count_events(self, kind: str, since: float) -> int:
        async with self.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind = ? AND ts >= ?", (kind, since)
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT ts, kind, payload FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [{"ts": r["ts"], "kind": r["kind"], **json.loads(r["payload"])} for r in rows]
