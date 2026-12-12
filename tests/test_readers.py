"""Readers (docs/READERS.md): logins, cards and readers are separate; wishes and reading
belong to readers."""

from __future__ import annotations

from .test_web import csrf, login, web  # noqa: F401 - pytest fixture


def readers(web):  # noqa: F811
    return {r.id: r for r in web.app.state.service.readers}


def test_cards_seed_readers_and_a_login_gets_its_own(web):  # noqa: F811
    login(web)  # "Mama" matches no card's reader: a new reader, linked to the login
    found = readers(web)
    assert found["martin"].cards == ("martin",) and found["anna"].cards == ("anna",)
    assert found["mama"].sub == "u1" and found["mama"].cards == ()
    page = web.get("/web/readers").text
    assert "Mama" in page and "(you)" in page and "stamp brand me-long" in page  # THIS IS ME
    login(web)  # again: same reader, no duplicate
    assert len(readers(web)) == 3


def test_a_login_links_to_the_reader_with_its_name(web):  # noqa: F811
    service = web.app.state.service
    import asyncio

    asyncio.run(service.reader_update("anna", "Mama", ["anna"]))  # rename the card's reader
    login(web)
    assert readers(web)["anna"].sub == "u1" and "mama" not in readers(web)


def test_household_page_adds_links_and_deletes_readers(web):  # noqa: F811
    login(web)
    token = csrf(web, "/web/readers")
    post = lambda **data: web.post("/web/readers", data={"csrf": token, **data})  # noqa: E731
    assert post(do="add", name="Laura", cards="anna").status_code == 303
    assert readers(web)["laura"].cards == ("anna",)
    post(do="me", reader="laura")  # this login is Laura now
    assert readers(web)["laura"].sub == "u1" and readers(web)["mama"].sub is None
    post(do="save", reader="laura", name="Laura K.", cards="martin")
    assert readers(web)["laura"].name == "Laura K." and readers(web)["laura"].cards == ("martin",)
    assert post(do="delete", reader="anna").status_code == 502  # a card's own reader stays
    post(do="delete", reader="mama")
    assert "mama" not in readers(web)


def test_wishes_belong_to_readers_and_use_their_card(web):  # noqa: F811
    login(web)
    token = csrf(web, "/web/search?q=kafka")
    r = web.post(
        "/web/wishlist",
        data={"csrf": token, "item_id": "AK1", "account": "mama", "title": "Die Verwandlung"},
    )
    assert r.status_code == 303
    service = web.app.state.service
    import asyncio

    [entry] = asyncio.run(service.wishlist("mama"))
    # Mama has no card: alerts use the default card's libraries
    assert entry.branches == service.settings.branches_for("martin")
    assert "Mama" in web.get("/web/wishlist").text


def test_returned_loans_ask_who_read_them(web):  # noqa: F811
    login(web)
    web.get("/web/")  # both cards' loans land in the history
    store = web.app.state.service.store
    import asyncio

    asyncio.run(store.history_record("anna", []))  # all of Anna's loans are back
    pending = asyncio.run(store.returned_pending())
    assert pending and all(row["account"] == "anna" for row in pending)
    assert "who read" in web.get("/web/").text
    page = web.get("/web/reading").text
    assert 'name="reader" value="anna"' in page  # the card's own reader first
    token = csrf(web, "/web/reading")
    first, second = pending[0], pending[1]
    web.post(
        "/web/returned",
        data={"csrf": token, "card": "anna", "key": first["key"], "reader": "anna"},
    )
    web.post("/web/returned", data={"csrf": token, "card": "anna", "key": second["key"]})
    left = asyncio.run(store.returned_pending())
    assert len(left) == len(pending) - 2
    marks = asyncio.run(store.read_marks("anna"))
    assert [m["title"] for m in marks] == [first["title"]] and marks[0]["marked_by"] == "Mama"
    assert first["title"] in web.get("/web/reading", params={"reader": "anna"}).text
    web.post("/web/returned/skip-all", data={"csrf": token})
    assert asyncio.run(store.returned_pending()) == []


def test_loans_and_trip_have_read_buttons_for_the_cards_reader(web):  # noqa: F811
    login(web)
    page = web.get("/web/", params={"view": "list"}).text
    assert 'action="/web/read"' in page and 'name="account" value="anna"' in page
    page = web.get("/web/", params={"view": "cards"}).text
    assert page.count('action="/web/read"') >= 2
    token = csrf(web, "/web/")
    import asyncio
    import re

    title = re.search(r'action="/web/read">.*?name="title" value="([^"]+)"', page, re.S).group(1)
    web.post("/web/read", data={"csrf": token, "account": "anna", "title": title, "next": "/web/"})
    marks = asyncio.run(web.app.state.service.store.read_marks("anna"))
    assert [m["title"] for m in marks] == [title]
    assert 'name="undo"' in web.get("/web/").text  # pressed now


def test_reading_page_borrowed_before_per_reader_without_games(web):  # noqa: F811
    import asyncio

    login(web)
    store = web.app.state.service.store
    loans = [
        {"title": "Momo", "author": "Michael Ende", "barcode": "B1"},
        {"title": "Mario Kart 8", "media_type": "Konsolenspiel", "barcode": "B2"},
    ]
    asyncio.run(store.history_record("anna", loans))
    asyncio.run(store.history_record("anna", []))  # both went back
    page = web.get("/web/reading", params={"reader": "anna"}).text
    asked, borrowed = page.split('class="sheet flush rd-borrowed"')
    assert "Momo" in asked and "Mario Kart" not in asked  # games are played, not read
    assert "Momo" in borrowed and "Mario Kart" not in borrowed
    assert [r["title"] for r in asyncio.run(store.returned_pending())] == ["Momo"]  # skipped
    page = web.get("/web/reading", params={"reader": "martin"}).text
    assert "Momo" not in page.split('class="sheet flush rd-borrowed"')[1]  # Anna's card only
