"""VÖBB's own branch directory ('Kontakt und Standorte') as the source for opening hours,
service-desk hours, announced special hours, notices and features (docs/WEB.md).

The library parser (``voebb.parsers.parse_branch_directory``) keeps each weekday as raw
text: ``"08:00 - 22:00 Uhr (Servicezeit 13.00 - 18.00 Uhr)"``. Here that text becomes
opening spans plus service spans, written in the same OSM-like syntax as the bundled data
(``hours.parse`` reads both), so the rest of the app does not care where hours came from.

Service notes seen on the page (2026-12-11) and how they are read:

* ``Servicezeit 11.00 - 19.00 Uhr``                 -> staffed 11-19
* ``10:00 - 11:00 Uhr servicefrei`` / ``9 -11 Uhr ohne Service`` / ``12 -14 Uhr nur
  Selbstverbuchung``                                -> opening hours minus that span
* ``ab 14 Uhr ohne Service`` / ``Ab 15 Uhr Öffnung ohne … Fachpersonal`` -> staffed until 14
* ``ohne Service`` / ``servicefrei`` / ``kein Bibliotheksservice`` / ``Ganztägig … ohne`` -> none
* anything else                                    -> staffed = open, the note is kept as text
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from voebb import BranchInfo, HoursBlock

from . import hours
from .hours import DAYS

Span = tuple[time, time]

_T = r"(\d{1,2})(?:[:.](\d{2}))?"
_SPAN = re.compile(rf"{_T}\s*(?:-|–|bis)\s*{_T}")
_SERVICE_TIME = re.compile(rf"servicezeit\s*{_SPAN.pattern}", re.I)
_NO_SERVICE_SPAN = re.compile(
    rf"(?:von\s*)?{_SPAN.pattern}\s*(?:uhr\s*)?(?:ohne service|servicefrei|nur selbst)", re.I
)
_NO_SERVICE_FROM = re.compile(rf"ab\s*{_T}\s*uhr\s*(?:ohne service|öffnung ohne)", re.I)
_NO_SERVICE_ALL = re.compile(
    r"ohne service|servicefrei|kein bibliotheksservice|ganztägig öffnung ohne|nur selbst", re.I
)


def _time(hour: str, minute: str | None) -> time:
    h = int(hour)
    return time(23, 59) if h >= 24 else time(h, int(minute or 0))


def _spans(text: str) -> list[Span]:
    return [(_time(m[1], m[2]), _time(m[3], m[4])) for m in _SPAN.finditer(text)]


def _minus(spans: list[Span], cut: Span) -> list[Span]:
    out: list[Span] = []
    for start, end in spans:
        if cut[1] <= start or cut[0] >= end:
            out.append((start, end))
            continue
        if start < cut[0]:
            out.append((start, cut[0]))
        if cut[1] < end:
            out.append((cut[1], end))
    return out


def _clip(spans: list[Span], keep: Span) -> list[Span]:
    return [(max(s, keep[0]), min(e, keep[1])) for s, e in spans if s < keep[1] and e > keep[0]]


@dataclass(frozen=True)
class Day:
    open: list[Span]
    staffed: list[Span]
    note: str = ""  # the text in brackets, when it was not (only) about service


def read_day(text: str) -> Day:
    """One weekday's text from the directory."""
    text = " ".join((text or "").split())
    main, _, rest = text.partition("(")
    note = rest[: rest.rfind(")")] if ")" in rest else rest
    opened = _spans(main)
    if not opened:  # "(geschlossen)", "(Nur schulinterne Nutzung …)", "" = not listed
        return Day([], [], "" if "geschlossen" in text.casefold() or not text else note)
    if found := _SERVICE_TIME.search(note):
        return Day(opened, _clip(opened, _spans(found[0])[0]))
    if found := _NO_SERVICE_SPAN.search(note):
        return Day(opened, _minus(opened, _spans(found[0])[0]))
    if found := _NO_SERVICE_FROM.search(note):
        return Day(opened, _clip(opened, (time(0, 0), _time(found[1], found[2]))))
    if _NO_SERVICE_ALL.search(note):
        return Day(opened, [])
    return Day(opened, opened, note)


def _osm(days: list[list[Span]]) -> str:
    rules = []
    for name, spans in zip(DAYS, days, strict=True):
        body = ",".join(f"{a:%H:%M}-{b:%H:%M}" for a, b in spans) if spans else "off"
        rules.append(f"{name} {body}")
    return "; ".join(rules)


@dataclass(frozen=True)
class Week:
    hours: str  # OSM-like, every day listed
    staffed: str  # "" when the desk is staffed whenever the library is open
    notes: tuple[str, ...]  # per weekday, extra text ("" = none)


def read_block(block: HoursBlock) -> Week:
    days = [read_day(t) for t in (list(block.days) + [""] * 7)[:7]]
    hours = _osm([d.open for d in days])
    staffed = _osm([d.staffed for d in days])
    return Week(hours, "" if staffed == hours else staffed, tuple(d.note for d in days))


def overlay(info: BranchInfo, checked: str) -> dict:
    """The fields a bundled branch entry gets from the directory."""
    data: dict = {
        "notice": info.notice,
        "phone": info.phone,
        "email": info.email,
        "features": list(info.features),
        "return_box": _return_box(info.external_return),
        "urls": list(info.urls),
        "hours_source": "voebb.de",
        "hours_checked": checked,
    }
    if info.hours:
        regular = read_block(info.hours[0])
        data.update(hours=regular.hours, staffed=regular.staffed, day_notes=list(regular.notes))
        data["special"] = [
            {
                "heading": block.heading,
                "starts": block.starts.isoformat() if block.starts else "",
                "ends": block.ends.isoformat() if block.ends else "",
                "hours": (week := read_block(block)).hours,
                "staffed": week.staffed,
            }
            for block in info.hours[1:]
            if block.starts
        ]
    return data


_WEEKDAY = re.compile(r"\b(?:Montag|Dienstag|Mittwoch|Donnerstag|Freitag|Samstag|Sonntag)\b")


def _return_box(text: str) -> str:
    """'Montag Außenrückgabe rund um die Uhr Dienstag …' -> 'Außenrückgabe rund um die Uhr'."""
    pieces = [p.strip(" ,;") for p in _WEEKDAY.split(text)]
    unique = list(dict.fromkeys(p for p in pieces if p))
    return unique[0] if len(unique) == 1 else " · ".join(unique)


def week_on(place: dict, day: date) -> tuple[str, str]:
    """(hours, staffed) in force on ``day``: the latest announced block that has started
    (and not ended), else the regular week."""
    current = (place.get("hours", ""), place.get("staffed", ""))
    best = ""
    for block in place.get("special") or []:
        starts, ends = block.get("starts", ""), block.get("ends", "")
        today = day.isoformat()
        if starts and best <= starts <= today and (not ends or today <= ends):
            best, current = starts, (block["hours"], block["staffed"])
    return current


def branch_status(
    place: dict, week: hours.Week | None, now: datetime, *, desk: bool = False
) -> hours.Status | None:
    if week is None:
        return None

    def schedule_on(day: date) -> hours.Week | None:
        opened, staffed = week_on(place, day)
        return hours.parse(staffed or opened if desk else opened)

    return hours.status(week, now, week_on=schedule_on if place.get("special") else None)


def next_opening_day(place: dict, now: datetime, delay: timedelta) -> datetime | None:
    """Shortly after the first opening on a day whose first opening is still ahead."""
    now = now.astimezone(hours.BERLIN)
    for offset in range(366):
        day = now.date() + timedelta(days=offset)
        opening, _ = week_on(place, day)
        week = hours.parse(opening)
        if week is None:
            return None
        spans = week.days[day.weekday()]
        if not spans or (week.closed_on_holidays and hours.berlin_public_holiday(day)):
            continue
        start, end = min(spans)
        opens = datetime.combine(day, start, hours.BERLIN)
        if opens <= now:
            continue
        closes = datetime.combine(day, end, hours.BERLIN)
        return opens + min(delay, (closes - opens) / 2)
    return None
