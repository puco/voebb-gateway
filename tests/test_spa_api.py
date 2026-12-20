"""The SPA's JSON API at /web/api (docs/SPA_API.md): session auth + CSRF header, jobs,
the event stream, loans / visit through the stale-while-revalidate path, renew."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from gateway.jobs import Job
from voebb import RenewResult

from .test_web import AGB, KIJUBI, _site_items, login, web_client


@pytest.fixture
def api(tmp_path):
    with web_client(tmp_path) as client:
        login(client)
        token = client.get("/web/api/session").json()["csrf_token"]
        client.headers["X-CSRF-Token"] = token
        yield client


def _wait(client, job_id: str) -> dict:
    for _ in range(300):
        job = client.get(f"/web/api/jobs/{job_id}").json()
        if job["state"] not in ("queued", "running"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


# ------------------------------------------------------------- auth, session


def test_needs_the_web_login_and_answers_401_json(tmp_path):
    with web_client(tmp_path) as client:
        r = client.get("/web/api/session")
        assert r.status_code == 401 and r.json()["detail"] == "login required"
        assert client.get("/web/api/loans").status_code == 401
        assert client.get("/api/v1/status").status_code == 401  # bearer API unaffected


def test_session_has_user_household_csrf_and_switches(api):
    s = api.get("/web/api/session").json()
    assert s["user"]["name"] == "Mama" and not s["user"]["anonymous"]
    assert [c["name"] for c in s["cards"]] == ["martin", "anna"]
    allow = {c["name"]: c["allow_renew"] for c in s["cards"]}
    assert allow == {"martin": True, "anna": False}
    assert s["features"]["allow_renew"] is True
    assert {r["id"] for r in s["readers"]} >= {"martin", "anna"}
    assert s["csrf_token"] and s["language"] == "en" and "de" in s["languages"]


def test_writes_need_the_csrf_header(api):
    token = api.headers.pop("X-CSRF-Token")
    assert api.post("/web/api/loans/refresh").status_code == 403
    r = api.post("/web/api/loans/refresh", headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403
    r = api.post("/web/api/loans/refresh", headers={"X-CSRF-Token": token})
    assert r.status_code == 202


# ---------------------------------------------------------------------- loans


def test_loans_of_every_card_then_stale_while_revalidate(api):
    body = api.get("/web/api/loans").json()
    assert [c["name"] for c in body["cards"]] == ["martin", "anna"]
    assert all(c["source"] == "live" and not c["refreshing"] for c in body["cards"])
    assert len(body["loans"]) == 10 and {x["card"] for x in body["loans"]} == {"martin", "anna"}
    loan = body["loans"][0]
    assert loan["due_date"] and loan["barcode"] and loan["key"] == loan["barcode"]
    assert loan["due_group"] in ("overdue", "week", "later")
    renewable = {x["card"]: x["renewable"] for x in body["loans"] if not x["renewal_blocked"]}
    assert renewable.get("anna") is not True  # renewing is off for anna's card
    dues = [x["due_date"] for x in body["loans"]]
    assert dues == sorted(dues)
    assert body["counts"].keys() == {"overdue", "week", "bag"}

    store = api.app.state.service.store
    api.portal.call(store.cache_expire, "account:anna")
    calls = api.fakes["anna"].calls["account"]
    stale = api.get("/web/api/loans").json()
    anna = next(c for c in stale["cards"] if c["name"] == "anna")
    assert anna["source"] == "stale" and anna["refreshing"]  # answered from the cache
    for _ in range(100):
        cards = {c["name"]: c for c in api.get("/web/api/loans").json()["cards"]}
        if cards["anna"]["source"] == "cache":
            break
        time.sleep(0.02)
    assert cards["anna"]["source"] == "cache"  # refreshed behind the scenes, once
    assert api.fakes["anna"].calls["account"] == calls + 1


def test_loans_refresh_is_a_job_shared_with_the_web_page(api, monkeypatch):
    from gateway import service as service_module

    monkeypatch.setattr(service_module, "MIN_REFRESH_SECONDS", 0)
    api.get("/web/api/loans")
    r = api.post("/web/api/loans/refresh", json={"origin": "/app/loans"})
    assert r.status_code == 202
    job = r.json()
    assert job["kind"] == "refresh_loans" and job["icon"] == "rotate-cw"
    assert job["total"] == 2 and job["origin"] == "/app/loans"
    done = _wait(api, job["id"])
    assert done["state"] == "done" and done["done"] == 2
    assert set(done["result"]) == {"returned", "new", "errors"}
    # the web page's status endpoint sees the same job
    assert api.get("/web/loans/refresh").json()["id"] == job["id"]


# ----------------------------------------------------------------------- jobs


def test_jobs_list_get_and_cancel_only_queued(api):
    runner = api.app.state.jobs
    gate = asyncio.Event()

    async def blocked(job: Job) -> None:
        await gate.wait()

    async def submit(kind: str) -> Job:
        return await runner.submit(kind, blocked)

    running = api.portal.call(submit, "check_wishes")
    queued = api.portal.call(submit, "renew")
    for _ in range(100):
        if api.get(f"/web/api/jobs/{running.id}").json()["state"] == "running":
            break
        time.sleep(0.01)
    active = api.get("/web/api/jobs", params={"active": 1}).json()["jobs"]
    assert [j["id"] for j in active] == [running.id, queued.id]
    assert api.post(f"/web/api/jobs/{running.id}/cancel").status_code == 409
    r = api.post(f"/web/api/jobs/{queued.id}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    assert api.get("/web/api/jobs/nope").status_code == 404
    assert api.post("/web/api/jobs/nope/cancel").status_code == 404
    api.portal.call(gate.set)
    assert _wait(api, running.id)["state"] == "done"
    assert api.get("/web/api/jobs", params={"active": 1}).json()["jobs"] == []
    kinds = [j["kind"] for j in api.get("/web/api/jobs").json()["jobs"]]
    assert kinds == ["renew", "check_wishes"]  # newest first


# ---------------------------------------------------------------------- renew


def test_renew_is_a_job_with_the_safety_switches(api):
    fake = api.fakes["martin"]
    asked: list[tuple] = []

    async def renew(barcodes=None, *, check_only=False):
        fake._hit("renew")
        asked.append((tuple(barcodes or ()), check_only))
        return [RenewResult(b, f"Titel {b}", None, not check_only, "ok") for b in barcodes or ()]

    fake.renew = renew
    r = api.post("/web/api/renew", json={"card": "martin", "barcodes": ["B2", "B1"]})
    assert r.status_code == 202
    job = _wait(api, r.json()["id"])
    assert job["kind"] == "renew" and job["icon"] == "refresh-ccw"
    assert job["args"]["dry_run"] is True and job["result"]["renewed"] == 0
    assert asked == [(("B1", "B2"), True)]  # dry run: only asks VÖBB

    r = api.post("/web/api/renew", json={"card": "martin", "barcodes": ["B1"], "dry_run": False})
    job = _wait(api, r.json()["id"])
    assert job["state"] == "done" and job["result"]["renewed"] == 1
    assert asked[-1] == (("B1",), False) and len(asked) == 2  # once, never retried

    r = api.post("/web/api/renew", json={"card": "anna", "barcodes": ["X"], "dry_run": False})
    assert r.status_code == 403 and r.json()["error"] == "not_allowed"  # VOEBB_ALLOW_RENEW
    assert api.post("/web/api/renew", json={"card": "martin", "barcodes": []}).status_code == 422
    assert api.post("/web/api/renew", json={"card": "nobody"}).status_code == 404


def test_a_failed_renewal_is_a_failed_job_not_a_retry(api):
    fake = api.fakes["martin"]
    tries = []

    async def renew(barcodes=None, *, check_only=False):
        tries.append(1)
        raise RuntimeError("connection reset")

    fake.renew = renew
    r = api.post("/web/api/renew", json={"card": "martin", "barcodes": ["B1"], "dry_run": False})
    job = _wait(api, r.json()["id"])
    assert job["state"] == "failed" and "connection reset" in job["error"] and len(tries) == 1


# ---------------------------------------------------------------------- visit


def test_visit_view_model_matches_the_page(api):
    _site_items(api)
    for item_id, who in (("AK2", "anna"), ("AK1", "martin"), ("AK3", "anna")):
        api.portal.call(api.app.state.service.wishlist_add, item_id, who)
    for item_id in ("AK1", "AK2", "AK3"):
        api.portal.call(api.app.state.service.item, item_id)
    body = api.get("/web/api/visit", params={"branch": KIJUBI}).json()
    assert body["site"] == "AGB / KiJuBi"
    find = body["find"]
    assert [w["item_id"] for w in find["shelf"]] == ["AK1", "AK2"]  # by shelf mark
    assert find["shelf"][0]["copies"][0]["shelf_mark"] == "Kaf 2"
    assert [w["item_id"] for w in find["magazin"]] == ["AK3"]
    ret = body["return"]
    assert set(ret) >= {"loans", "kept", "extra", "bag", "packed", "total", "percent"}
    assert body["pickup"]["waiting_reservations"] >= 0
    page = api.get("/web/trip", params={"branch": AGB, "tab": "find"}).text
    assert "Kaf 2" in page and "Titel AK3" in page  # the page uses the same model

    choose = api.get("/web/api/visit").json()
    assert choose["branch"] == "" and choose["return"] is None
    assert all({"site", "branch", "loans", "overdue", "shelf"} <= set(s) for s in choose["sites"])


def test_visit_lists_the_bag(api):
    loans = api.get("/web/api/loans").json()["loans"]
    first = loans[0]
    branch = first["library"]
    token = api.headers["X-CSRF-Token"]
    api.post("/web/trip/bag", data={"csrf": token, "branch": branch, "key": first["key"]})
    body = api.get("/web/api/visit", params={"branch": branch}).json()
    same = sum(x["key"] == first["key"] for x in loans)  # both fake cards share barcodes
    assert body["return"]["bag"] == [first["key"]] and body["return"]["packed"] == same
    packed = next(x for x in body["return"]["loans"] if x["key"] == first["key"])
    assert packed["in_bag"] == branch
    assert api.get("/web/api/loans").json()["counts"]["bag"] == same


def test_bag_and_stays_home_as_json(api):
    loans = api.get("/web/api/loans").json()["loans"]
    a = loans[0]
    b = next(x for x in loans if x["key"] != a["key"])  # the fake cards share barcodes
    branch = a["library"]
    r = api.post("/web/api/visit/bag", json={"branch": branch, "key": a["key"], "put": "in"})
    assert r.status_code == 200 and r.json()["bag"] == [a["key"]] and r.json()["total"] > 0
    # put is idempotent (an offline queue may send it twice), '' toggles
    assert api.post(
        "/web/api/visit/bag", json={"branch": branch, "key": a["key"], "put": "in"}
    ).json()["bag"] == [a["key"]]
    assert api.post("/web/api/visit/bag", json={"branch": branch, "key": b["key"]}).json()[
        "bag"
    ] == [a["key"], b["key"]]
    # staying home takes it out of the bag, and it cannot be packed while it stays
    r = api.post("/web/api/visit/keep", json={"branch": branch, "key": a["key"], "put": "in"})
    assert r.json() == {"keep": [a["key"]], "bag": [b["key"]]}
    assert api.post(
        "/web/api/visit/bag", json={"branch": branch, "key": a["key"], "put": "in"}
    ).json()["bag"] == [b["key"]]
    visit = api.get("/web/api/visit", params={"branch": branch}).json()
    assert [x["key"] for x in visit["return"]["kept"]][:1] == [a["key"]]
    r = api.post("/web/api/visit/keep", json={"branch": branch, "key": a["key"], "put": "out"})
    assert r.json()["keep"] == []
    assert (
        api.post("/web/api/visit/bag", json={"branch": branch, "clear": True}).json()["bag"] == []
    )


def test_bag_needs_csrf(api):
    api.headers.pop("X-CSRF-Token")
    assert api.post("/web/api/visit/bag", json={"branch": AGB, "key": "x"}).status_code == 403


def test_visit_check_is_a_job(api):
    _site_items(api)
    api.portal.call(api.app.state.service.wishlist_add, "AK1", "martin")
    r = api.post("/web/api/visit/check", json={"branch": KIJUBI})
    assert r.status_code == 202
    job = r.json()
    assert job["kind"] == "check_wishes" and job["key"].startswith("wish:")
    assert job["args"]["site"] == "AGB / KiJuBi"
    assert _wait(api, job["id"])["state"] == "done"


# ---------------------------------------------------------------------- events


def _parse(block: bytes) -> dict[str, Any]:
    event: dict[str, Any] = {}
    for line in block.decode().splitlines():
        if line.startswith(":"):
            event["comment"] = line[1:].strip()
            continue
        name, _, value = line.partition(": ")
        event[name] = json.loads(value) if name == "data" else value
    return event


async def _read_events(app, headers: dict[str, str], want: int, after_first=None) -> tuple:
    """Speak ASGI to the app directly (TestClient would wait for the endless stream to
    end): collect ``want`` events, then disconnect like a closed browser tab."""
    events: list[dict[str, Any]] = []
    start: dict[str, Any] = {}
    buf = b""
    enough = asyncio.Event()

    async def receive() -> dict:
        await enough.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        nonlocal buf
        if message["type"] == "http.response.start":
            start.update(message)
            return
        buf += message.get("body", b"")
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            events.append(_parse(block))
            if len(events) == 1 and after_first:
                after_first()
            if len(events) >= want:
                enough.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/web/api/events",
        "raw_path": b"/web/api/events",
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 5000),
        "server": ("testserver", 80),
    }
    await asyncio.wait_for(app(scope, receive, send), 5)
    status = start["status"]
    response_headers = {k.decode(): v.decode() for k, v in start["headers"]}
    return status, response_headers, events


def _cookie(api) -> dict[str, str]:
    return {"cookie": f"voebb_web={api.cookies.get('voebb_web')}", "host": "testserver"}


def test_event_stream_says_hello_then_follows_jobs_and_invalidations(api):
    bus = api.app.state.events

    def publish():
        bus.invalidate(["account:anna"])
        bus.publish("job", {"id": "x", "state": "running"})

    status, headers, events = api.portal.call(_read_events, api.app, _cookie(api), 3, publish)
    assert status == 200 and headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"] == "no-cache" and headers["x-accel-buffering"] == "no"
    hello, inv, job = events
    assert hello["event"] == "hello" and hello["data"]["last_id"] == int(hello["id"])
    assert hello["retry"] == "3000"
    assert inv["event"] == "invalidate" and inv["data"] == {"keys": ["account:anna"]}
    assert job["event"] == "job" and int(job["id"]) == int(inv["id"]) + 1
    assert bus.subscribers == 0  # the closed tab unsubscribed


def test_event_stream_resumes_after_last_event_id_or_resets(api):
    bus = api.app.state.events
    mark = bus.last_id
    bus.invalidate(["wishlist:anna"])
    bus.publish("job", {"id": "y", "state": "done"})
    headers = {**_cookie(api), "last-event-id": str(mark)}
    _, _, events = api.portal.call(_read_events, api.app, headers, 3)
    assert [e["event"] for e in events] == ["hello", "invalidate", "job"]
    assert "id" not in events[0]  # the client keeps its own position
    assert events[1]["data"] == {"keys": ["wishlist:anna"]}

    headers = {**_cookie(api), "last-event-id": "5"}  # from before this process started
    _, _, events = api.portal.call(_read_events, api.app, headers, 2)
    assert [e["event"] for e in events] == ["hello", "reset"]


def test_event_stream_needs_the_login(tmp_path):
    with web_client(tmp_path) as client:
        status, _, _ = client.portal.call(_read_events, client.app, {"host": "testserver"}, 0)
        assert status == 401


# -------------------------------------------------------------------- openapi


def test_openapi_documents_the_spa_routes(api):
    spec = api.get("/web/api/openapi.json").json()
    paths = spec["paths"]
    assert {
        "/web/api/session",
        "/web/api/loans",
        "/web/api/loans/refresh",
        "/web/api/visit",
        "/web/api/renew",
        "/web/api/jobs",
        "/web/api/jobs/{job_id}",
        "/web/api/jobs/{job_id}/cancel",
        "/web/api/events",
    } <= set(paths)
    assert not any(p.startswith("/api/v1") for p in paths)
    schemas = spec["components"]["schemas"]
    assert {"LoansOut", "LoanOut", "JobOut", "SessionOut", "VisitOut"} <= set(schemas)
    assert "return" in schemas["VisitOut"]["properties"]
    assert schemas["JobOut"]["properties"]["state"]["enum"] == [
        "queued",
        "running",
        "done",
        "failed",
        "cancelled",
    ]
    assert "/web/api/loans" in api.app.openapi()["paths"]  # in the main schema too


# ----------------------------------------------- wishlist, search, item, series, games


def test_wishlist_add_list_check_remove(api):
    _site_items(api)
    r = api.post("/web/api/wishlist", json={"item_id": "AK1", "reader": "anna", "title": "Titel"})
    assert r.json() == {"added": 1, "skipped": 0, "capped": 0}
    assert (
        api.post("/web/api/wishlist", json={"item_id": "AK1", "reader": "anna"}).json()["skipped"]
        == 1
    )
    body = api.get("/web/api/wishlist").json()
    row = body["rows"][0]
    assert row["item_id"] == "AK1" and row["reader"] == "anna" and row["status"] == "unchecked"
    assert body["never_checked"] == 1 and body["job"] is None
    job = api.post("/web/api/wishlist/check", json={"reader": "anna"}).json()
    assert job["kind"] == "check_wishes" and _wait(api, job["id"])["state"] == "done"
    row = api.get("/web/api/wishlist").json()["rows"][0]
    assert row["checked_at"] and row["status"] == "nothere"  # on a shelf, not at anna's libraries
    assert api.post(
        "/web/api/wishlist/remove", json={"item_id": "AK1", "reader": "anna"}
    ).json() == {"removed": True}
    assert api.get("/web/api/wishlist").json()["rows"] == []


def test_wishlist_writes_need_csrf(api):
    api.headers.pop("X-CSRF-Token")
    assert api.post("/web/api/wishlist", json={"item_id": "AK1"}).status_code == 403


def test_search_marks_wishes(api):
    first = api.get("/web/api/search", params={"q": "Kafka"}).json()
    assert first["q"] == "Kafka" and first["results"]
    hit = first["results"][0]
    api.post("/web/api/wishlist", json={"item_id": hit["item_id"], "reader": "martin"})
    again = api.get("/web/api/search", params={"q": "Kafka"}).json()["results"][0]
    assert again["wished_by"] == ["martin"]
    assert api.get("/web/api/search", params={"q": "K"}).json()["results"] == []


def test_item_with_copies_and_wishes(api):
    _site_items(api)
    api.post("/web/api/wishlist", json={"item_id": "AK1", "reader": "anna"})
    body = api.get("/web/api/item/AK1").json()
    assert body["title"] == "Titel AK1" and body["wished_by"] == ["anna"]
    assert body["copies"][0]["shelf_mark"] == "Kaf 2" and body["copies"][0]["kind"] == "ok"


def test_series_spends_no_voebb_requests_and_can_be_followed(api):
    body = api.get("/web/api/series", params={"name": "Beispielreihe"}).json()
    assert body["series"] and body["follow"] is None and isinstance(body["volumes"], list)
    assert not any(f.calls.get("search") for f in api.fakes.values())
    r = api.post("/web/api/series/follow", json={"series": "Beispielreihe", "in_order": True})
    follow = r.json()
    assert follow["in_order"] is True and follow["series_key"]
    assert api.get("/web/api/series", params={"name": "Beispielreihe"}).json()["follow"]["in_order"]
    listed = api.get("/web/api/series/followed").json()
    assert [s["follow"]["series_key"] for s in listed["series"]] == [follow["series_key"]]
    r = api.post("/web/api/series/unfollow", json={"key": follow["series_key"]})
    assert r.json() == {"removed": True}


def test_games_index_is_empty_without_a_scan(api):
    assert api.get("/web/api/games/index").json()["games"] == []
    assert api.get("/web/api/games/watch").json()["games"] == []


def test_not_on_shelf_reads_the_item_again(api):
    _site_items(api)
    before = api.fakes["martin"].calls.get("item", 0)
    r = api.post("/web/api/visit/not-on-shelf", json={"item_id": "AK1", "branch": AGB})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["item_id"] == "AK1" and body["copies"][0]["not_on_shelf"] is True
    assert api.fakes["martin"].calls.get("item", 0) == before + 1


def test_return_check_is_a_job(api):
    branch = api.get("/web/api/loans").json()["loans"][0]["library"]
    job = api.post("/web/api/visit/return-check", json={"branch": branch}).json()
    assert job["kind"] == "return_check" and job["icon"] == "package-check"
    _wait(api, job["id"])
    body = api.get("/web/api/visit/return-check", params={"branch": branch}).json()
    assert body["job"]["id"] == job["id"] and body["result"]["branch"] == branch


def test_shelf_misses_are_the_chosen_readers(api):
    _site_items(api)
    api.post("/web/api/wishlist", json={"item_id": "AK1", "reader": "anna"})
    api.portal.call(api.app.state.service.item, "AK1")
    api.post(
        "/web/api/visit/not-on-shelf", json={"item_id": "AK1", "branch": AGB, "reader": "anna"}
    )

    def miss(reader: str) -> bool:
        body = api.get("/web/api/visit", params={"branch": AGB, "reader": reader}).json()
        rows = [w for k in ("shelf", "magazin", "lent") for w in body["find"][k]]
        return next(w for w in rows if w["item_id"] == "AK1")["not_on_shelf"]

    assert miss("anna") is True and miss("martin") is False
