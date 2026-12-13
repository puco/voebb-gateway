"""Who in the household already read a book: the loan history (everything the gateway saw
on a card, kept after return) plus books marked as read by hand (read anywhere).

Search and Discover results are matched without any request: by VÖBB record id, by ISBN, or
by normalised title + author surname (then possibly another edition). docs/WEB.md "Read".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from books import isbn as isbn_utils
from books.models import nfc, normalize_title, surname
from voebb.throttle import today_berlin

from .covers import author_surname, parse_loan_title

NOW, BORROWED, MARKED = "now", "borrowed", "marked"
READ_ON = re.compile(r"\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?")
_RANK = {NOW: 0, BORROWED: 1, MARKED: 2}


def check_read_on(value: str) -> str:
    """'' or a valid ISO date (day or month may be left out), not in the future."""
    value = (value or "").strip()
    if not value:
        return ""
    if not READ_ON.fullmatch(value):
        raise ValueError(f"read_on {value!r}: use YYYY-MM-DD, YYYY-MM or YYYY")
    if len(value) == 10:
        date.fromisoformat(value)  # 2025-02-30 -> ValueError
    if value > today_berlin().isoformat()[: len(value)]:
        raise ValueError(f"read_on {value!r} is in the future")
    return value


@dataclass(frozen=True)
class ReadHit:
    account: str
    kind: str  # now | borrowed | marked
    when: float | None  # returned_at (borrowed), marked_at (marked), None (now)
    exact: bool  # same record / ISBN; False = matched by title and author only
    key: str = ""  # the read mark's key (to undo it)


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", nfc(text).replace("¬", "").casefold()))


def title_key(title: str) -> str:
    """'¬Der¬ Process : Roman' / 'Der Process' -> 'process'; VÖBB series titles
    ('Serie. - 2. Band') -> the volume title."""
    _series, main = parse_loan_title(title)
    return normalize_title(main or title)


def person_surname(author: str) -> str:
    """Surname from a VÖBB responsibility statement or a plain 'First Last' / 'Last, First'."""
    return author_surname(author) or surname(author.split(";")[0])


def clean_isbn(value: str) -> str:
    return isbn_utils.normalize(value or "") or ""


def is_game(media: str) -> bool:
    """Console and board games ("Konsolenspiel", "Konventionelles Spiel") are played, not
    read: no read marks, no "who read it?", not in "Borrowed before"."""
    m = (media or "").casefold()
    return "konsole" in m or ("spiel" in m and "hörspiel" not in m)


def mark_key(isbn: str = "", item_id: str = "", title: str = "", author: str = "") -> str:
    if code := clean_isbn(isbn):
        return code
    if item_id:
        return item_id
    return f"t:{title_key(title)}|{person_surname(author)}"


class ReadLog:
    def __init__(self, history: list[dict[str, Any]], marks: list[dict[str, Any]]) -> None:
        self._by_item: dict[str, list[ReadHit]] = {}
        self._by_isbn: dict[str, list[ReadHit]] = {}
        self._by_title: dict[str, list[tuple[str, str, ReadHit]]] = {}  # key -> (author, raw, hit)
        for row in history:
            kind = NOW if row.get("returned_at") is None else BORROWED
            self._add(
                ReadHit(row["account"], kind, row.get("returned_at"), True),
                row.get("item_id", ""),
                row.get("isbn", ""),
                row.get("title", ""),
                row.get("author", ""),
            )
        for row in marks:
            self._add(
                ReadHit(row["account"], MARKED, row.get("marked_at"), True, row["key"]),
                row.get("item_id", ""),
                row.get("isbn", ""),
                row.get("title", ""),
                row.get("author", ""),
            )

    def _add(self, hit: ReadHit, item_id: str, isbn: str, title: str, author: str) -> None:
        if item_id:
            self._by_item.setdefault(item_id, []).append(hit)
        if code := clean_isbn(isbn):
            self._by_isbn.setdefault(code, []).append(hit)
        if title and (key := title_key(title)):
            self._by_title.setdefault(key, []).append((person_surname(author), author, hit))

    def _hits(self, item_id: str, isbn: str, title: str, author: str) -> list[ReadHit]:
        found: list[ReadHit] = []
        found += self._by_item.get(item_id, []) if item_id else []
        if code := clean_isbn(isbn):
            found += self._by_isbn.get(code, [])
        if title and (key := title_key(title)):
            mine = person_surname(author)
            for theirs, raw, hit in self._by_title.get(key, []):
                if not mine or not theirs or mine == theirs or mine in _words(raw):
                    found.append(ReadHit(hit.account, hit.kind, hit.when, False, hit.key))
        return found

    def find(
        self, *, item_id: str = "", isbn: str = "", title: str = "", author: str = ""
    ) -> list[ReadHit]:
        """The strongest hit per person (on loan now > borrowed > marked; exact first).
        ``exact=False``: same title and author only - maybe another edition."""
        best: dict[str, ReadHit] = {}
        for hit in self._hits(item_id, isbn, title, author):
            old = best.get(hit.account)
            if old is None or (_RANK[hit.kind], not hit.exact) < (_RANK[old.kind], not old.exact):
                best[hit.account] = hit
        return sorted(best.values(), key=lambda h: (_RANK[h.kind], h.account))

    def marked(
        self, account: str, *, item_id: str = "", isbn: str = "", title: str = "", author: str = ""
    ) -> str:
        """The key of ``account``'s read mark for this book, or "" (for the ✓ toggle)."""
        for hit in self._hits(item_id, isbn, title, author):
            if hit.account == account and hit.kind == MARKED:
                return hit.key
        return ""


def borrowed_before(
    history: list[dict[str, Any]], cards: list[str], *, limit: int = 30
) -> list[dict[str, Any]]:
    """What went back from these cards (a reader's cards - the history belongs to cards,
    docs/READERS.md): newest return first, one row per book (the latest return), at most
    ``limit``. Loans still on a card and games are left out. No request."""
    wanted = set(cards)
    rows = sorted(
        (
            r
            for r in history
            if r["account"] in wanted
            and r.get("returned_at") is not None
            and not is_game(r.get("media_type", ""))
        ),
        key=lambda r: r["returned_at"],
        reverse=True,
    )
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in rows:
        key = mark_key(
            row.get("isbn", ""), row.get("item_id", ""), row["title"], row.get("author", "")
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= limit:
            break
    return out
