"""Book series: which volumes exist (open metadata) and how each one stands for a person
at VÖBB - on loan now, on the shelf at their libraries, only elsewhere, all lent, not in
VÖBB. The grouping here is pure; DiscoveryService.series_overview does the lookups.

VÖBB cost (docs/DISCOVERY.md "Series"): volumes the person has on loan cost nothing; every
other checked volume is one catalogue search (3 requests) plus the item page of the best
match (2 requests), both cached. At most ``series_voebb_checks`` volumes per call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal

from books import BookInfo
from books.models import nfc, normalize_title
from voebb import Copy, ItemDetail

from .pickup import is_magazin, is_preferred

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
    r"taschenbuch|junior|audio|lektüre|einfacher sprache|kalender|konsolenspiel",
    re.IGNORECASE,
)
_SERIES_NUMBER = re.compile(
    r"\[?\s*(?:(?:Band|Bd\.?|Teil|Folge|Vol\.?|Nr\.?)\s*)?(\d{1,4})(?:\.\d+)?\s*\]?\.?",
    re.IGNORECASE,
)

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
    books: list[BookInfo] = field(default_factory=list)  # metadata editions of this volume
    shelf_copies: list[Copy] = field(default_factory=list)
    shelf_items: dict[str, str] = field(default_factory=dict)
    holdings_known: bool = False
    holdings_complete: bool = False
    unknown_branches: list[str] = field(default_factory=list)
    other_language: bool = False
    edition_languages: tuple[str, ...] = ()
    as_of: str = ""  # catalogue data, where available


def series_key(text: str) -> str:
    return normalize_title(text or "")


_SEGMENT = re.compile(r"\s[-–]\s|\s*:\s+")  # "Reihe - die Rückkehr", "Reihe: die Rückkehr"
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
        and (found := _SERIES_NUMBER.fullmatch(book.series_number.strip()))
    ):
        return int(found.group(1))
    if part := parse_series_title(book.title):
        return part.number
    for pattern in _TITLE_NUMBERS:
        if found := pattern.search(f" {book.title} "):
            return int(found.group(1))
    return None


def in_series(book: BookInfo, want: str) -> bool:
    """The record names the series or a continuation in a statement or numbered title."""
    return _sub_series(book, sub_series_key(want)) is not None


def linked_series_book(book: BookInfo, series: str, ids: list[str]) -> BookInfo:
    """A matching DNB series link also establishes membership for translated names."""
    if (
        set(ids).intersection(book.series_ids)
        and not PUBLISHER_SERIES.search(book.series)
        and not in_series(book, series)
    ):
        return replace(book, series=series)
    return book


def _sub_series(book: BookInfo, want: str) -> str | None:
    if book.series and not PUBLISHER_SERIES.search(book.series):
        name = book.series.strip()
    elif part := parse_series_title(book.title):
        name = part.series
    else:
        return None
    segments = _SEGMENT.split(name)
    if want and any(
        sub_series_key(" - ".join(segments[:i])) == want for i in range(1, len(segments) + 1)
    ):
        return name
    return None


SPIN_OFF = re.compile(
    r"graphic novel|magazin|kalender|koch|film|hörspiel|sammelband|friends", re.IGNORECASE
)


def _edition_rank(book: BookInfo, language: str = "") -> tuple:
    printed = not NOT_PRINT.search(f"{book.title} {book.subtitle} {book.publisher} {book.series}")
    return (
        not printed,
        bool(language) and book.language != language,
        not book.isbn,
        book.language not in ("", "ger"),
        -(book.year or 0),
    )


def volume_title(title: str, prefixes: set[str] | list[str]) -> str:
    """The volume's title without its series name: "Woodwalkers - feindliche Spuren" and
    "Feindliche Spuren" are the same book, and so are "Woodwalkers - die Rückkehr - Herr
    der Dinge" and "Herr der Dinge"."""
    if (part := parse_series_title(title)) and sub_series_key(part.series) in prefixes:
        return part.title
    parts = _SEGMENT.split(nfc(title or ""))
    for i in range(len(parts) - 1, 0, -1):  # the longest series name first
        if sub_series_key(" - ".join(parts[:i])) in prefixes:
            return " - ".join(parts[i:])
    return title


def _own_title(book: BookInfo, prefixes: list[str]) -> str:
    return normalize_title(volume_title(book.title, prefixes))


def group_volumes(
    books: list[BookInfo], series: str, *, limit: int | None = 80, language: str = ""
) -> list[Volume]:
    """One Volume per (sub-)series and number (best printed German edition): the series
    asked for first, then each continuation ("... - die Rückkehr", numbered from 1 again)
    in the order it appeared, each sorted by number. Records without a number are kept at
    the end of their series (max 10 in all, by year)."""
    want = sub_series_key(series)
    subs: dict[str, str] = {want: ""}  # key -> display name
    first_year: dict[str, int] = {want: 0}
    by_number: dict[tuple[str, int], list[BookInfo]] = {}
    unnumbered: dict[str, list[BookInfo]] = {}
    for book in books:
        name = _sub_series(book, want)
        if name is None or SPIN_OFF.search(book.title):
            continue
        key = sub_series_key(name)
        subs.setdefault(key, name)
        first_year[key] = min(first_year.get(key, 9999), book.year or 9999)
        number = volume_number(book)
        if number is None:
            unnumbered.setdefault(key, []).append(book)
        else:
            by_number.setdefault((key, number), []).append(book)
    prefixes = sorted(subs, key=len, reverse=True)
    order = sorted(subs, key=lambda k: (k != want, first_year.get(k, 9999), k))
    numbered: dict[str, list[Volume]] = {key: [] for key in order}
    seen: set[str] = set()
    for (key, number), editions in sorted(by_number.items(), key=lambda kv: kv[0][1]):
        editions = sorted(editions, key=lambda b: _edition_rank(b, language))
        numbered[key].append(Volume(number, editions[0], series=subs[key], books=editions))
        seen.update(_own_title(b, prefixes) for b in editions)
    volumes: list[Volume] = []
    loose = 0
    for key in order:
        volumes += numbered[key]
        loose_editions: dict[str, list[BookInfo]] = {}
        for book in unnumbered.get(key, []):
            loose_editions.setdefault(_own_title(book, prefixes), []).append(book)
        for own, editions in sorted(
            loose_editions.items(), key=lambda entry: min(b.year or 9999 for b in entry[1])
        ):
            if own in seen or loose >= 10:
                continue
            seen.add(own)
            loose += 1
            editions.sort(key=lambda b: _edition_rank(b, language))
            volumes.append(Volume(None, editions[0], series=subs[key], books=editions))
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


# ------------------------------------------------------------- Following


def volume_key(volume: Volume, series: str) -> str:
    group = sub_series_key(volume.series or series)
    if volume.number is not None:
        return f"{group}:{volume.number}"
    title = _own_title(volume.book, [group, sub_series_key(series)])
    return f"{group}:title:{title}"


@dataclass(frozen=True)
class CatalogueEdition:
    item: ItemDetail
    languages: tuple[str, ...] = ()


def catalogue_volume(
    volume: Volume, editions: list[CatalogueEdition], language: str, preferred: list[str]
) -> Volume:
    """Choose one edition using the reader's language, then shelf availability."""
    if not editions:
        return volume

    def shelf(edition: CatalogueEdition) -> list[Copy]:
        return [c for c in edition.item.copies if c.available and not is_magazin(c)]

    def rank(edition: CatalogueEdition) -> tuple:
        return (
            bool(language) and language not in edition.languages,
            bool(language) and bool(edition.languages) and language not in edition.languages,
            bool(NOT_PRINT.search(edition.item.media_type)),
            not any(is_preferred(copy.branch, preferred) for copy in shelf(edition)),
            not shelf(edition),
        )

    ranked = sorted(editions, key=rank)
    best = ranked[0]
    item, languages = best.item, best.languages
    same_language = (
        [edition for edition in ranked if not language or language in edition.languages]
        if not language or language in languages
        else [best]
    )
    shelf_items = {}
    copies = []
    for edition in same_language:
        for copy in shelf(edition):
            if copy.branch not in shelf_items:
                shelf_items[copy.branch] = edition.item.item_id
                copies.append(copy)
    branches = sorted(shelf_items)
    status: Status = "not_checked"
    if any(is_preferred(branch, preferred) for branch in branches):
        status = "at_your_libraries"
    elif branches:
        status = "elsewhere"
    elif item.copies and all(copy.available is False for copy in item.copies):
        status = "all_lent"
    return replace(
        volume,
        status=volume.status if volume.status == "on_loan" else status,
        item_id=item.item_id,
        voebb_title=item.title,
        branches=branches,
        earliest_due=(
            volume.earliest_due
            if volume.status == "on_loan"
            else min((c.due_date for c in item.copies if c.due_date), default=None)
        ),
        shelf_copies=copies,
        shelf_items=shelf_items,
        holdings_known=any(
            copy.available is not None for edition in same_language for copy in edition.item.copies
        ),
        holdings_complete=True,
        unknown_branches=sorted(
            {
                copy.branch
                for edition in same_language
                for copy in edition.item.copies
                if copy.available is None
            }
        ),
        edition_languages=languages,
        other_language=bool(language and languages and language not in languages),
    )


@dataclass
class FollowedVolume(Volume):
    key: str = ""
    read: bool = False
    next: bool = False
    after: int | None = None
    watched: bool = False


@dataclass
class SeriesProgress:
    volumes: list[FollowedVolume]
    next_volume: FollowedVolume | None
    pickup_run: list[FollowedVolume]
    suggest_in_order: bool


def _longest_run(volumes: list[FollowedVolume]) -> int:
    last = None
    run = longest = 0
    for volume in volumes:
        run = run + 1 if last is not None and volume.number == last + 1 else 1
        last = volume.number
        longest = max(longest, run)
    return longest if longest >= 2 else 0


def series_progress(
    volumes: list[Volume],
    read: set[str],
    *,
    series: str,
    in_order: bool,
    watch_ahead: int,
    language: str = "",
) -> SeriesProgress:
    """Annotate known volumes without inferring volumes or an order for sibling continuations."""
    states = []
    for volume in sort_volumes(volumes):
        key = volume_key(volume, series)
        states.append(FollowedVolume(**vars(volume), key=key, read=key in read))
    numbered = [v for v in states if v.number is not None]
    loose = [v for v in states if v.number is None]
    main = sub_series_key(series)
    groups: dict[str, list[FollowedVolume]] = {}
    for volume in numbered:
        groups.setdefault(sub_series_key(volume.series or series), []).append(volume)
    unread_groups = {
        group: [v for v in group_volumes if not v.read and v.status != "on_loan"]
        for group, group_volumes in groups.items()
    }
    main_unread = unread_groups.get(main, [])

    if in_order:
        for group, unread in unread_groups.items():
            if not unread:
                continue
            if group.startswith(main + " ") and main_unread:
                for volume in unread:
                    volume.after = main_unread[-1].number
                continue
            unread[0].next = True
            watched = unread[:watch_ahead] if watch_ahead else unread
            for volume in watched:
                volume.watched = True
            for prerequisite, volume in zip(unread, unread[len(watched) :], strict=False):
                volume.after = prerequisite.number
        next_volume = next((v for v in numbered if v.next), None)
    else:
        for unread in unread_groups.values():
            for volume in unread:
                volume.watched = True
        next_volume = next((unread[0] for unread in unread_groups.values() if unread), None)
        if next_volume:
            next_volume.next = True

    pickup_run = []
    if next_volume:
        remaining = groups[sub_series_key(next_volume.series or series)]
        expected = next_volume.number
        for volume in remaining[remaining.index(next_volume) :]:
            if (
                volume.number != expected
                or not volume.watched
                or volume.status != "at_your_libraries"
                or volume.other_language
                or (language and language not in volume.edition_languages)
            ):
                break
            pickup_run.append(volume)
            expected += 1
    consecutive = sum(_longest_run(group) for group in groups.values())
    return SeriesProgress(numbered + loose, next_volume, pickup_run, consecutive * 2 > len(states))
