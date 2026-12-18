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
from books.models import nfc, normalize_title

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
    series: str = ""  # its (sub-)series, e.g. "Woodwalkers - die Rückkehr"; "" = the one asked for


def series_key(text: str) -> str:
    return normalize_title(text or "")


_SEGMENT = re.compile(r"\s[-–:]\s")  # "Woodwalkers - die Rückkehr", "Reihe : die Rückkehr"
_RESPONSIBILITY = re.compile(r"\s[/;]\s")


def sub_series_key(text: str) -> str:
    """Like series_key, but keeps what follows " - " or " : ", so that a continuation has
    a key of its own: "Woodwalkers - die Rückkehr" -> "woodwalkers die rückkehr"
    (series_key: "woodwalkers"). Stops at the responsibility (" / ", " ; ")."""
    first, *rest = _SEGMENT.split(_RESPONSIBILITY.split(nfc(text or ""))[0])
    words = [series_key(first)] + [re.sub(r"[^\w]+", " ", p.casefold()).strip() for p in rest]
    return " ".join(w for w in words if w)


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


def _sub_series(book: BookInfo, want: str) -> tuple[str, str]:
    """(key, name) of the series a record is numbered in: its own series field when that is
    the series asked for or a continuation of it ("Woodwalkers - die Rückkehr" has its own
    volumes 1, 2, 3 ...), else the series asked for."""
    if book.series and not PUBLISHER_SERIES.search(book.series):
        key = sub_series_key(book.series)
        if key.startswith(series_key(want) + " "):
            return key, book.series.strip()
    return series_key(want), ""


def _own_title(book: BookInfo, prefixes: list[str]) -> str:
    """The volume's title without its series name: "Woodwalkers - feindliche Spuren" and
    "Feindliche Spuren" are the same book, and so are "Woodwalkers - die Rückkehr - Herr
    der Dinge" and "Herr der Dinge"."""
    parts = _SEGMENT.split(nfc(book.title or ""))
    for i in range(len(parts) - 1, 0, -1):  # the longest series name first
        if sub_series_key(" - ".join(parts[:i])) in prefixes:
            return normalize_title(" - ".join(parts[i:]))
    return normalize_title(book.title)


def group_volumes(books: list[BookInfo], series: str, *, limit: int = 80) -> list[Volume]:
    """One Volume per (sub-)series and number (best printed German edition): the series
    asked for first, then each continuation ("... - die Rückkehr", numbered from 1 again)
    in the order it appeared, each sorted by number. Records without a number are kept at
    the end of their series (max 10 in all, by year)."""
    want = series_key(series)
    picked = [b for b in books if in_series(b, series) and not SPIN_OFF.search(b.title)]
    subs: dict[str, str] = {want: ""}  # key -> display name
    first_year: dict[str, int] = {want: 0}
    for book in picked:
        key, name = _sub_series(book, series)
        subs.setdefault(key, name)
        first_year[key] = min(first_year.get(key, 9999), book.year or 9999)
    prefixes = sorted(subs, key=len, reverse=True)
    by_number: dict[tuple[str, int], list[BookInfo]] = {}
    unnumbered: dict[str, list[BookInfo]] = {}
    for book in picked:
        key, _ = _sub_series(book, series)
        if key == want:  # "Woodwalkers die Rückkehr das Grollen ..." (title only)
            title = sub_series_key(book.title)
            key = next((p for p in prefixes if p != want and title.startswith(p + " ")), want)
        number = volume_number(book)
        if number is None:
            unnumbered.setdefault(key, []).append(book)
        else:
            by_number.setdefault((key, number), []).append(book)
    order = sorted(subs, key=lambda k: (k != want, first_year.get(k, 9999), k))
    numbered: dict[str, list[Volume]] = {key: [] for key in order}
    seen: set[str] = set()
    for (key, number), editions in sorted(by_number.items(), key=lambda kv: kv[0][1]):
        numbered[key].append(Volume(number, min(editions, key=_edition_rank), series=subs[key]))
        seen.update(_own_title(b, prefixes) for b in editions)
    volumes: list[Volume] = []
    loose = 0
    for key in order:
        volumes += numbered[key]
        rest = sorted(unnumbered.get(key, []), key=lambda b: (b.year or 9999, _edition_rank(b)))
        for book in rest:
            own = _own_title(book, prefixes)
            if own in seen or loose >= 10:
                continue
            seen.add(own)
            loose += 1
            volumes.append(Volume(None, book, series=subs[key]))
    return volumes[:limit]


def sort_volumes(volumes: list[Volume]) -> list[Volume]:
    """Keep the series order, numbers first within each (after numbers were filled in)."""
    rank = {name: i for i, name in enumerate(dict.fromkeys(v.series for v in volumes))}
    return sorted(volumes, key=lambda v: (rank[v.series], v.number is None, v.number or 0))


# ------------------------------------------------------------- VÖBB titles

# aDIS titles of a volume: "Woodwalkers. - [Band 5]. Feindliche Spuren. - [Band 5]",
# "Reihe : die Rückkehr. - 2. Herr der Dinge : Roman", "Woodwalkers. - Band 2. Gefährliche ..."
_DESIGNATION = re.compile(
    r"^\[?\s*(?:Staffel\s*\d+\s*,\s*)?(?:Band|Bd\.?|Teil|Folge|Vol\.?|Nr\.?)?\s*(\d{1,3})"
    r"(?:\.\d+)?\s*\]?\s*(?:\.\s+|$)",
    re.IGNORECASE,
)
# metadata titles: "Woodwalkers (5). Feindliche Spuren", "Reihe (Staffel 2, Band 6). Zeit"
_PAREN_VOLUME = re.compile(
    r"^(?P<series>.+?)\s*\((?:Staffel\s*\d+\s*,\s*)?(?:Band|Bd\.?)?\s*(?P<n>\d{1,3})\)"
    r"\s*[.:]\s*(?P<title>.+)$",
    re.IGNORECASE,
)
_SUBTITLE = re.compile(r"\s[:/;=]\s")
_NOT_A_TITLE = re.compile(r"^(?:aufl|ausg|überarb|erw|nachdr|neuausg|dr\b)", re.IGNORECASE)


@dataclass(frozen=True)
class SeriesPart:
    series: str  # "Woodwalkers", "Woodwalkers: die Rückkehr"
    number: int
    title: str  # the volume's own title


def parse_series_title(title: str) -> SeriesPart | None:
    """Series, number and own title of a volume, from a VÖBB title ("Woodwalkers. -
    [Band 5]. Feindliche Spuren") or a metadata one ("Woodwalkers (5). Feindliche Spuren").
    None when the title names no series and number."""
    text = nfc(title or "").replace("¬", "").strip()
    if ". - " in text:
        head, rest = text.split(". - ", 1)
        found = _DESIGNATION.match(rest)
        if not found:
            return None
        own = _SUBTITLE.split(rest[found.end() :].split(". - ")[0])[0].strip(" .")
        series = re.sub(r"\s+:\s+", ": ", head.split(" / ")[0]).strip(" .")
        if not own or not series or _NOT_A_TITLE.match(own):
            return None  # "Tag der Rache. - 6": the volume without its series' name
        return SeriesPart(series, int(found.group(1)), own)
    if found := _PAREN_VOLUME.match(text):
        own = _SUBTITLE.split(found["title"])[0].strip(" .")
        return SeriesPart(found["series"].strip(" .-–"), int(found["n"]), own) if own else None
    return None


SERIES_MEDIA = re.compile(r"serie|reihe|mehrteilig", re.IGNORECASE)  # a series' own record


def first_author(responsibility: str) -> str:
    """'Katja Brandis ; Zeichnungen von Claudia Carls. - Arena' -> 'Katja Brandis';
    'Brandis, Katja' -> 'Katja Brandis'."""
    text = nfc(responsibility or "")
    text = re.split(r"\s;\s|\.\s-\s|\s/\s", text)[0]
    text = re.sub(r"\[.*?\]|\(.*?\)|^(?:von|by|text|autor(?:en|in)?)\b:?\s*", "", text, flags=re.I)
    last, comma, rest = text.strip(" .").partition(",")
    if comma and " " not in last.strip():  # "Brandis, Katja"; "A B, C D" is a list
        return f"{rest.strip()} {last.strip()}".strip()
    return last.strip()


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
