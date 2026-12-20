"""Read marks and "who read it?" in the SPA API (gateway.spa_api_reading): the Reading page
and every ✓ Read of the app (Loans, Search, item, book, Discover, ticked results) - one set
of routes, so a mark made anywhere shows everywhere."""

from __future__ import annotations

from datetime import date

from .test_spa_api import api  # noqa: F401 - pytest fixture
from .test_spa_api_household import _strings
from .test_web import _site_items

ROUTES = (
    "/reading/mark",
    "/reading/mark-many",
    "/reading/unmark",
    "/reading/date",
    "/reading/returned",
    "/reading/returned/skip-all",
)


def _store(api):  # noqa: F811
    return api.app.state.service.store


def _mark(api, **body) -> dict:  # noqa: F811
    r = api.post("/web/api/reading/mark", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _returned(api) -> list[dict]:  # noqa: F811
    """Anna's loans all went back: they wait for "who read it?"."""
    api.get("/web/api/loans")  # both cards' loans land in the history
    api.portal.call(_store(api).history_record, "anna", [])
    return api.get("/web/api/reading", params={"reader": "anna"}).json()["pending"]


def _keys(rows: list[dict]) -> list[tuple[str, str, str]]:
    return [(r["card"], r["key"], r["title"]) for r in rows]


# ------------------------------------------------------------------- marks


def test_mark_unmark_and_date(api):  # noqa: F811
    body = {"reader": "anna", "title": "Der Process", "author": "Franz Kafka", "isbn": ""}
    r = _mark(api, **body)
    assert r["reader"] == "anna" and r["key"] and r["added"]
    key = r["key"]
    assert _mark(api, **body) == {"reader": "anna", "key": key, "added": False}  # already
    reading = api.get("/web/api/reading", params={"reader": "anna"}).json()
    assert reading["reader"] == "anna" and reading["reader_name"]
    [mark] = [m for m in reading["marks"] if m["key"] == key]
    assert mark["title"] == "Der Process" and mark["marked_by"] == "Mama" and mark["read_on"] == ""
    by_name = _mark(api, **{**body, "reader": "Anna"})  # a reader's name works too
    assert by_name == {"reader": "anna", "key": key, "added": False}

    def dated(read_on: str):
        return api.post(
            "/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": read_on}
        )

    r = dated("3.2025")  # the web app's parser: German order too
    assert r.status_code == 200 and r.json()["read_on"] == "2025-03"
    assert r.json()["key"] == key and r.json()["read_on_text"] == "Mar 2025"
    assert dated("1.2.2026").json()["read_on"] == "2026-02-01"
    assert dated("2025").json()["read_on_text"] == "2025"
    bad = dated("soon")
    assert bad.status_code == 422 and "not a date" in bad.json()["detail"]
    future = dated(f"{date.today().year + 1}")
    assert future.status_code == 422 and "future" in future.json()["detail"]
    assert dated("2025-13").status_code == 422
    cleared = api.post("/web/api/reading/date", json={"reader": "anna", "key": key})
    assert cleared.json()["read_on"] == "" and cleared.json()["read_on_text"] == ""
    unknown = api.post("/web/api/reading/date", json={"reader": "anna", "key": "nope"})
    assert unknown.status_code == 404

    r = api.post("/web/api/reading/unmark", json={"reader": "anna", "key": key})
    assert r.json() == {"removed": True}
    assert api.post("/web/api/reading/unmark", json={"reader": "anna", "key": key}).json() == {
        "removed": False
    }
    assert not api.get("/web/api/reading", params={"reader": "anna"}).json()["marks"]
    nothing = api.post("/web/api/reading/mark", json={"reader": "anna", "author": "Kafka"})
    assert nothing.status_code == 422 and nothing.json()["detail"] == "Give an ISBN or a title."
    stranger = api.post("/web/api/reading/mark", json={"reader": "nobody", "title": "X"})
    assert stranger.status_code == 404


def test_marks_are_newest_read_first(api):  # noqa: F811
    for title, read_on in (("Old", "2020"), ("Undated", ""), ("New", "2025-06-01")):
        key = _mark(api, reader="anna", title=title)["key"]
        if read_on:
            api.post(
                "/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": read_on}
            )
    marks = api.get("/web/api/reading", params={"reader": "anna"}).json()["marks"]
    assert [m["title"] for m in marks] == ["New", "Old", "Undated"]


def test_a_mark_on_loans_shows_on_item_search_and_reading(api):  # noqa: F811
    """The Loans ✓ (isbn/title/author) and the item "Read" button (record id) are one mark."""
    loans = api.get("/web/api/loans").json()["loans"]
    extras = api.get("/web/api/loans/extras").json()["loans"]
    row = next(x for x in extras if x["readable"])
    loan = next(x for x in loans if x["key"] == row["key"] and x["card"] == row["card"])
    assert row["marked"] == {} and not row["read_before"]
    key = _mark(
        api, reader=row["card"], isbn=row["isbn"], title=loan["title"], author=loan["author"]
    )["key"]
    after = api.get("/web/api/loans/extras").json()["loans"]
    again = next(x for x in after if x["card"] == row["card"] and x["key"] == row["key"])
    assert again["marked"] == {row["card"]: key}  # read_before: "has it now" wins, as on /web
    marks = api.get("/web/api/reading", params={"reader": row["card"]}).json()["marks"]
    assert [m["key"] for m in marks] == [key]
    api.post("/web/api/reading/unmark", json={"reader": row["card"], "key": key})
    after = api.get("/web/api/loans/extras").json()["loans"]
    assert next(x for x in after if x["key"] == row["key"])["marked"] == {}

    # the item page's "Read" (by record) and its date
    _site_items(api)
    key = _mark(api, reader="anna", item_id="AK1", title="Titel AK1")["key"]
    item = api.get("/web/api/item/AK1", params={"reader": "anna"}).json()
    assert item["marked"] == key and item["marked_on"] == ""
    assert [(x["reader"], x["kind"]) for x in item["read"]] == [("anna", "marked")]
    api.post("/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": "2026-03"})
    assert api.get("/web/api/item/AK1", params={"reader": "anna"}).json()["marked_on"] == "2026-03"
    marks = api.get("/web/api/reading", params={"reader": "anna"}).json()["marks"]
    assert [(m["key"], m["read_on"]) for m in marks] == [(key, "2026-03")]
    assert api.get("/web/api/item/AK1", params={"reader": "martin"}).json()["marked"] == ""


def test_mark_many_ticked_results(api):  # noqa: F811
    api.post(
        "/web/api/wishlist/bulk",
        json={"reader": "anna", "picks": [{"id": "AK1", "title": "Eins"}, {"id": "AK2"}]},
    )
    books = [{"item_id": "AK1", "title": "Eins"}, {"isbn": "", "title": "Zwei"}, {"author": "A"}]
    r = api.post("/web/api/reading/mark-many", json={"reader": "anna", "books": books})
    assert r.json() == {"marked": 2}  # the one without id, ISBN or title is skipped
    again = api.post("/web/api/reading/mark-many", json={"reader": "anna", "books": books})
    assert again.json() == {"marked": 0}
    titles = {m["title"] for m in api.get("/web/api/reading?reader=anna").json()["marks"]}
    assert titles == {"Eins", "Zwei"}
    rows = api.get("/web/api/wishlist").json()["rows"]
    read = {w["item_id"]: w["read_by"] for w in rows if w["reader"] == "anna"}
    assert read["AK1"] == ["anna"] and read["AK2"] == []  # the wishlist's read notice
    many = [{"title": f"B{n}"} for n in range(201)]
    assert api.post("/web/api/reading/mark-many", json={"books": many}).status_code == 422


# ---------------------------------------------------------- who read it?


def test_returned_loans_who_read_them(api):  # noqa: F811
    pending = _returned(api)
    assert pending and {p["card"] for p in pending} == {"anna"}
    assert pending[0]["readers"] == ["anna"] and pending[0]["card_name"]
    # the Loans page asks the same question with the same rows (an ISBN may arrive between
    # the two reads: covers are looked up in the background)
    assert _keys(api.get("/web/api/loans/extras").json()["returned"]) == _keys(pending)
    body = api.get("/web/api/reading", params={"reader": "anna"}).json()
    assert body["borrowed"] and {b["card"] for b in body["borrowed"]} == {"anna"}
    assert api.get("/web/api/reading", params={"reader": "martin"}).json()["borrowed"] == []

    first, second = pending[0], pending[1]
    r = api.post(
        "/web/api/reading/returned",
        json={"card": "anna", "key": first["key"], "reader": "anna"},
    )
    assert r.status_code == 200 and r.json()["reader"] == "anna" and r.json()["key"]
    r = api.post("/web/api/reading/returned", json={"card": "anna", "key": second["key"]})
    assert r.json() == {"reader": "", "key": ""}  # nobody read it
    left = api.get("/web/api/reading", params={"reader": "anna"}).json()["pending"]
    assert len(left) == len(pending) - 2
    assert _keys(api.get("/web/api/loans/extras").json()["returned"]) == _keys(left)
    marks = api.portal.call(_store(api).read_marks, "anna")
    assert [m["title"] for m in marks] == [first["title"]] and marks[0]["marked_by"] == "Mama"
    gone = api.post("/web/api/reading/returned", json={"card": "anna", "key": "gone"})
    assert gone.status_code == 404

    r = api.post("/web/api/reading/returned/skip-all")
    assert r.json() == {"skipped": len(left)}
    assert api.get("/web/api/reading").json()["pending"] == []
    assert api.get("/web/api/loans/extras").json()["returned"] == []


# ------------------------------------------------------------------ rules


def test_reading_writes_need_csrf(api):  # noqa: F811
    api.headers.pop("X-CSRF-Token")
    for path in ROUTES:
        assert api.post("/web/api" + path, json={"key": "x", "card": "anna"}).status_code == 403


def test_never_a_card_number_or_password(api):  # noqa: F811
    """Cards are named by their configured name and display name only (hard rule 8)."""
    pending = _returned(api)
    bodies = [
        api.get("/web/api/reading", params={"reader": "anna"}).json(),
        api.get("/web/api/loans/extras").json(),
        _mark(api, reader="anna", title="X"),
        api.post(
            "/web/api/reading/mark-many", json={"reader": "anna", "books": [{"title": "Y"}]}
        ).json(),
        api.post(
            "/web/api/reading/returned",
            json={"card": "anna", "key": pending[0]["key"], "reader": "anna"},
        ).json(),
        api.post("/web/api/reading/returned/skip-all").json(),
    ]
    key = bodies[0]["marks"][0]["key"] if bodies[0]["marks"] else bodies[2]["key"]
    bodies.append(
        api.post(
            "/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": "2025"}
        ).json()
    )
    bodies.append(api.get("/web/api/reading", params={"reader": "anna"}).json())
    values = set(_strings(bodies))
    for cfg in api.app.state.service.settings.account_configs.values():
        # whole values: the test card numbers ("111") also occur inside timestamps
        assert cfg.card_number not in values
        assert not any(cfg.password.get_secret_value() in v for v in values)


def test_openapi_has_one_set_of_reading_routes(api):  # noqa: F811
    paths = set(api.get("/web/api/openapi.json").json()["paths"])
    assert {"/web/api/reading"} | {"/web/api" + p for p in ROUTES} <= paths
    for old in ("/loans/read", "/loans/returned", "/read", "/read/date"):
        assert "/web/api" + old not in paths
