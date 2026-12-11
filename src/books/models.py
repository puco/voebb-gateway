"""Bibliographic data, provider-independent. Frozen dataclasses like src/voebb."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace


@dataclass(frozen=True, slots=True)
class BookInfo:
    title: str
    authors: tuple[str, ...] = ()
    subtitle: str = ""
    isbn: str = ""  # the ISBN-13 this record was looked up by / primary edition
    isbns: tuple[str, ...] = ()  # all known ISBN-13s of the work (editions, formats)
    year: int | None = None
    publisher: str = ""
    language: str = ""  # ISO 639-2, e.g. "ger"
    series: str = ""
    series_number: str = ""
    series_ids: tuple[str, ...] = ()  # DNB ids of the series record(s) (MARC 800/830 $w)
    subjects: tuple[str, ...] = ()
    description: str = ""
    page_count: int | None = None
    cover_url: str = ""
    work_id: str = ""  # id at the first provider (DNB id, OL work key, Google volume id)
    openlibrary_work: str = ""  # e.g. "OL12345W" - kept separately, needed for descriptions
    sources: tuple[str, ...] = field(default=())  # "dnb", "openlibrary", "googlebooks"

    @property
    def display(self) -> str:
        by = f" – {', '.join(self.authors)}" if self.authors else ""
        year = f" ({self.year})" if self.year else ""
        return f"{self.title}{by}{year}"

    @property
    def match_key(self) -> str:
        """Loose identity for de-duplicating across providers (title + first author surname)."""
        return f"{normalize_title(self.title)}|{surname(self.authors[0]) if self.authors else ''}"


def merge(primary: BookInfo, other: BookInfo) -> BookInfo:
    """Fill gaps in ``primary`` from ``other``; union of ISBNs/subjects/sources."""
    filled = {
        name: getattr(other, name)
        for name in (
            "subtitle",
            "isbn",
            "year",
            "publisher",
            "language",
            "series",
            "series_number",
            "description",
            "page_count",
            "cover_url",
            "work_id",
            "openlibrary_work",
        )
        if not getattr(primary, name) and getattr(other, name)
    }
    if not primary.authors and other.authors:
        filled["authors"] = other.authors
    return replace(
        primary,
        **filled,
        isbns=tuple(dict.fromkeys(primary.isbns + other.isbns)),
        subjects=tuple(dict.fromkeys(primary.subjects + other.subjects))[:15],
        series_ids=tuple(dict.fromkeys(primary.series_ids + other.series_ids)),
        sources=tuple(dict.fromkeys(primary.sources + other.sources)),
    )


_ARTICLES = re.compile(r"^(der|die|das|the|a|an|le|la|les|el|il)\s+", re.I)


def nfc(text: str) -> str:
    """DNB sends decomposed umlauts ('Ko\u0308rper'); compare composed text only."""
    return unicodedata.normalize("NFC", text)


def normalize_title(title: str) -> str:
    title = nfc(title).replace("¬", "").casefold()
    title = re.split(r"\s[:/;]\s|\s[-–]\s", title)[0]  # drop subtitle / responsibility
    title = _ARTICLES.sub("", title.strip())
    return re.sub(r"[^\w]+", " ", title).strip()


def surname(name: str) -> str:
    """'Zeh, Juli' / 'Juli Zeh' -> 'zeh'."""
    name = nfc(name).strip()
    if "," in name:
        return name.split(",", 1)[0].strip().casefold()
    return name.split()[-1].casefold() if name else ""
