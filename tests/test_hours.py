from __future__ import annotations

import re
from datetime import datetime, time

from gateway.hours import BERLIN, parse, span_text, status
from gateway.places import load_branches

from .test_web import login, web_client

THU = datetime(2026, 12, 10, 12, 0, tzinfo=BERLIN)  # a Thursday


def test_parse_subset():
    week = parse("Mo, We, Fr 11:00-18:00; Tu,Th 11:00-20:00; Sa 10:00-13:00; Su off; PH off")
    assert week and week.closed_on_holidays
    assert span_text(week.days[0]) == "11:00–18:00" and span_text(week.days[3]) == "11:00–20:00"
    assert week.days[6] == ()
    assert parse("Mo-Fr 09:00-12:00,13:00-18:00").days[4] == (
        (time(9), time(12)),
        (time(13), time(18)),
    )
    assert parse("Mo-Fr 10:00-19:00 || 'by appointment'") is None  # unknown syntax: raw
    assert parse("") is None


def test_status_open_closed_next():
    week = parse("Mo-Th 10:00-19:00; Fr off; Sa 10:00-14:00")
    assert status(week, THU).open_now and status(week, THU).until == time(19)
    evening = status(week, THU.replace(hour=20))
    assert not evening.open_now and evening.next_day == 5 and evening.next_time == time(10)
    early = status(week, THU.replace(hour=8))
    assert early.next_day == 3 and early.next_time == time(10)  # later today


def test_all_bundled_hours_parse():
    assert all(parse(p["hours"]) for p in load_branches().values() if p["hours"])


def test_libraries_list_and_map(tmp_path):
    with web_client(tmp_path, home_coords="52.52186,13.41322") as c:
        login(c)
        page = c.get("/web/libraries", params={"view": "list"}).text
        assert (
            "AGB" in page and 'class="week-tiles"' in page and ("Open" in page or "Closed" in page)
        )
        page = c.get("/web/libraries", params={"view": "map"}).text
        assert 'id="map"' in page and "/web/static/leaflet/leaflet.js" in page
        assert '"short": "AGB"' in page
        assert c.get("/web/static/leaflet/leaflet.js").status_code == 200
        c.get("/web/libraries", params={"open": "1", "view": "list"})  # filter renders
        page = c.get("/web/libraries", params={"view": "list"}).text
        assert 'id="map"' in page and "this week" in page  # wide screens: map + week panel


def test_libraries_mine_filter(tmp_path):
    with web_client(tmp_path, home_coords="52.52186,13.41322", preferred_branches="Pankow") as c:
        login(c)
        page = c.get("/web/libraries", params={"view": "list", "mine": "1"}).text
        assert "Janusz-Korczak" in page and "Kladow" not in page
        assert re.search(r"\d+ of your \d+ libraries open now", page)
