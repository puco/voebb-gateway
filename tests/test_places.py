from __future__ import annotations

import httpx
import pytest
import respx

from gateway.places import NOMINATIM, Places, haversine_km, load_branches, parse_coords
from gateway.store import Store

from .test_web import KAFKA, login, web_client, web_settings

ALEX = (52.52186, 13.41322)  # Alexanderplatz - a made-up "home"


def test_bundled_branches_have_coordinates():
    branches = load_branches()
    assert len(branches) > 60
    agb = branches["ZLB: Amerika-Gedenkbibliothek (AGB)"]
    assert 52.3 < agb["lat"] < 52.7 and 13.0 < agb["lon"] < 13.8 and agb["address"]
    assert not any("Fahrbibliothek" in n for n in branches)


def test_haversine_and_coords():
    assert haversine_km(ALEX, (52.49659, 13.39251)) == pytest.approx(3.17, abs=0.05)
    assert parse_coords("52.52, 13.41") == (52.52, 13.41)
    assert parse_coords("52.52 13.41") == (52.52, 13.41)
    assert parse_coords("north") is None and parse_coords("95,13") is None


async def test_branch_names_match_either_spelling(tmp_path):
    settings = web_settings(tmp_path, home_coords="52.52186,13.41322")
    places = Places(settings, Store(tmp_path / "s.db"))
    assert places.branch("Neukölln: Helene-Nathan-Bibliothek")  # list spells it Neukoelln
    assert places.branch("Treptow-Köpenick: Stadtteilbibliothek Altglienicke")
    assert places.km("Fahrbibliothek irgendwo") is None
    nearest = places.all_by_distance()[0]
    assert nearest[2] is not None and nearest[2] < 2


@respx.mock
async def test_home_address_is_geocoded_once(tmp_path):
    route = respx.get(NOMINATIM).mock(
        return_value=httpx.Response(200, json=[{"lat": "52.52186", "lon": "13.41322"}])
    )
    settings = web_settings(tmp_path, home_address="Alexanderplatz 1, 10178 Berlin")
    store = Store(tmp_path / "s.db")
    await store.open()
    try:
        assert await Places(settings, store).locate_home() == ALEX
        assert await Places(settings, store).locate_home() == ALEX  # cached
        assert route.call_count == 1
        assert route.calls.last.request.url.params["q"] == "Alexanderplatz 1, 10178 Berlin"
    finally:
        await store.close()


@respx.mock
async def test_geocoding_failure_leaves_distances_off(tmp_path):
    respx.get(NOMINATIM).mock(return_value=httpx.Response(503))
    store = Store(tmp_path / "s.db")
    await store.open()
    try:
        settings = web_settings(tmp_path, home_address="Nowhere 1")
        assert await Places(settings, store).locate_home() is None
    finally:
        await store.close()


def test_libraries_page_and_distances_on_item_page(tmp_path):
    with web_client(tmp_path, home_coords="52.52186,13.41322", preferred_branches="Pankow") as c:
        login(c)
        page = c.get("/web/libraries").text
        assert "Amerika-Gedenkbibliothek" in page and " km" in page
        assert page.index("Berliner Stadtbibliothek") < page.index("Stadtteilbibliothek Kladow")
        item = c.get("/web/item/AK03318824").text
        assert 'title="Pankow: Janusz-Korczak-Bibliothek">' in item
        assert "★" in item and '<span class="km">' not in item  # favourite: no distance
    with web_client(tmp_path / "b", home_coords="52.52186,13.41322") as c:
        login(c)
        assert '<span class="km">· ' in c.get("/web/item/AK03318824").text


def test_no_home_no_distances(tmp_path):
    with web_client(tmp_path) as c:
        login(c)
        assert "VOEBB_HOME_ADDRESS" in c.get("/web/libraries").text
        assert 'class="km"' not in c.get("/web/item/AK03318824").text
        assert KAFKA.isbn  # same fixtures as test_web


def test_short_names():
    from gateway.places import short_name

    assert short_name("ZLB: Kinder- und Jugendbibliothek mit Lernzentrum") == "KiJuBi"
    assert short_name("Pankow: Bibliothek am Wasserturm") == "Wasserturm"
    assert short_name("Neukölln: Helene-Nathan-Bibliothek") == "Helene-Nathan"
    assert short_name("Treptow-Köpenick: Stadtteilbibliothek Altglienicke") == "Altglienicke"
    assert short_name("Somewhere new") == "Somewhere new"


def test_service_only_media():
    from gateway.places import needs_service

    for media in ("Konsolenspiel", "Konventionelles Spiel", "Tonie-Figur", "Laptop"):
        assert needs_service(media), media
    for media in ("", "Buch", "DVD", "Spielfilm", "Hörbuch"):
        assert not needs_service(media), media


def test_bundled_service_hours_no_sunday_service_at_kijubi():
    from datetime import datetime

    from gateway import hours
    from gateway.places import load_branches

    kijubi = load_branches()["ZLB: Kinder- und Jugendbibliothek mit Lernzentrum"]
    sunday_noon = datetime(2026, 12, 13, 12, 0, tzinfo=hours.BERLIN)
    assert hours.status(hours.parse(kijubi["hours"]), sunday_noon).open_now
    staffed = hours.status(hours.parse(kijubi["staffed"]), sunday_noon)
    assert not staffed.open_now and staffed.next_day == 0  # Monday
