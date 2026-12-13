from __future__ import annotations

from datetime import date, datetime, time

import pytest

from gateway import hours
from gateway.directory import branch_status, read_day, week_on
from gateway.places import Places
from voebb.parsers import parse_branch_directory

from .conftest import soup
from .test_web import web_settings


def t(h: int, m: int = 0) -> time:
    return time(h, m)


def test_next_opening_skips_announced_closure():
    place = {
        "hours": "Mo-Fr 10:00-17:00",
        "special": [
            {"starts": "2026-12-24", "ends": "2026-12-24", "hours": "Th off", "staffed": ""}
        ],
    }
    now = datetime(2026, 12, 23, 20, tzinfo=hours.BERLIN)
    state = branch_status(place, hours.parse(place["hours"]), now)
    assert state.next_day == 4 and state.next_time == t(10)


@pytest.mark.parametrize(
    ("text", "opened", "staffed"),
    [
        ("10:00 - 19:00 Uhr", [(t(10), t(19))], [(t(10), t(19))]),
        ("08:00 - 22:00 Uhr (Servicezeit 13.00 - 18.00 Uhr)", [(t(8), t(22))], [(t(13), t(18))]),
        (
            "10:00 - 21:00 Uhr (Servicezeit 11.00 - 19.00 Uhr (Kinder- und Jugendbibl. geöffnet"
            " 13.00 - 19.00 Uhr))",
            [(t(10), t(21))],
            [(t(11), t(19))],
        ),
        ("10:00 - 19:00 Uhr (10:00 - 11:00 Uhr servicefrei)", [(t(10), t(19))], [(t(11), t(19))]),
        (
            "09:00 - 19:00 Uhr (9 -11 Uhr ohne Service, Ausleihe und Rückgabe möglich)",
            [(t(9), t(19))],
            [(t(11), t(19))],
        ),
        ("10:00 - 19:30 Uhr (ab 14 Uhr ohne Service)", [(t(10), t(19, 30))], [(t(10), t(14))]),
        ("10:00 - 19:00 Uhr (servicefrei)", [(t(10), t(19))], []),
        ("11:00 - 17:00 Uhr (kein Bibliotheksservice, nur Programmangebote)", [(t(11), t(17))], []),
        ("10:00 - 12:00 und 14:00 - 18:00 Uhr", [(t(10), t(12)), (t(14), t(18))], None),
        ("(geschlossen)", [], []),
        ("", [], []),
    ],
)
def test_read_day(text, opened, staffed):
    day = read_day(text)
    assert day.open == opened
    assert day.staffed == (opened if staffed is None else staffed)


def test_unknown_note_is_kept_and_desk_assumed_staffed():
    day = read_day("10:00 - 18:00 Uhr (Termin nach Absprache unter 030 1234)")
    assert day.staffed == day.open and day.note.startswith("Termin")


def test_directory_overlays_bundled_branches(tmp_path):
    branches = {
        "Pankow: Bibliothek am Wasserturm": {
            "lat": 52.53,
            "lon": 13.42,
            "hours": "Mo-Fr 10:00-19:00; PH off",
        },
        "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum": {
            "lat": 52.49,
            "lon": 13.39,
            "hours": "",
        },
        "Friedrichshain-Kreuzberg: Bezirkszentralbibliothek Pablo Neruda": {
            "lat": 52.51,
            "lon": 13.45,
        },
    }
    places = Places(web_settings(tmp_path), None, branches=branches)  # type: ignore[arg-type]
    entries = parse_branch_directory(soup("branch_directory.html"))
    assert places.apply_directory(entries, "2026-12-11") == 3

    tower = places.branch("Pankow: Bibliothek am Wasserturm")
    assert tower["hours_source"] == "voebb.de" and tower["hours"].endswith("PH off")
    week, staffed = hours.parse(tower["hours"]), hours.parse(tower["staffed"])
    assert week.days[5] == ((t(8), t(22)),) and staffed.days[5] == ()  # Saturday: no service
    assert hours.service_differs(week, staffed, 0) == ((t(13), t(18)),)
    assert "WLAN" in tower["features"]

    kijubi = places.branch("ZLB: Kinder- und Jugendbibliothek mit Lernzentrum")
    assert hours.parse(kijubi["staffed"]).days[6] == ()  # Sunday: programmes only
    assert "rund um die Uhr" in kijubi["return_box"]

    neruda = places.branch("Friedrichshain-Kreuzberg: Bezirkszentralbibliothek Pablo Neruda")
    regular = hours.parse(week_on(neruda, date(2026, 12, 18))[0])
    christmas = hours.parse(week_on(neruda, date(2026, 12, 24))[0])
    after = hours.parse(week_on(neruda, date(2027, 1, 7))[0])
    assert regular.days[3] and not christmas.days[3] and after.days[3]
