"""The wishlist and series parts of the SPA API (gateway.spa_api_wishlist): adding by
record, ISBN/title and in bulk, editions as a job, switching, read notices, series check."""

from __future__ import annotations

import pytest

from voebb import Copy, ItemDetail

from .test_editions import BOOK, CD, EBOOK
from .test_spa_api import _wait, api  # noqa: F401 - fixture re-use
from .test_web import KIJUBI, _no_results, _site_items, login, web_client


def _rows(api, reader: str = "") -> list[dict]:  # noqa: F811
    rows = api.get("/web/api/wishlist").json()["rows"]
    return [r for r in rows if not reader or r["reader"] == reader]


def test_wish_a_book_by_title_is_looked_up_in_the_background(api):  # noqa: F811
    for fake in api.fakes.values():
        fake.search = _no_results
    assert api.post("/web/api/wishlist/book", json={"reader": "anna"}).status_code == 422
    r = api.post(
        "/web/api/wishlist/book",
        json={"reader": "anna", "title": "Ganz neues Buch", "author": "X Y", "isbn": ""},
    )
    assert r.json() == {"added": 1, "skipped": 0, "capped": 0}
    again = api.post(
        "/web/api/wishlist/book",
        json={"reader": "anna", "title": "Ganz neues Buch", "author": "X Y"},
    )
    assert again.json()["skipped"] == 1
    row = _rows(api, "anna")[0]
    assert row["item_id"].startswith("find:") and row["title"] == "Ganz neues Buch"
    assert row["branches"] == api.app.state.service.reader_branches("anna")


def test_bulk_adds_records_and_placeholders_and_marks_read(api, monkeypatch):  # noqa: F811
    from gateway import viewmodels

    monkeypatch.setattr(viewmodels, "BULK_DISCOVER_MAX", 2)
    for fake in api.fakes.values():
        fake.search = _no_results
    r = api.post(
        "/web/api/wishlist/bulk",
        json={
            "reader": "anna",
            "kind": "item",
            "picks": [{"id": "AK1", "title": "Die Verwandlung"}, {"id": "AK2", "title": "Zwei"}],
        },
    )
    assert r.json() == {"added": 2, "skipped": 0, "capped": 0, "marked": 0}
    assert api.fakes["anna"].calls.get("item", 0) == 0  # adding records asks nobody
    picks = [{"title": f"Buch {i}", "author": "X Y", "series": "Reihe", "no": i} for i in range(4)]
    r = api.post("/web/api/wishlist/bulk", json={"reader": "anna", "kind": "book", "picks": picks})
    assert r.json() == {"added": 2, "skipped": 0, "capped": 2, "marked": 0}
    titles = {w["title"]: w for w in _rows(api, "anna")}
    assert {"Buch 0", "Buch 1"} <= set(titles) and "Buch 2" not in titles
    assert titles["Buch 1"]["series"] == "Reihe" and titles["Buch 1"]["number"] == 1

    r = api.post(
        "/web/api/wishlist/bulk",
        json={"reader": "anna", "do": "read", "picks": [{"id": "AK1", "title": "Die Verwandlung"}]},
    )
    assert r.json()["marked"] == 1
    read = {w["item_id"]: w["read_by"] for w in _rows(api, "anna")}
    assert read["AK1"] == ["anna"] and read["AK2"] == []


@pytest.fixture
def cd_api(tmp_path):
    """Reader 'anna' watches the audiobook CD (its item page cached); logged in, CSRF set."""
    with web_client(tmp_path) as client:
        login(client)
        client.headers["X-CSRF-Token"] = client.get("/web/api/session").json()["csrf_token"]
        service = client.app.state.service
        call = client.portal.call
        call(
            lambda: service.store.wishlist_add(
                "anna", "AKCD", title=BOOK.title, author="Katja Brandis", note="birthday"
            )
        )
        cd = ItemDetail(
            item_id="AKCD",
            title=CD.title,
            media_type="CD",
            copies=(Copy(branch="Pankow: Bibliothek am Wasserturm"),),
        )
        call(lambda: service.store.cache_put("item:AKCD", cd, 3600))
        yield client


def test_editions_are_a_job_then_the_wish_switches_to_the_book(cd_api):
    client = cd_api
    row = _rows(client, "anna")[0]
    assert row["format"] == {"media": "CD", "print": False, "others": None}  # not looked up

    async def search(query, formats=None, limit=20, **kw):
        return [CD, BOOK, EBOOK]

    for fake in client.fakes.values():
        fake.search = search
    job = client.post("/web/api/wishlist/editions", json={"item_id": "AKCD", "reader": "anna"})
    assert job.status_code == 202 and job.json()["kind"] == "find_editions"
    done = _wait(client, job.json()["id"])
    assert done["state"] == "done" and done["result"]["printed"] == 1
    others = _rows(client, "anna")[0]["format"]["others"]
    assert [(o["item_id"], o["print"]) for o in others] == [("AKBOOK", True), ("AKEBOOK", False)]

    bad = client.post(
        "/web/api/wishlist/switch", json={"item_id": "AKCD", "reader": "anna", "to": "AKOTHER"}
    )
    assert bad.status_code == 422 and "not one of this wish" in bad.json()["detail"]
    r = client.post(
        "/web/api/wishlist/switch", json={"item_id": "AKCD", "reader": "anna", "to": "AKBOOK"}
    )
    assert r.json() == {"item_id": "AKBOOK"}
    service = client.app.state.service
    wishes = client.portal.call(service.wishlist, "anna")
    assert [(e.item_id, e.note) for e in wishes] == [("AKBOOK", "birthday")]  # note kept
    missing = client.post("/web/api/wishlist/editions", json={"item_id": "AKCD", "reader": "anna"})
    assert missing.status_code == 422  # no longer on the wishlist


def test_check_status_and_magazin_branch(api):  # noqa: F811
    _site_items(api)
    assert api.get("/web/api/wishlist/check").json() is None
    api.post("/web/api/wishlist", json={"item_id": "AK3", "reader": "martin", "title": "Drei"})
    job = api.post("/web/api/wishlist/check", json={"reader": ""}).json()
    assert _wait(api, job["id"])["state"] == "done"
    status = api.get("/web/api/wishlist/check").json()
    assert status["id"] == job["id"] and status["result"]["wanted"] == 1
    body = api.get("/web/api/wishlist").json()
    assert body["last_check"] and body["checks"] == 40
    row = body["rows"][0]
    assert row["magazin"] and row["magazin_branch"] == KIJUBI  # "Order to the pickup shelf"


def test_series_check_is_a_job(api):  # noqa: F811
    body = api.get("/web/api/series", params={"name": "Beispielreihe"}).json()
    assert isinstance(body["preferred"], list) and body["cap"] > 0
    assert body["wish_all_left"] == 0
    job = api.post("/web/api/series/check", json={"series": "Beispielreihe"}).json()
    assert job["kind"] == "check_series" and job["icon"] == "search-check"
    done = _wait(api, job["id"])
    assert done["state"] == "done" and set(done["result"]) == {"checked", "unchecked"}
    assert api.post("/web/api/series/check", json={"series": " "}).status_code == 422
