"""The find area of the SPA API (gateway.spa_api_find): Search, item, book, Discover,
followed authors and bulk wishes - the same data and rules as the web pages."""

from __future__ import annotations

import time

from .test_spa_api import api  # noqa: F401 - fixture
from .test_web import KAFKA, _site_items


def test_search_hits_carry_series_read_wishes_and_formats(api):  # noqa: F811
    body = api.get("/web/api/search", params={"q": "Kafka", "reader": "martin"}).json()
    assert body["q"] == "Kafka" and body["results"] and body["pages"] == 1
    assert {"book", "e_book", "console_game"} <= {f["key"] for f in body["formats"] if f["main"]}
    assert any(not f["main"] for f in body["formats"])  # the rest: "More formats"
    assert body["as_of"] and body["as_of_text"].startswith("data as of")
    hit = body["results"][0]
    assert hit["page"] == 1 and hit["where"] is None  # no cached item page: VÖBB's text only
    assert hit["read"] == [] and hit["marked"] == ""
    api.post("/web/api/wishlist", json={"item_id": hit["item_id"], "reader": "martin"})
    r = api.post(
        "/web/api/reading/mark",
        json={"reader": "martin", "item_id": hit["item_id"], "title": hit["full_title"]},
    )
    key = r.json()["key"]
    assert key
    again = api.get("/web/api/search", params={"q": "Kafka", "reader": "martin"}).json()
    first = again["results"][0]
    assert first["wished_by"] == ["martin"] and first["marked"] == key
    assert [(x["reader"], x["kind"]) for x in first["read"]] == [("martin", "marked")]
    assert first["read_by"] == ["martin"]
    # for another reader the ✓ is not pressed
    anna = api.get("/web/api/search", params={"q": "Kafka", "reader": "anna"}).json()
    assert anna["results"][0]["marked"] == ""
    api.post("/web/api/reading/unmark", json={"reader": "martin", "key": key})
    gone = api.get("/web/api/search", params={"q": "Kafka", "reader": "martin"}).json()
    assert gone["results"][0]["marked"] == ""
    assert api.get("/web/api/search", params={"q": "K"}).json()["results"] == []


def test_search_uses_cached_item_pages_for_where(api):  # noqa: F811
    hit = api.get("/web/api/search", params={"q": "Kafka"}).json()["results"][0]
    api.get(f"/web/api/item/{hit['item_id']}")  # caches the item page
    calls = dict(api.fakes["martin"].calls)
    again = api.get("/web/api/search", params={"q": "Kafka"}).json()["results"][0]
    assert again["where"]["any"] and again["where"]["other"][0]["short"]
    assert api.fakes["martin"].calls == calls  # no VÖBB request for it


def test_search_shelf_needs_preferred_branches(api):  # noqa: F811
    body = api.get("/web/api/search", params={"q": "Kafka", "shelf": True}).json()
    assert body["shelf"] is False and body["shelf_info"] is None  # nobody has libraries set


def test_item_has_where_copies_options_and_read(api):  # noqa: F811
    _site_items(api)
    api.post("/web/api/wishlist", json={"item_id": "AK1", "reader": "anna"})
    body = api.get("/web/api/item/AK1", params={"reader": "anna"}).json()
    assert body["title"] == "Titel AK1" and body["wished_by"] == ["anna"]
    copy = body["copies"][0]
    assert copy["shelf_mark"] == "Kaf 2" and copy["kind"] == "ok" and copy["short"]
    assert body["libraries"] == 1 and body["where"]["any"]
    assert body["visit_branch"] == copy["branch"] and body["magazin"] == ""
    assert body["card"] == "anna" and isinstance(body["options"], list)
    assert body["needs_service"] is False and body["home"] is None
    assert {p["name"] for p in body["places"]} == {o["pickup_branch"] for o in body["options"]} - {
        ""
    }
    assert body["as_of_text"]
    magazin = api.get("/web/api/item/AK3").json()
    assert magazin["magazin"] and magazin["copies"][0]["kind"] == "magazin"


def test_discover_costs_no_voebb_request_and_lists_follows(api):  # noqa: F811
    calls = dict(api.fakes["martin"].calls)
    empty = api.get("/web/api/discover").json()
    assert empty["results"] is None and empty["follows"] == [] and empty["bulk_max"] == 20
    r = api.post("/web/api/authors", json={"reader": "anna", "name": "  Franz   Kafka "})
    assert r.json() == {"name": "Franz Kafka", "readers": [{"id": "anna", "name": "Anna"}]}
    body = api.get("/web/api/discover", params={"q": "Kafka", "language": "xx"}).json()
    assert body["language"] == "" and body["results"]
    assert body["results"][0]["title"] and body["results"][0]["authors"]
    assert body["follows"] == [{"name": "Franz Kafka", "readers": [{"id": "anna", "name": "Anna"}]}]
    assert api.fakes["martin"].calls == calls  # metadata only
    assert api.post(
        "/web/api/authors/remove", json={"reader": "anna", "name": "Franz Kafka"}
    ).json()
    assert api.get("/web/api/discover").json()["follows"] == []
    assert api.post("/web/api/authors", json={"reader": "anna", "name": " "}).status_code == 422


def test_book_page_checks_voebb_once_and_lists_versions(api):  # noqa: F811
    body = api.get("/web/api/book", params={"q": "", "title": "Kafka", "reader": "anna"}).json()
    assert body["book"]["title"] and body["checked"]
    assert body["status"] in ("not_found", "mine", "other", "now", "none", "catalogue")
    assert all("print" in v and "wished_by" in v for v in body["versions"])
    assert body["following"] is False
    assert api.get("/web/api/book").status_code == 422


def test_book_wish_is_a_placeholder_looked_up_in_the_background(api):  # noqa: F811
    r = api.post(
        "/web/api/book/wish",
        json={"reader": "anna", "isbn": KAFKA.isbn, "title": "Die Verwandlung"},
    )
    assert r.json() == {"added": 1, "skipped": 0, "capped": 0}
    again = api.post("/web/api/book/wish", json={"reader": "anna", "isbn": KAFKA.isbn})
    assert again.json()["skipped"] == 1
    assert api.post("/web/api/book/wish", json={"reader": "anna"}).status_code == 422
    for _ in range(100):  # the background lookup ran (or gave up) without a crash
        rows = api.get("/web/api/wishlist").json()["rows"]
        if rows and rows[0]["status"] != "pending":
            break
        time.sleep(0.02)
    assert rows and rows[0]["reader"] == "anna"


def test_bulk_wishes(api):  # noqa: F811
    picks = [{"id": "AK1", "title": "Eins"}, {"id": "AK2", "title": "Zwei"}, {"id": ""}]
    r = api.post("/web/api/wishlist/bulk", json={"reader": "anna", "kind": "item", "picks": picks})
    assert r.json() == {"added": 2, "skipped": 1, "capped": 0}
    again = api.post("/web/api/wishlist/bulk", json={"reader": "anna", "picks": picks[:1]})
    assert again.json()["skipped"] == 1
    books = [{"isbn": "", "title": f"Buch {n}", "author": "A"} for n in range(25)]
    capped = api.post(
        "/web/api/wishlist/bulk", json={"reader": "martin", "kind": "book", "picks": books}
    ).json()
    assert capped["added"] == 20 and capped["capped"] == 5


def test_find_writes_need_csrf(api):  # noqa: F811
    api.headers.pop("X-CSRF-Token")
    for path, body in (
        ("/web/api/book/wish", {"title": "x"}),
        ("/web/api/authors", {"name": "x"}),
    ):
        assert api.post(path, json=body).status_code == 403, path


def test_openapi_has_the_find_routes(api):  # noqa: F811
    paths = api.get("/web/api/openapi.json").json()["paths"]
    assert {
        "/web/api/search",
        "/web/api/item/{item_id}",
        "/web/api/book",
        "/web/api/discover",
        "/web/api/authors",
    } <= set(paths)
    assert "/web/api/find/bulk" not in paths  # Search and Discover use /wishlist/bulk


def test_item_places_tell_distance_hours_and_the_service_desk(tmp_path):
    from datetime import datetime

    from gateway import hours
    from gateway.pickup import PickupOption
    from gateway.places import Places
    from gateway.spa_api_find import _option_places

    from .test_web import web_settings

    tower, far = "Pankow: Bibliothek am Wasserturm", "Mitte: Bibliothek am Luisenbad"
    branches = {
        tower: {
            "lat": 52.53,
            "lon": 13.41,
            "address": "Prenzlauer Allee 227",
            "hours": "Mo-Fr 08:00-22:00",
            "staffed": "Mo-Fr 13:00-18:00",
        },
        far: {"lat": 52.55, "lon": 13.37, "hours": "Mo-Fr 10:00-19:00"},
    }
    settings = web_settings(tmp_path).model_copy(update={"home_coords": "52.52,13.40"})
    places = Places(settings, None, branches=branches)  # type: ignore[arg-type]

    def walk(branch: str) -> PickupOption:
        return PickupOption("walk_in", branch, branch, 0.0, 0.0, True, "now", False)

    options = [walk(far), walk(tower), PickupOption("home_delivery", "", far, 3.5, 0, 1, "", 1)]
    monday_10 = datetime(2026, 12, 14, 10, 0, tzinfo=hours.BERLIN)

    game = _option_places(places, options, ["Wasserturm"], True, monday_10)
    assert [p.name for p in game] == [tower, far]  # nearest first, home delivery has none
    first = game[0]
    assert first.fav and first.distance and first.km is not None and first.lat == 52.53
    assert first.open_now and first.today == "08:00–22:00" and first.desk == "service 13:00–18:00"
    assert not first.service_now and first.service.startswith("No service now")
    assert not first.usable_now  # open, but a game needs the desk
    assert game[1].open_now and game[1].service_now and game[1].usable_now  # staffed = open
    assert game[1].service == "" and game[1].desk == ""

    book = _option_places(places, options, [], False, monday_10)
    assert book[0].usable_now and not book[0].fav  # self-service is fine for a book
