"""Opening hours of the branches (OpenStreetMap ``opening_hours`` syntax, the subset the
Berlin libraries use): ``Mo-Fr 10:00-19:00; Sa 10:00-14:00; We off; PH off``.

Anything we cannot read is kept as raw text and shown as-is - never guessed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
DAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")
_SPAN = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$")

Span = tuple[time, time]


@dataclass(frozen=True)
class Week:
    """Spans per weekday (0 = Monday); ``closed_on_holidays`` from ``PH off``."""

    days: tuple[tuple[Span, ...], ...]
    closed_on_holidays: bool = False

    def today(self, now: datetime) -> tuple[Span, ...]:
        return self.days[now.weekday()]


def _days(spec: str) -> list[int] | None:
    out: list[int] = []
    for part in spec.replace(" ", "").split(","):
        if "-" in part:
            first, _, last = part.partition("-")
            if first not in DAYS or last not in DAYS:
                return None
            a, b = DAYS.index(first), DAYS.index(last)
            out += list(range(a, b + 1)) if a <= b else [*range(a, 7), *range(0, b + 1)]
        elif part in DAYS:
            out.append(DAYS.index(part))
        else:
            return None
    return out


def parse(text: str) -> Week | None:
    """None when the text uses syntax we do not understand (shown raw instead)."""
    if not text or not text.strip():
        return None
    days: list[list[Span]] = [[] for _ in DAYS]
    holidays_off = False
    for rule in filter(None, (r.strip() for r in text.split(";"))):
        if rule.replace(" ", "") == "PHoff":
            holidays_off = True
            continue
        match = re.match(r"^((?:[A-Z][a-z](?:\s*-\s*[A-Z][a-z])?\s*,?\s*)+)\s+(.+)$", rule)
        if not match:
            return None
        which = _days(match[1].strip())
        if which is None:
            return None
        body = match[2].strip()
        spans: list[Span] = []
        if body != "off":
            for piece in body.split(","):
                found = _SPAN.match(piece.strip())
                if not found:
                    return None
                h1, m1, h2, m2 = map(int, found.groups())
                spans.append((time(h1 % 24, m1), time(23, 59) if h2 >= 24 else time(h2, m2)))
        for day in which:
            days[day] = spans  # later rules override earlier ones, as in OSM
    return Week(tuple(tuple(d) for d in days), holidays_off)


@dataclass(frozen=True)
class Status:
    open_now: bool
    until: time | None = None  # closes at (when open)
    next_day: int | None = None  # weekday of the next opening (when closed)
    next_time: time | None = None


def status(
    week: Week, now: datetime | None = None, *, week_on: Callable[[date], Week | None] | None = None
) -> Status:
    now = now or datetime.now(BERLIN)
    clock = now.time()
    for start, end in week.today(now):
        if start <= clock < end:
            return Status(True, until=end)
    for offset in range(8):
        day = now.date() + timedelta(days=offset)
        schedule = week_on(day) if offset and week_on else week
        if schedule is None:
            continue
        for start, _ in schedule.days[day.weekday()]:
            if offset or start > clock:
                return Status(False, next_day=day.weekday(), next_time=start)
    return Status(False)


def span_text(spans: tuple[Span, ...]) -> str:
    return ", ".join(f"{a:%H:%M}–{b:%H:%M}" for a, b in spans)


def berlin_public_holiday(day: date) -> bool:
    """Regular Berlin public holidays, including those relative to Easter Sunday."""
    fixed = {(1, 1), (3, 8), (5, 1), (10, 3), (12, 25), (12, 26)}
    if (day.month, day.day) in fixed:
        return True
    # Gregorian computus.
    year = day.year
    golden = year % 19
    century, year_in_century = divmod(year, 100)
    leap_centuries, century_remainder = divmod(century, 4)
    leap_years, year_remainder = divmod(year_in_century, 4)
    lunar = (
        19 * golden + century - leap_centuries - (century - (century + 8) // 25 + 1) // 3 + 15
    ) % 30
    weekday = (32 + 2 * century_remainder + 2 * leap_years - lunar - year_remainder) % 7
    correction = (golden + 11 * lunar + 22 * weekday) // 451
    month, day_index = divmod(lunar + weekday - 7 * correction + 114, 31)
    easter = date(year, month, day_index + 1)
    return (day - easter).days in (-2, 1, 39, 50)


def service_differs(week: Week | None, staffed: Week | None, day: int) -> tuple[Span, ...] | None:
    """Staffed spans of ``day`` when they differ from the opening hours, else None.
    An empty tuple means: open, but no service desk at all that day."""
    if week is None or staffed is None or not week.days[day]:
        return None
    if staffed.days[day] == week.days[day]:
        return None
    return staffed.days[day]
