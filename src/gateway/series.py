"""Book series: which volumes exist (open metadata) and how each one stands for a person
at VÖBB - on loan now, on the shelf at their libraries, only elsewhere, all lent, not in
VÖBB. The grouping here is pure; DiscoveryService.series_overview does the lookups.

VÖBB cost (docs/DISCOVERY.md "Series"): volumes the person has on loan cost nothing; every
other checked volume is one catalogue search (3 requests) plus the item page of the best
match (2 requests), both cached. At most ``series_voebb_checks`` volumes per call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from books import BookInfo
from books.models import normalize_title

# Audio / e-book / film editions: a household reading a series wants the printed book.
NOT_PRINT = re.compile(
    r"hörbuch|hörspiel|tonträger|\bcd\b|\bmp3\b|audio|e-?book|epub|onleihe|dvd|blu-?ray|film",
    re.IGNORECASE,
)
_TITLE_NUMBERS = (
    re.compile(
        r"\((?:Staffel\s*\d+,\s*)?(?:Band|Bd\.?)?\s*(\d{1,3})(?:\.\d+)?\)"
    ),  # "(2)", "(Band 6)"
    re.compile(r"(?:^|[.:\s])-?\s*\[?(\d{1,3})\]?\s*[.:]\s"),  # "- 12. Title"
    re.compile(r"\b(?:Band|Bd\.)\s*(\d{1,3})\b"),  # "Band 3"
)
# publisher paperback lines, not the story series ("Arena-Taschenbuch", "dtv junior")
PUBLISHER_SERIES = re.compile(
    r"taschenbuch|junior|audio|lektüre|einfacher sprache|kalender", re.IGNORECASE
)
_FIRST_NUMBER = re.compile(r"\d{1,3}")

Status = Literal[
    "on_loan", "at_your_libraries", "elsewhere", "all_lent", "not_in_voebb", "not_checked"
]


@dataclass
class Volume:
    number: int | None
    book: BookInfo
    status: Status = "not_checked"
    item_id: str = ""  # VÖBB record of the best match
    voebb_title: str = ""
    branches: list[str] = field(default_factory=list)  # with a copy on the shelf
    earliest_due: date | None = None  # when all copies are lent
    on_loan_by: str = ""  # account holding it now
    note: str = ""
    # every VÖBB version found (book, audiobook CD, eBook ...), printed first
    editions: list[dict] = field(default_factory=list)


def series_key(text: str) -> str:
    return normalize_title(text or "")


def volume_number(book: BookInfo) -> int | None:
    """From the series number field ("12", "Bd. 12", "12.1"), else from a title like
    "Die drei !!! - 12. Pferdeglück"."""
    if (
        book.series_number
        and not PUBLISHER_SERIES.search(book.series)
        and (found := _FIRST_NUMBER.search(book.series_number))
        and int(found.group()) < 500
    ):
        return int(found.group())
    for pattern in _TITLE_NUMBERS:
        if found := pattern.search(f" {book.title} "):
            return int(found.group(1))
    return None


def in_series(book: BookInfo, want: str) -> bool:
    """The record belongs to the series asked for (series field, else the title)."""
    key = series_key(want)
    if not key:
        return False
    in_title = f" {key} " in f" {series_key(book.title)} "
    if book.series and not PUBLISHER_SERIES.search(book.series):
        series = series_key(book.series)
        return in_title or series == key or series.startswith(key + " ")
    return in_title


SPIN_OFF = re.compile(
    r"graphic novel|magazin|kalender|koch|film|hörspiel|sammelband|friends", re.IGNORECASE
)


def _edition_rank(book: BookInfo) -> tuple:
    printed = not NOT_PRINT.search(f"{book.title} {book.subtitle} {book.publisher} {book.series}")
    return (not printed, not book.isbn, book.language not in ("", "ger"), -(book.year or 0))


def group_volumes(books: list[BookInfo], series: str, *, limit: int = 80) -> list[Volume]:
    """One Volume per volume number (best printed German edition), sorted by number.
    Records of the series without a number are kept at the end (max 10)."""
    by_number: dict[int, list[BookInfo]] = {}
    unnumbered: list[BookInfo] = []
    for book in books:
        if not in_series(book, series) or SPIN_OFF.search(book.title):
            continue
        number = volume_number(book)
        if number is None:
            unnumbered.append(book)
        else:
            by_number.setdefault(number, []).append(book)
    volumes = [
        Volume(number, min(editions, key=_edition_rank))
        for number, editions in sorted(by_number.items())
    ]
    seen = {normalize_title(v.book.title) for v in volumes}
    for book in sorted(unnumbered, key=_edition_rank):
        if normalize_title(book.title) not in seen and len(volumes) < limit:
            seen.add(normalize_title(book.title))
            volumes.append(Volume(None, book))
            if sum(v.number is None for v in volumes) >= 10:
                break
    return volumes[:limit]


def _words(text: str) -> str:
    return " " + re.sub(r"[^\w]+", " ", (text or "").casefold()).strip() + " "


def loan_matches(volume: Volume, loan_title: str) -> bool:
    """A loan title ("Die drei !!!. - 12. Pferdeglück : ...") is this volume: the volume's
    own title (without the series name) appears in it, or series name + its number."""
    loan = _words(loan_title)
    own = _words(volume.book.title)
    if volume.book.series:  # "Woodwalkers (5). Feindliche Spuren" -> "feindliche spuren"
        own = own.replace(_words(volume.book.series), " ")
    own = re.sub(r"\s(?:band|bd|staffel|\d{1,3})\s", " ", own)
    own = " " + " ".join(own.split()) + " "
    if len(own.strip()) >= 4 and own in loan:
        return True
    series = _words(volume.book.series).strip()
    number = volume.number
    return bool(series and number is not None and f" {series} " in loan) and bool(
        re.search(rf"(?:^|[^\d.]){number}(?:\D|$)", loan_title.split(":")[0])
    )
