"""SPA API of the household pages (gateway/spa_api_household.py): Reading, Household,
Cards, Libraries, Status - JSON twins of /web/reading, /web/readers, /web/cards,
/web/libraries and /web/status."""

from __future__ import annotations

from .test_spa_api import _wait, api  # noqa: F401 - pytest fixture
from .test_web import lan_app, lan_client, login, web_client


def _store(api):  # noqa: F811
    return api.app.state.service.store


# ------------------------------------------------------------------- reading


def test_reading_marks_dates_and_unmarks(api):  # noqa: F811
    r = api.post(
        "/web/api/reading/mark",
        json={"reader": "anna", "title": "Der Process", "author": "Franz Kafka", "isbn": ""},
    )
    assert r.status_code == 200 and r.json()["marked"]
    key = r.json()["key"]
    again = api.post(
        "/web/api/reading/mark",
        json={"reader": "anna", "title": "Der Process", "author": "Franz Kafka"},
    )
    assert again.status_code == 200 and not again.json()["marked"]  # it already was
    body = api.get("/web/api/reading", params={"reader": "anna"}).json()
    assert body["reader"] == "anna" and body["reader_name"]
    [mark] = [m for m in body["marks"] if m["key"] == key]
    assert mark["title"] == "Der Process" and mark["marked_by"] == "Mama" and mark["read_on"] == ""

    r = api.post("/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": "3.2025"})
    assert r.status_code == 200 and r.json()["read_on"] == "2025-03"
    assert r.json()["read_on_text"] == "Mar 2025"
    bad = api.post("/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": "soon"})
    assert bad.status_code == 422 and "not a date" in bad.json()["detail"]
    future = api.post(
        "/web/api/reading/date", json={"reader": "anna", "key": key, "read_on": "2999"}
    )
    assert future.status_code == 422 and "future" in future.json()["detail"]
    cleared = api.post("/web/api/reading/date", json={"reader": "anna", "key": key})
    assert cleared.json()["read_on"] == ""
    unknown = api.post("/web/api/reading/date", json={"reader": "anna", "key": "nope"})
    assert unknown.status_code == 422

    r = api.post("/web/api/reading/unmark", json={"reader": "anna", "key": key})
    assert r.json() == {"removed": True}
    assert not api.get("/web/api/reading", params={"reader": "anna"}).json()["marks"]
    assert api.post("/web/api/reading/mark", json={"reader": "anna"}).status_code == 422


def test_reading_marks_are_newest_read_first(api):  # noqa: F811
    for title, read_on in (("Old", "2020"), ("Undated", ""), ("New", "2025-06-01")):
        key = api.post("/web/api/reading/mark", json={"reader": "anna", "title": title}).json()
        if read_on:
            api.post(
                "/web/api/reading/date",
                json={"reader": "anna", "key": key["key"], "read_on": read_on},
            )
    marks = api.get("/web/api/reading", params={"reader": "anna"}).json()["marks"]
    assert [m["title"] for m in marks] == ["New", "Old", "Undated"]


def test_returned_loans_who_read_them_and_borrowed_before(api):  # noqa: F811
    api.get("/web/api/loans")  # both cards' loans land in the history
    store = _store(api)
    api.portal.call(store.history_record, "anna", [])  # all of Anna's loans went back
    body = api.get("/web/api/reading", params={"reader": "anna"}).json()
    pending = body["pending"]
    assert pending and {p["card"] for p in pending} == {"anna"}
    assert pending[0]["readers"] == ["anna"] and pending[0]["card_name"]
    assert body["borrowed"] and {b["card"] for b in body["borrowed"]} == {"anna"}
    assert api.get("/web/api/reading", params={"reader": "martin"}).json()["borrowed"] == []

    first, second = pending[0], pending[1]
    r = api.post(
        "/web/api/reading/returned",
        json={"card": "anna", "key": first["key"], "reader": "anna"},
    )
    assert r.status_code == 200 and r.json()["reader"] == "anna"
    api.post("/web/api/reading/returned", json={"card": "anna", "key": second["key"]})
    body = api.get("/web/api/reading", params={"reader": "anna"}).json()
    assert len(body["pending"]) == len(pending) - 2
    assert [m["title"] for m in body["marks"]] == [first["title"]]
    r = api.post("/web/api/reading/returned", json={"card": "anna", "key": "gone"})
    assert r.status_code == 422
    r = api.post("/web/api/reading/returned/skip-all")
    assert r.json()["skipped"] == len(pending) - 2
    assert api.get("/web/api/reading").json()["pending"] == []


def test_reading_writes_need_csrf(api):  # noqa: F811
    api.headers.pop("X-CSRF-Token")
    assert api.post("/web/api/reading/mark", json={"title": "X"}).status_code == 403
    assert api.post("/web/api/readers", json={"name": "X"}).status_code == 403
    assert api.post("/web/api/status/canary").status_code == 403


# ----------------------------------------------------------------- household


def test_household_add_link_save_unlink_delete(api):  # noqa: F811
    body = api.get("/web/api/readers").json()
    ids = {r["id"]: r for r in body["readers"]}
    assert {"martin", "anna", "mama"} <= set(ids)
    assert ids["mama"]["me"] and ids["mama"]["linked"] and ids["mama"]["deletable"]
    assert not ids["anna"]["deletable"] and ids["anna"]["cards"] == ["anna"]
    assert body["my_reader"] == "mama" and body["can_link"]
    assert [c["name"] for c in body["cards"]] == ["martin", "anna"]
    assert "password" not in str(body).lower()

    assert api.post("/web/api/readers", json={"name": "  "}).status_code == 422
    r = api.post("/web/api/readers", json={"name": "Laura", "cards": ["anna", "nope"]})
    assert r.status_code == 200 and r.json()["created"] == "laura"
    laura = next(x for x in r.json()["readers"] if x["id"] == "laura")
    assert laura["cards"] == ["anna"] and laura["branches"] == ids["anna"]["branches"]

    r = api.post("/web/api/readers/laura/me")
    found = {x["id"]: x for x in r.json()["readers"]}
    assert found["laura"]["me"] and not found["mama"]["linked"]
    r = api.post("/web/api/readers/laura", json={"name": "Laura K.", "cards": ["martin", "anna"]})
    found = {x["id"]: x for x in r.json()["readers"]}
    assert found["laura"]["name"] == "Laura K." and found["laura"]["cards"] == ["martin", "anna"]
    r = api.post("/web/api/readers/laura/unlink")
    assert not next(x for x in r.json()["readers"] if x["id"] == "laura")["linked"]
    assert api.post("/web/api/readers/anna/delete").status_code == 422  # a card's own reader
    r = api.post("/web/api/readers/laura/delete")
    assert "laura" not in {x["id"] for x in r.json()["readers"]}
    assert api.post("/web/api/readers/nobody/delete").status_code == 404


def test_household_on_the_home_network_cannot_link(tmp_path):
    with lan_client(lan_app(tmp_path)) as client:
        client.get("/web/")
        token = client.get("/web/api/session").json()["csrf_token"]
        client.headers["X-CSRF-Token"] = token
        body = client.get("/web/api/readers").json()
        assert not body["can_link"] and body["my_reader"] == ""
        assert client.post("/web/api/readers/anna/me").status_code == 422


# --------------------------------------------------------------------- cards


def test_cards_show_counters_and_switches_never_credentials(api):  # noqa: F811
    body = api.get("/web/api/cards").json()
    cards = {c["name"]: c for c in body["cards"]}
    assert set(cards) == {"martin", "anna"}
    assert cards["martin"]["allow_renew"] and not cards["anna"]["allow_renew"]
    assert cards["martin"]["loans"] == 5 and cards["martin"]["summary"]
    assert body["max_orders"] >= 0 and body["orders_today"] == 0
    settings = api.app.state.service.settings
    # compare whole values: the test card numbers ("111") also occur inside timestamps
    values = set(_strings(body))
    for cfg in settings.account_configs.values():
        assert cfg.card_number not in values
        assert not any(cfg.password.get_secret_value() in v for v in values)


def _strings(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)
    else:
        yield str(value)


def test_refresh_one_card_is_a_job(api, monkeypatch):  # noqa: F811
    from gateway import service as service_module

    monkeypatch.setattr(service_module, "MIN_REFRESH_SECONDS", 0)
    api.get("/web/api/cards")
    calls = api.fakes["anna"].calls["account"], api.fakes["martin"].calls["account"]
    r = api.post("/web/api/cards/anna/refresh", json={"origin": "/app/cards"})
    assert r.status_code == 202
    job = r.json()
    assert job["kind"] == "refresh_loans" and job["key"] == "loans:anna" and job["total"] == 1
    done = _wait(api, job["id"])
    assert done["state"] == "done" and set(done["result"]) == {"returned", "new", "errors"}
    assert api.fakes["anna"].calls["account"] == calls[0] + 1
    assert api.fakes["martin"].calls["account"] == calls[1]  # only that card
    assert api.post("/web/api/cards/nobody/refresh").status_code == 404


# ----------------------------------------------------------------- libraries


def test_libraries_with_hours_distance_and_mine(tmp_path):
    with web_client(tmp_path, home_coords="52.52186,13.41322", preferred_branches="Pankow") as c:
        login(c)
        body = c.get("/web/api/libraries").json()
        rows = body["libraries"]
        assert len(rows) > 50 and body["home"] == [52.52186, 13.41322]
        kms = [r["km"] for r in rows if r["km"] is not None]
        assert kms == sorted(kms) and rows[0]["distance"]
        agb = next(r for r in rows if r["short"] == "AGB")
        assert len(agb["week"]) == 7 and sum(d["today"] for d in agb["week"]) == 1
        assert agb["state"] and agb["status"] and agb["known"]
        mine = [r["short"] for r in rows if r["fav"]]
        assert "Janusz-Korczak" in " ".join(mine) and "Kladow" not in " ".join(mine)
        assert 0 <= body["weekday"] <= 6 and body["reader"]


# -------------------------------------------------------------------- status


def test_status_numbers_and_the_canary_job(api):  # noqa: F811
    body = api.get("/web/api/status").json()
    assert body["tone"] in ("ok", "warn", "bad") and body["headline"]
    assert body["budget"] == 50 and body["remaining"] <= 50 and len(body["days"]) == 14
    assert body["build"]["label"] and body["uptime"] and body["canary"] is None
    assert {c["name"] for c in body["cards_cached"]} == {"martin", "anna"}

    r = api.post("/web/api/status/canary")
    assert r.status_code == 202 and r.json()["kind"] == "canary"
    assert r.json()["icon"] == "activity"
    done = _wait(api, r.json()["id"])
    assert done["state"] in ("done", "failed")
    assert set(done["result"]) == {"ok", "skipped", "error", "at"}
    body = api.get("/web/api/status").json()
    assert body["canary"] is not None and body["canary_job"]["id"] == r.json()["id"]


def test_new_routes_are_in_the_spa_schema(api):  # noqa: F811
    paths = api.get("/web/api/openapi.json").json()["paths"]
    for path in ("/reading", "/readers", "/cards", "/libraries", "/status", "/status/canary"):
        assert "/web/api" + path in paths
