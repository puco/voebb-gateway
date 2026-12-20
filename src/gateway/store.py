"""SQLite persistence: response cache, wishlist, and an event log.

One file (data/gateway.sqlite3), easy to back up. aiosqlite keeps it off the
event loop. Schema changes: bump SCHEMA_VERSION and add a migration step.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic_core import to_jsonable_python

from books.isbn import normalize

SCHEMA_VERSION = 12  # v12: canonical DNB series IDs; v11: games watch list and return checks

# Shared tables, unchanged since v1.
SHARED = """
CREATE TABLE IF NOT EXISTS cache (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    fetched_at  REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       REAL NOT NULL,
    kind     TEXT NOT NULL,
    payload  TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
"""

# Games index (v4, docs/GAMES.md): catalogue data, shared by everyone. One row per title and
# search scope (branch); availability is the result list's label for that branch.
GAME_TABLES = """
CREATE TABLE IF NOT EXISTS games (
    item_id       TEXT NOT NULL,
    branch        TEXT NOT NULL,                 -- VÖBB search scope, e.g. 'Pankow: Bibliothek am Wasserturm'
    title         TEXT NOT NULL,
    platform      TEXT NOT NULL DEFAULT '',      -- switch, switch2, ps5, ...
    year          TEXT NOT NULL DEFAULT '',
    ean           TEXT NOT NULL DEFAULT '',
    available     INTEGER,                       -- NULL = unknown
    availability  TEXT NOT NULL DEFAULT '',
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL,
    PRIMARY KEY (item_id, branch)
);
CREATE TABLE IF NOT EXISTS game_scans (
    branch       TEXT PRIMARY KEY,
    started_at   REAL NOT NULL,                  -- last attempt (rate limit)
    finished_at  REAL,                           -- last successful scan
    hits         INTEGER NOT NULL DEFAULT 0,
    complete     INTEGER NOT NULL DEFAULT 0,     -- all result pages read
    error        TEXT
);
"""

WATCH_TABLES = """
CREATE TABLE IF NOT EXISTS watched_games (
    account          TEXT NOT NULL,  -- reader id (same convention as wishlist)
    item_id          TEXT NOT NULL,
    title            TEXT NOT NULL,
    kind             TEXT NOT NULL,
    notify           INTEGER NOT NULL,
    created_at       REAL NOT NULL,
    last_attempt_at  REAL NOT NULL,
    branch_state     TEXT NOT NULL,  -- JSON: branch -> on the shelf (true/false/null)
    PRIMARY KEY (account, item_id)
);
CREATE INDEX IF NOT EXISTS watched_games_item ON watched_games (item_id);
"""

RETURN_CHECK_TABLES = """
CREATE TABLE IF NOT EXISTS return_checks (
    site        TEXT PRIMARY KEY,
    result      TEXT NOT NULL,
    pending     TEXT NOT NULL,
    recheck_at  REAL
);
CREATE INDEX IF NOT EXISTS return_checks_due ON return_checks (recheck_at)
    WHERE recheck_at IS NOT NULL;
"""

# Readers (v6, docs/READERS.md): the people whose reading and wishes are tracked. Not the
# same as cards (VÖBB accounts) or logins (Pocket ID): a reader may have no login (a child),
# no card of their own, or share one. Seeded with one reader per card, id = the card name,
# so existing wishlist / read-mark rows (keyed by card) belong to them unchanged.
READER_TABLES = """
CREATE TABLE IF NOT EXISTS readers (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    sub         TEXT UNIQUE,                    -- Pocket ID subject of the linked login
    login_name  TEXT NOT NULL DEFAULT '',       -- that login's name, for the household page
    cards       TEXT NOT NULL DEFAULT '[]',     -- cards they borrow with, first = alerts/branches
    created_at  REAL NOT NULL
);
"""

# Jobs (v9, docs/SPA_API.md): every action that talks to VÖBB on a person's behalf, run one
# at a time by gateway.jobs.JobRunner. Finished ones are pruned after a few days; ones left
# queued/running by a restart are marked failed, never run again.
JOB_TABLES = """
CREATE TABLE IF NOT EXISTS jobs (
    id           TEXT PRIMARY KEY,               -- time-sortable (microseconds + random)
    kind         TEXT NOT NULL,                  -- refresh_loans, check_wishes, renew, ...
    key          TEXT NOT NULL DEFAULT '',       -- one queued/running job per key (joins)
    args         TEXT NOT NULL DEFAULT '{}',     -- for the label: branch, reader, titles ...
    account      TEXT NOT NULL DEFAULT '',       -- card or reader it is for ('' = several)
    state        TEXT NOT NULL,                  -- queued | running | done | failed | cancelled
    background   INTEGER NOT NULL DEFAULT 0,
    done         INTEGER NOT NULL DEFAULT 0,
    total        INTEGER NOT NULL DEFAULT 0,
    result       TEXT NOT NULL DEFAULT '{}',
    error        TEXT NOT NULL DEFAULT '',
    origin       TEXT NOT NULL DEFAULT '',       -- the SPA route that started it
    created_at   REAL NOT NULL,
    started_at   REAL,
    finished_at  REAL
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs (state);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs (created_at);
"""

JOB_COLUMNS = (
    "id", "kind", "key", "args", "account", "state", "background", "done", "total", "result",
    "error", "origin", "created_at", "started_at", "finished_at",
)  # fmt: skip
JOB_JSON = ("args", "result")

# Series subscriptions belong to readers, like wishes and followed authors.
SERIES_TABLES = """
CREATE TABLE IF NOT EXISTS followed_series (
    reader TEXT NOT NULL,
    series_key TEXT NOT NULL,
    name TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    dnb_series_ids TEXT NOT NULL DEFAULT '[]',
    language TEXT NOT NULL DEFAULT '',
    in_order INTEGER NOT NULL DEFAULT 0,
    watch_ahead INTEGER NOT NULL DEFAULT 1 CHECK (watch_ahead >= 0),
    notify_shelf INTEGER NOT NULL DEFAULT 1,
    notify_new INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_new_check REAL,
    known_volume_keys TEXT,                       -- NULL = no successful baseline yet
    pending_volume_keys TEXT NOT NULL DEFAULT '[]',
    shelf_state TEXT NOT NULL DEFAULT '{}',       -- volume key -> last check and shelf branches
    PRIMARY KEY (reader, series_key)
);
"""

SERIES_OPTIONS = (
    "author", "dnb_series_ids", "language", "in_order", "watch_ahead", "notify_shelf", "notify_new"
)  # fmt: skip

# Books a person marked as read (v5): read anywhere, not only borrowed through VÖBB. key =
# ISBN, else VÖBB item id, else "t:<normalised title>|<author surname>" (gateway/readlog.py).
READ_TABLES = """
CREATE TABLE IF NOT EXISTS read_marks (
    account    TEXT NOT NULL,
    key        TEXT NOT NULL,
    isbn       TEXT NOT NULL DEFAULT '',
    item_id    TEXT NOT NULL DEFAULT '',
    title      TEXT NOT NULL DEFAULT '',
    author     TEXT NOT NULL DEFAULT '',
    marked_at  REAL NOT NULL,
    PRIMARY KEY (account, key)
);
"""

# Per-person tables (v3: keyed by account, docs/MULTI_ACCOUNT.md).
ACCOUNT_TABLES = {
    "wishlist": """
CREATE TABLE IF NOT EXISTS wishlist (
    account             TEXT NOT NULL,
    item_id             TEXT NOT NULL,
    title               TEXT NOT NULL DEFAULT '',
    author              TEXT NOT NULL DEFAULT '',
    note                TEXT NOT NULL DEFAULT '',
    branches            TEXT NOT NULL DEFAULT '[]',  -- only alert for these (empty = any)
    added_at            REAL NOT NULL,
    last_checked_at     REAL,
    available           INTEGER,                     -- NULL = never checked / unknown
    available_branches  TEXT NOT NULL DEFAULT '[]',
    available_since     REAL,
    last_error          TEXT,
    PRIMARY KEY (account, item_id)
)""",
    "loan_history": """
CREATE TABLE IF NOT EXISTS loan_history (
    account       TEXT NOT NULL,
    key           TEXT NOT NULL,                 -- barcode, or title|author when missing
    title         TEXT NOT NULL,
    author        TEXT NOT NULL DEFAULT '',
    media_type    TEXT NOT NULL DEFAULT '',
    library       TEXT NOT NULL DEFAULT '',
    first_seen    REAL NOT NULL,
    last_seen     REAL NOT NULL,
    returned_at   REAL,                          -- inferred: absent from a later poll
    isbn          TEXT NOT NULL DEFAULT '',      -- v5: from the cover lookup, when known
    item_id       TEXT NOT NULL DEFAULT '',      -- v5: exact VÖBB record, when known
    PRIMARY KEY (account, key)
)""",
    "followed_authors": """
CREATE TABLE IF NOT EXISTS followed_authors (
    account          TEXT NOT NULL,
    name             TEXT NOT NULL,
    added_at         REAL NOT NULL,
    last_checked_at  REAL,
    known            TEXT NOT NULL DEFAULT '[]', -- match keys of titles already reported
    PRIMARY KEY (account, name)
)""",
}

# v2 shapes of the per-person tables, to bring v1/v2 files up to date before migrating.
V2_TABLES = """
CREATE TABLE IF NOT EXISTS wishlist (
    item_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '', branches TEXT NOT NULL DEFAULT '[]', added_at REAL NOT NULL,
    last_checked_at REAL, available INTEGER, available_branches TEXT NOT NULL DEFAULT '[]',
    available_since REAL, last_error TEXT
);
CREATE TABLE IF NOT EXISTS loan_history (
    key TEXT PRIMARY KEY, title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
    media_type TEXT NOT NULL DEFAULT '', library TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL, last_seen REAL NOT NULL, returned_at REAL
);
CREATE TABLE IF NOT EXISTS followed_authors (
    name TEXT PRIMARY KEY, added_at REAL NOT NULL, last_checked_at REAL,
    known TEXT NOT NULL DEFAULT '[]'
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
    account: str = "default"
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
    series: str = ""  # the series it belongs to, e.g. "Woodwalkers" ("" = none known)
    series_number: int | None = None  # its volume number in that series

    @property
    def pending(self) -> bool:
        """Added from book metadata; the VÖBB record is still to be found (docs/WEB.md)."""
        return self.item_id.startswith(PENDING_PREFIX)

    @property
    def pending_isbn(self) -> str:
        rest = self.item_id.removeprefix(PENDING_PREFIX)
        return (normalize(rest) or "") if self.pending and "|" not in rest else ""


PENDING_PREFIX = "find:"


def pending_key(isbn: str = "", title: str = "", author: str = "") -> str:
    """Wishlist key for a book whose VÖBB record is not known yet."""
    if isbn:
        return PENDING_PREFIX + (normalize(isbn) or isbn)
    return PENDING_PREFIX + " ".join(f"{title}|{author}".casefold().split())[:200]


class Store:
    def __init__(self, path: Path, *, default_account: str = "default") -> None:
        self.path = path
        # rows from a pre-v3 (single-card) file are assigned to this account
        self.default_account = default_account
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._migrate()

    async def _migrate(self) -> None:
        db = self.db
        async with db.execute("PRAGMA user_version") as cur:
            row = await cur.fetchone()
        version = int(row[0]) if row else 0
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"{self.path} has schema v{version}, this gateway knows v{SCHEMA_VERSION}"
            )
        async with db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wishlist'"
        ) as cur:
            has_tables = await cur.fetchone() is not None
        await db.executescript(SHARED)
        if has_tables and version < 3:
            await db.executescript(V2_TABLES)  # v1 files lack some tables
            await self._migrate_v2_to_v3()
        for ddl in ACCOUNT_TABLES.values():
            await db.execute(ddl)
        await db.executescript(GAME_TABLES)  # v3 -> v4: new tables only
        await db.executescript(READ_TABLES)  # v4 -> v5: a new table and two columns
        await self._add_columns(
            "loan_history",
            {"isbn": "TEXT NOT NULL DEFAULT ''", "item_id": "TEXT NOT NULL DEFAULT ''"},
        )
        await db.executescript(READER_TABLES)  # v5 -> v6: readers, who marked, return review
        await self._add_columns("read_marks", {"marked_by": "TEXT NOT NULL DEFAULT ''"})
        # when the book was read (ISO date, YYYY-MM or YYYY; '' = unknown), not when it was marked
        await self._add_columns("read_marks", {"read_on": "TEXT NOT NULL DEFAULT ''"})
        await self._add_columns("loan_history", {"review": "TEXT"})  # pending | read | skip
        # v6 -> v7: a wish's series, so the wishlist can show and sort by volume number
        await self._add_columns(
            "wishlist", {"series": "TEXT NOT NULL DEFAULT ''", "series_number": "INTEGER"}
        )
        # v7 -> v8: what VÖBB said a branch has (its hit count), to see a truncated index
        await self._add_columns(
            "game_scans",
            {"advertised": "INTEGER", "truncated": "INTEGER NOT NULL DEFAULT 0"},
        )
        await db.executescript(JOB_TABLES)  # v8 -> v9: a new table only
        await db.executescript(SERIES_TABLES)  # v9 -> v10: a new table only
        await db.executescript(WATCH_TABLES)  # v10 -> v11: new tables only
        await db.executescript(RETURN_CHECK_TABLES)
        if version < 12:
            async with db.execute(
                "SELECT reader, series_key, dnb_series_ids FROM followed_series"
            ) as cur:
                follows = await cur.fetchall()
            await db.executemany(
                "UPDATE followed_series SET dnb_series_ids = ? WHERE reader = ? AND series_key = ?",
                [
                    (json.dumps(sorted(set(json.loads(ids)))), reader, key)
                    for reader, key, ids in follows
                ],
            )
        await db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        await db.commit()

    async def _add_columns(self, table: str, columns: dict[str, str]) -> None:
        async with self.db.execute(f"PRAGMA table_info({table})") as cur:
            have = {r["name"] for r in await cur.fetchall()}
        for name, ddl in columns.items():
            if name not in have:
                await self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    async def _migrate_v2_to_v3(self) -> None:
        """Add the account column (part of each primary key): rebuild the three per-person
        tables in one transaction, existing rows go to ``default_account``."""
        db = self.db
        await db.commit()
        await db.execute("BEGIN")
        try:
            for table, ddl in ACCOUNT_TABLES.items():
                async with db.execute(f"PRAGMA table_info({table})") as cur:
                    columns = [r["name"] for r in await cur.fetchall()]
                await db.execute(f"ALTER TABLE {table} RENAME TO {table}_v2")
                await db.execute(ddl)
                cols = ", ".join(columns)
                await db.execute(
                    f"INSERT INTO {table} (account, {cols}) SELECT ?, {cols} FROM {table}_v2",
                    (self.default_account,),
                )
                await db.execute(f"DROP TABLE {table}_v2")
            await db.execute("PRAGMA user_version=3")
            await db.commit()
        except BaseException:
            await db.rollback()
            raise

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
        now = time.time()
        await self.db.execute(
            "DELETE FROM cache WHERE expires_at <= ? AND fetched_at < ?", (now, now - older_than)
        )
        await self.db.commit()

    # --------------------------------------------------------------- wishlist

    @staticmethod
    def _wish(row: aiosqlite.Row) -> WishlistEntry:
        return WishlistEntry(
            item_id=row["item_id"],
            account=row["account"],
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
            series=row["series"],
            series_number=row["series_number"],
        )

    async def wishlist_all(self, account: str | None) -> list[WishlistEntry]:
        """One person's wishlist; ``account=None`` = everyone's."""
        sql, args = "SELECT * FROM wishlist", ()
        if account is not None:
            sql, args = sql + " WHERE account = ?", (account,)
        async with self.db.execute(sql + " ORDER BY added_at", args) as cur:
            return [self._wish(r) for r in await cur.fetchall()]

    async def wishlist_get(self, account: str, item_id: str) -> WishlistEntry | None:
        async with self.db.execute(
            "SELECT * FROM wishlist WHERE account = ? AND item_id = ?", (account, item_id)
        ) as cur:
            row = await cur.fetchone()
        return self._wish(row) if row else None

    async def wishlist_add(
        self,
        account: str,
        item_id: str,
        *,
        title: str = "",
        author: str = "",
        note: str = "",
        branches: list[str] | None = None,
        series: str = "",
        series_number: int | None = None,
        added_at: float | None = None,
    ) -> WishlistEntry:
        """Add a wish or update its title, author, note, branches and series (kept when the
        update leaves them empty). ``added_at`` keeps a replaced wish's place in the list."""
        await self.db.execute(
            """INSERT INTO wishlist (account, item_id, title, author, note, branches, added_at,
                                     series, series_number)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(account, item_id) DO UPDATE SET
                 title = COALESCE(NULLIF(excluded.title, ''), title),
                 author = COALESCE(NULLIF(excluded.author, ''), author),
                 note = excluded.note, branches = excluded.branches,
                 series = COALESCE(NULLIF(excluded.series, ''), series),
                 series_number = COALESCE(excluded.series_number, series_number)""",
            (
                account,
                item_id,
                title,
                author,
                note,
                json.dumps(branches or []),
                added_at or time.time(),
                series,
                series_number,
            ),
        )
        await self.db.commit()
        entry = await self.wishlist_get(account, item_id)
        assert entry is not None
        return entry

    async def wishlist_remove(self, account: str, item_id: str) -> bool:
        cur = await self.db.execute(
            "DELETE FROM wishlist WHERE account = ? AND item_id = ?", (account, item_id)
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def wishlist_next_due(self, min_age_seconds: float) -> WishlistEntry | None:
        """The entry checked longest ago (never-checked first), if old enough - across
        all accounts, so the background checks rotate fairly between people."""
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
        account: str,
        item_id: str,
        *,
        available: bool | None,
        branches: list[str],
        error: str | None = None,
    ) -> tuple[WishlistEntry | None, WishlistEntry | None]:
        """Store a check result; returns (before, after) for change detection."""
        before = await self.wishlist_get(account, item_id)
        if before is None:
            return None, None
        now = time.time()
        if error is not None:
            await self.db.execute(
                "UPDATE wishlist SET last_checked_at = ?, last_error = ? "
                "WHERE account = ? AND item_id = ?",
                (now, error, account, item_id),
            )
            await self.db.commit()
            return before, await self.wishlist_get(account, item_id)
        since = before.available_since
        if available and not before.available:
            since = now
        elif not available:
            since = None
        await self.db.execute(
            """UPDATE wishlist SET last_checked_at = ?, available = ?, available_branches = ?,
                   available_since = ?, last_error = ? WHERE account = ? AND item_id = ?""",
            (
                now,
                None if available is None else int(available),
                json.dumps(branches),
                since,
                error,
                account,
                item_id,
            ),
        )
        await self.db.commit()
        return before, await self.wishlist_get(account, item_id)

    # ------------------------------------------------------------ loan history

    # games are played, not read: never asked "who read it?" (same rule as readlog.is_game)
    _GAME_SQL = (
        "(lower(media_type) LIKE '%konsole%' OR "
        "(lower(media_type) LIKE '%spiel%' AND lower(media_type) NOT LIKE '%hörspiel%'))"
    )

    async def history_record(
        self, account: str, loans: list[dict[str, str]]
    ) -> list[dict[str, Any]]:
        """Upsert the currently borrowed items; mark vanished ones as returned. Returns the
        loans marked returned by this call (key, title, author, media_type, library)."""
        now = time.time()
        keys = []
        for loan in loans:
            key = loan.get("barcode") or f"{loan['title']}|{loan.get('author', '')}"
            keys.append(key)
            await self.db.execute(
                """INSERT INTO loan_history
                     (account, key, title, author, media_type, library, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(account, key) DO UPDATE SET
                     last_seen = excluded.last_seen, returned_at = NULL,
                     review = CASE WHEN review = 'pending' THEN NULL ELSE review END""",
                (
                    account,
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
        async with self.db.execute(
            "UPDATE loan_history SET returned_at = ?, "
            f"review = CASE WHEN review IS NOT NULL THEN review WHEN {self._GAME_SQL} THEN 'skip' "
            "ELSE 'pending' END "
            f"WHERE account = ? AND returned_at IS NULL AND key NOT IN ({marks}) "
            "RETURNING key, title, author, media_type, library",
            (now, account, *keys),
        ) as cur:
            returned = [dict(row) for row in await cur.fetchall()]
        await self.db.commit()
        return sorted(returned, key=lambda r: r["title"].casefold())

    async def history_link(self, key: str, isbn: str = "", item_id: str = "") -> None:
        """Remember the ISBN / VÖBB record found for a loan (barcode) - outlives the cover
        cache, so returned books can still be recognised in Search and Discover."""
        await self.db.execute(
            "UPDATE loan_history SET isbn = CASE WHEN ? != '' THEN ? ELSE isbn END, "
            "item_id = CASE WHEN ? != '' THEN ? ELSE item_id END WHERE key = ?",
            (isbn, isbn, item_id, item_id, key),
        )
        await self.db.commit()

    async def history_all(self) -> list[dict[str, Any]]:
        """Everyone's loan history (read notices in Search / Discover)."""
        async with self.db.execute("SELECT * FROM loan_history") as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def history_for_bag(self, keys: set[str]) -> list[dict[str, Any]]:
        """Recover packed loans a prior account read already removed from the loan list."""
        if not keys:
            return []
        titles = {key.rpartition("|")[0] for key in keys if "|" in key}
        key_marks = ", ".join("?" * len(keys))
        title_marks = ", ".join("?" * len(titles)) or "NULL"
        async with self.db.execute(
            f"""SELECT * FROM loan_history WHERE key IN ({key_marks})
                OR (key = title || '|' || author AND title IN ({title_marks}))
                ORDER BY last_seen DESC""",
            (*keys, *titles),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def returned_pending(self, limit: int = 30) -> list[dict[str, Any]]:
        """Returned loans nobody has said "who read it?" for yet, newest first."""
        async with self.db.execute(
            f"SELECT * FROM loan_history WHERE review = 'pending' AND NOT {self._GAME_SQL} "
            "ORDER BY returned_at DESC LIMIT ?",
            (limit,),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def history_row(self, account: str, key: str) -> dict[str, Any] | None:
        async with self.db.execute(
            "SELECT * FROM loan_history WHERE account = ? AND key = ?", (account, key)
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row else None

    async def history_review(self, account: str, key: str, review: str | None) -> None:
        await self.db.execute(
            "UPDATE loan_history SET review = ? WHERE account = ? AND key = ?",
            (review, account, key),
        )
        await self.db.commit()

    # ----------------------------------------------------------------- readers

    async def readers(self) -> list[dict[str, Any]]:
        async with self.db.execute("SELECT * FROM readers ORDER BY created_at, id") as cur:
            rows = [dict(row) for row in await cur.fetchall()]
        for row in rows:
            row["cards"] = json.loads(row["cards"] or "[]")
        return rows

    async def reader_put(
        self,
        reader_id: str,
        name: str,
        *,
        cards: list[str] | None = None,
        sub: str | None = None,
        login_name: str = "",
        only_new: bool = False,
    ) -> None:
        """Create a reader, or (``only_new=False``) update name and cards."""
        verb = "INSERT OR IGNORE" if only_new else "INSERT"
        tail = (
            ""
            if only_new
            else (" ON CONFLICT(id) DO UPDATE SET name = excluded.name, cards = excluded.cards")
        )
        await self.db.execute(
            f"{verb} INTO readers (id, name, sub, login_name, cards, created_at) "
            f"VALUES (?, ?, ?, ?, ?, ?){tail}",
            (reader_id, name, sub, login_name, json.dumps(cards or []), time.time()),
        )
        await self.db.commit()

    async def reader_link(self, reader_id: str, sub: str | None, login_name: str = "") -> None:
        """Tie a login to a reader (one reader per login: unlinked elsewhere first)."""
        if sub:
            await self.db.execute(
                "UPDATE readers SET sub = NULL, login_name = '' WHERE sub = ?", (sub,)
            )
        await self.db.execute(
            "UPDATE readers SET sub = ?, login_name = ? WHERE id = ?",
            (sub, login_name if sub else "", reader_id),
        )
        await self.db.commit()

    async def reader_delete(self, reader_id: str) -> None:
        """Remove a reader and their wishes, read marks and author subscriptions."""
        for table in ("readers", "wishlist", "read_marks", "followed_authors", "watched_games"):
            column = "id" if table == "readers" else "account"
            await self.db.execute(f"DELETE FROM {table} WHERE {column} = ?", (reader_id,))
        await self.db.execute("DELETE FROM followed_series WHERE reader = ?", (reader_id,))
        await self.db.commit()

    # -------------------------------------------------------------- read marks

    async def read_marks(self, account: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM read_marks", ()
        if account is not None:
            sql, args = sql + " WHERE account = ?", (account,)
        async with self.db.execute(sql + " ORDER BY marked_at DESC", args) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def read_mark(self, account: str, key: str, **fields: str) -> bool:
        """Mark as read; False if it already was."""
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO read_marks (account, key, isbn, item_id, title, author, "
            "marked_at, marked_by, read_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                account,
                key,
                fields.get("isbn", ""),
                fields.get("item_id", ""),
                fields.get("title", ""),
                fields.get("author", ""),
                time.time(),
                fields.get("marked_by", ""),
                fields.get("read_on", ""),
            ),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def set_read_on(self, account: str, key: str, read_on: str) -> bool:
        """Date an existing read mark; False if there is none or it already had that date."""
        cur = await self.db.execute(
            "UPDATE read_marks SET read_on = ? WHERE account = ? AND key = ? AND read_on != ?",
            (read_on, account, key, read_on),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def read_unmark(self, account: str, key: str) -> bool:
        cur = await self.db.execute(
            "DELETE FROM read_marks WHERE account = ? AND key = ?", (account, key)
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def history(self, account: str, limit: int = 200) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM loan_history WHERE account = ? ORDER BY first_seen DESC LIMIT ?",
            (account, limit),
        ) as cur:
            return [dict(row) for row in await cur.fetchall()]

    # -------------------------------------------------------- followed authors

    async def authors(self, account: str | None) -> list[dict[str, Any]]:
        """One person's followed authors; ``account=None`` = everyone's."""
        sql, args = "SELECT * FROM followed_authors", ()
        if account is not None:
            sql, args = sql + " WHERE account = ?", (account,)
        async with self.db.execute(sql + " ORDER BY account, name", args) as cur:
            rows = await cur.fetchall()
        return [{**dict(r), "known": json.loads(r["known"])} for r in rows]

    async def author_follow(self, account: str, name: str) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO followed_authors (account, name, added_at) VALUES (?, ?, ?)",
            (account, name, time.time()),
        )
        await self.db.commit()

    async def author_unfollow(self, account: str, name: str) -> bool:
        cur = await self.db.execute(
            "DELETE FROM followed_authors WHERE account = ? AND name = ?", (account, name)
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def author_checked(self, account: str, name: str, known: list[str]) -> None:
        await self.db.execute(
            "UPDATE followed_authors SET last_checked_at = ?, known = ? "
            "WHERE account = ? AND name = ?",
            (time.time(), json.dumps(known), account, name),
        )
        await self.db.commit()

    # --------------------------------------------------------- followed series

    async def series_follows(
        self, reader: str | None = None, *, key: str | None = None
    ) -> list[dict[str, Any]]:
        filters = {"reader": reader, "series_key": key}
        where = " AND ".join(
            f"{column} = ?" for column, value in filters.items() if value is not None
        )
        params = tuple(value for value in filters.values() if value is not None)
        sql = "SELECT * FROM followed_series" + (f" WHERE {where}" if where else "")
        async with self.db.execute(sql + " ORDER BY reader, series_key", params) as cur:
            return [
                {
                    **dict(row),
                    "dnb_series_ids": json.loads(row["dnb_series_ids"]),
                    "in_order": bool(row["in_order"]),
                    "notify_shelf": bool(row["notify_shelf"]),
                    "notify_new": bool(row["notify_new"]),
                    "known_volume_keys": json.loads(row["known_volume_keys"] or "null"),
                    "pending_volume_keys": json.loads(row["pending_volume_keys"]),
                    "shelf_state": json.loads(row["shelf_state"]),
                }
                for row in await cur.fetchall()
            ]

    async def series_follow(self, reader: str, key: str, name: str, **options: Any) -> None:
        """Insert or update only the specified settings, keeping creation time and poll state."""
        fields = [field for field in SERIES_OPTIONS if field in options]
        if "dnb_series_ids" in options:
            options["dnb_series_ids"] = json.dumps(sorted(set(options["dnb_series_ids"])))
        values = [options[f] for f in fields]
        columns = ["reader", "series_key", "name", "created_at", "updated_at", *fields]
        updates = [f"{f} = excluded.{f}" for f in ("name", "updated_at", *fields)]
        if "dnb_series_ids" in fields:
            for f in ("last_new_check", "known_volume_keys"):
                updates.append(
                    f"{f} = CASE WHEN dnb_series_ids = excluded.dnb_series_ids THEN {f} END"
                )
            updates.append(
                "pending_volume_keys = CASE WHEN dnb_series_ids = excluded.dnb_series_ids "
                "THEN pending_volume_keys ELSE '[]' END"
            )
        now = time.time()
        await self.db.execute(
            f"INSERT INTO followed_series ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)}) "
            f"ON CONFLICT(reader, series_key) DO UPDATE SET {', '.join(updates)}",
            (reader, key, name, now, now, *values),
        )
        await self.db.commit()

    async def series_unfollow(self, reader: str, key: str) -> bool:
        cur = await self.db.execute(
            "DELETE FROM followed_series WHERE reader = ? AND series_key = ?", (reader, key)
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def series_poll_update(
        self,
        row: dict[str, Any],
        *,
        events: Sequence[tuple[str, dict[str, Any]]] = (),
        **changes: Any,
    ) -> bool:
        """Commit a poll observation and its events together if the subscription is current."""
        json_fields = ("dnb_series_ids", "known_volume_keys", "pending_volume_keys", "shelf_state")
        allowed = (*json_fields, "last_new_check")
        fields = [name for name in allowed if name in changes]
        if not fields:
            return False
        if "dnb_series_ids" in changes:
            changes["dnb_series_ids"] = sorted(set(changes["dnb_series_ids"]))
        args = [json.dumps(changes[f]) if f in json_fields else changes[f] for f in fields]
        key = (row["reader"], row["series_key"], row["updated_at"], row["last_new_check"])
        # A separate transaction keeps concurrent commits on the shared connection from
        # splitting the state change and event insert across transactions.
        async with aiosqlite.connect(self.path) as db:
            async with db.execute(
                "UPDATE followed_series SET "
                + ", ".join(f"{field} = ?" for field in fields)
                + " WHERE reader = ? AND series_key = ? AND updated_at = ?"
                " AND last_new_check IS ? AND shelf_state = ? AND pending_volume_keys = ?",
                (
                    *args,
                    *key,
                    json.dumps(row["shelf_state"]),
                    json.dumps(row["pending_volume_keys"]),
                ),
            ) as cur:
                updated = cur.rowcount > 0
            if updated and events:
                await db.executemany(
                    "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
                    [
                        (time.time(), kind, json.dumps(to_jsonable_python(data)))
                        for kind, data in events
                    ],
                )
            await db.commit()
        if updated:
            row.update(changes)
        return updated

    # ------------------------------------------------------------------ games

    async def games_upsert(self, branch: str, games: list[dict[str, Any]], now: float) -> None:
        """Insert/update the titles one scan of ``branch`` found (``last_seen = now``)."""
        for g in games:
            await self.db.execute(
                """INSERT INTO games (item_id, branch, title, platform, year, ean, available,
                                      availability, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(item_id, branch) DO UPDATE SET
                     title = excluded.title, platform = excluded.platform,
                     year = excluded.year, ean = excluded.ean, available = excluded.available,
                     availability = excluded.availability, last_seen = excluded.last_seen""",
                (
                    g["item_id"],
                    branch,
                    g["title"],
                    g.get("platform", ""),
                    g.get("year", ""),
                    g.get("ean", ""),
                    None if g.get("available") is None else int(g["available"]),
                    g.get("availability", ""),
                    now,
                    now,
                ),
            )
        await self.db.commit()

    async def games_prune(self, branch: str, before: float) -> int:
        """Drop ``branch`` rows a complete scan did not see any more."""
        cur = await self.db.execute(
            "DELETE FROM games WHERE branch = ? AND last_seen < ?", (branch, before)
        )
        await self.db.commit()
        return cur.rowcount

    async def games(
        self, platforms: list[str] | None = None, branches: list[str] | None = None
    ) -> list[dict[str, Any]]:
        """Rows of the games index (one per title and branch), title order."""
        sql, args = "SELECT * FROM games WHERE 1 = 1", []
        if platforms:
            sql += f" AND platform IN ({','.join('?' * len(platforms))})"
            args += platforms
        if branches:
            sql += f" AND branch IN ({','.join('?' * len(branches))})"
            args += branches
        async with self.db.execute(sql + " ORDER BY title COLLATE NOCASE, branch", args) as cur:
            rows = await cur.fetchall()
        return [
            {**dict(r), "available": None if r["available"] is None else bool(r["available"])}
            for r in rows
        ]

    async def game_scans(self) -> dict[str, dict[str, Any]]:
        async with self.db.execute("SELECT * FROM game_scans") as cur:
            return {r["branch"]: dict(r) for r in await cur.fetchall()}

    async def game_scan_started(self, branch: str, now: float) -> None:
        await self.db.execute(
            """INSERT INTO game_scans (branch, started_at) VALUES (?, ?)
               ON CONFLICT(branch) DO UPDATE SET started_at = excluded.started_at""",
            (branch, now),
        )
        await self.db.commit()

    async def game_scan_finished(
        self,
        branch: str,
        *,
        hits: int = 0,
        complete: bool = False,
        error: str | None = None,
        advertised: int | None = None,
        truncated: bool = False,
    ) -> None:
        """``advertised``: VÖBB's hit count (sum over the seed queries, None = unknown);
        ``truncated``: a result list had more hits than the scan read (game_max_pages)."""
        if error is not None:
            await self.db.execute(
                "UPDATE game_scans SET error = ? WHERE branch = ?", (error, branch)
            )
        else:
            await self.db.execute(
                """UPDATE game_scans SET finished_at = ?, hits = ?, complete = ?, error = NULL,
                     advertised = ?, truncated = ?
                   WHERE branch = ?""",
                (time.time(), hits, int(complete), advertised, int(truncated), branch),
            )
        await self.db.commit()

    # ------------------------------------------------------------- watched games

    async def watched_games(
        self, *, reader: str | None = None, item_id: str | None = None
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            """SELECT * FROM watched_games
               WHERE (? IS NULL OR account = ?) AND (? IS NULL OR item_id = ?)
               ORDER BY title COLLATE NOCASE, item_id, account""",
            (reader, reader, item_id, item_id),
        ) as cur:
            return [
                {
                    **dict(row),
                    "notify": bool(row["notify"]),
                    "branch_state": json.loads(row["branch_state"]),
                }
                for row in await cur.fetchall()
            ]

    async def watch_game(
        self,
        reader: str,
        item_id: str,
        title: str,
        kind: str,
        notify: bool,
        branch_state: dict[str, bool | None],
    ) -> float:
        now = time.time()
        async with self.db.execute(
            """INSERT INTO watched_games
               (account, item_id, title, kind, notify, created_at, last_attempt_at, branch_state)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(account, item_id) DO UPDATE SET
                   title = excluded.title, kind = excluded.kind, notify = excluded.notify
               RETURNING created_at""",
            (reader, item_id, title, kind, notify, now, now, json.dumps(branch_state)),
        ) as cur:
            row = await cur.fetchone()
        await self.db.commit()
        return row["created_at"]

    async def unwatch_game(self, reader: str, item_id: str) -> bool:
        cur = await self.db.execute(
            "DELETE FROM watched_games WHERE account = ? AND item_id = ?", (reader, item_id)
        )
        await self.db.commit()
        return bool(cur.rowcount)

    async def watched_games_due(
        self, before: float, limit: int, reader: str | None = None
    ) -> list[str]:
        async with self.db.execute(
            """SELECT item_id FROM watched_games WHERE (? IS NULL OR account = ?)
               GROUP BY item_id HAVING min(last_attempt_at) <= ?
               ORDER BY min(last_attempt_at), item_id LIMIT ?""",
            (reader, reader, before, limit),
        ) as cur:
            return [row["item_id"] for row in await cur.fetchall()]

    async def watched_game_attempt(self, item_id: str) -> None:
        await self.db.execute(
            "UPDATE watched_games SET last_attempt_at = ? WHERE item_id = ?", (time.time(), item_id)
        )
        await self.db.commit()

    async def watched_game_state(
        self, reader: str, item_id: str, state: dict[str, bool | None]
    ) -> None:
        await self.db.execute(
            "UPDATE watched_games SET branch_state = ? WHERE account = ? AND item_id = ?",
            (json.dumps(state), reader, item_id),
        )
        await self.db.commit()

    # ------------------------------------------------------------ return checks

    async def return_check_get(self, site: str) -> dict[str, Any] | None:
        async with self.db.execute("SELECT * FROM return_checks WHERE site = ?", (site,)) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return {
            **dict(row),
            "result": json.loads(row["result"]),
            "pending": json.loads(row["pending"]),
        }

    async def return_check_put(
        self, site: str, result: dict[str, Any], pending: dict[str, Any], recheck_at: float | None
    ) -> None:
        await self.db.execute(
            """INSERT INTO return_checks (site, result, pending, recheck_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(site) DO UPDATE SET result = excluded.result,
                   pending = excluded.pending, recheck_at = excluded.recheck_at""",
            (
                site,
                json.dumps(to_jsonable_python(result)),
                json.dumps(to_jsonable_python(pending)),
                recheck_at,
            ),
        )
        await self.db.commit()

    async def return_check_due(self, now: float) -> str | None:
        async with self.db.execute(
            "SELECT site FROM return_checks WHERE recheck_at <= ? ORDER BY recheck_at, site LIMIT 1",
            (now,),
        ) as cur:
            row = await cur.fetchone()
        return row["site"] if row else None

    async def return_checks_claimed(self) -> list[str]:
        async with self.db.execute(
            "SELECT site FROM return_checks WHERE json_extract(pending, '$.claim') IS NOT NULL"
        ) as cur:
            return [row["site"] for row in await cur.fetchall()]

    # ------------------------------------------------------------------- jobs

    @staticmethod
    def _job(row: aiosqlite.Row) -> dict[str, Any]:
        job = dict(row)
        for key in JOB_JSON:
            job[key] = json.loads(job[key] or "{}")
        job["background"] = bool(job["background"])
        return job

    async def job_put(self, job: dict[str, Any]) -> None:
        """Insert or replace a job row (all of JOB_COLUMNS)."""
        values = [
            json.dumps(to_jsonable_python(job.get(c) or {})) if c in JOB_JSON else job.get(c)
            for c in JOB_COLUMNS
        ]
        values[JOB_COLUMNS.index("background")] = int(bool(job.get("background")))
        await self.db.execute(
            f"INSERT OR REPLACE INTO jobs ({', '.join(JOB_COLUMNS)}) "
            f"VALUES ({', '.join('?' * len(JOB_COLUMNS))})",
            values,
        )
        await self.db.commit()

    async def job_get(self, job_id: str) -> dict[str, Any] | None:
        async with self.db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)) as cur:
            row = await cur.fetchone()
        return self._job(row) if row else None

    async def job_by_key(self, key: str) -> dict[str, Any] | None:
        async with self.db.execute(
            "SELECT * FROM jobs WHERE key = ? ORDER BY id DESC LIMIT 1", (key,)
        ) as cur:
            row = await cur.fetchone()
            return self._job(row) if row else None

    async def jobs(self, *, active: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        """Newest first; ``active`` = queued or running only (oldest first then: run order)."""
        if active:
            sql = "SELECT * FROM jobs WHERE state IN ('queued', 'running') ORDER BY id LIMIT ?"
        else:
            sql = "SELECT * FROM jobs ORDER BY id DESC LIMIT ?"
        async with self.db.execute(sql, (limit,)) as cur:
            return [self._job(r) for r in await cur.fetchall()]

    async def jobs_fail_unfinished(self, error: str) -> int:
        """Mark jobs a previous process left queued or running as failed (never re-run)."""
        cur = await self.db.execute(
            "UPDATE jobs SET state = 'failed', error = ?, finished_at = ? "
            "WHERE state IN ('queued', 'running')",
            (error, time.time()),
        )
        await self.db.commit()
        return cur.rowcount

    async def jobs_prune(self, before: float) -> int:
        cur = await self.db.execute(
            "DELETE FROM jobs WHERE state NOT IN ('queued', 'running') AND created_at < ?",
            (before,),
        )
        await self.db.commit()
        return cur.rowcount

    # ----------------------------------------------------------------- events

    async def order_count(self, since: float) -> int:
        async with self.db.execute(
            "SELECT count(*) FROM events "
            "WHERE ts >= ? AND kind IN ('order_pending', 'order_unknown', 'ordered')",
            (since,),
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def orders_of_item(self, since: float, item_id: str) -> list[dict[str, Any]]:
        """Orders of one record since ``since`` (placed, pending or unverified), oldest first."""
        async with self.db.execute(
            "SELECT ts, kind, payload FROM events "
            "WHERE ts >= ? AND kind IN ('order_pending', 'order_unknown', 'ordered') "
            "AND json_extract(payload, '$.item_id') = ? ORDER BY id",
            (since, item_id),
        ) as cur:
            rows = await cur.fetchall()
        return [{"ts": r["ts"], "kind": r["kind"], **json.loads(r["payload"])} for r in rows]

    async def reserve_order(self, since: float, limit: int, **payload: Any) -> int | None:
        """Atomically reserve capacity and exclude another order for this card and record."""
        encoded = json.dumps(to_jsonable_python(payload))
        async with self.db.execute(
            """INSERT INTO events (ts, kind, payload)
               SELECT ?, 'order_pending', ?
               WHERE (
                   SELECT count(*) FROM events
                   WHERE ts >= ? AND kind IN ('order_pending', 'order_unknown', 'ordered')
               ) < ?
               AND NOT EXISTS (
                   SELECT 1 FROM events
                   WHERE ts >= ? AND kind IN ('order_pending', 'order_unknown', 'ordered')
                     AND json_extract(payload, '$.account') = ?
                     AND json_extract(payload, '$.item_id') = ?
               ) RETURNING id""",
            (time.time(), encoded, since, limit, since, payload["account"], payload["item_id"]),
        ) as cur:
            row = await cur.fetchone()
        await self.db.commit()
        return int(row[0]) if row else None

    async def finish_order(self, event_id: int, kind: str, **outcome: Any) -> None:
        await self.db.execute(
            "UPDATE events SET kind = ?, payload = json_patch(payload, ?) WHERE id = ?",
            (kind, json.dumps(to_jsonable_python(outcome)), event_id),
        )
        await self.db.commit()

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
