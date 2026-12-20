"""SPA API of the visit area (gateway.spa_api_visit): library info and the rest of the
visit page, "Renew all" of what stays home, the Magazin order (dry run first, hard rule 9)
and the games index, live search and rescan."""

from __future__ import annotations

import pytest

from gateway.service import ActionNotAllowed
from voebb import Account, AccountSummary, RenewResult

from .test_spa_api import _wait
from .test_web import AGB, KIJUBI, _order_fake, _site_items, login, web_client


@pytest.fixture
def api(tmp_path):
    with web_client(tmp_path) as client:
        login(client)
        client.headers["X-CSRF-Token"] = client.get("/web/api/session").json()["csrf_token"]
        yield client


def _only_martin(api) -> None:
    """anna borrows nothing (the fake cards share barcodes, so keys would collide)."""

    async def nothing():
        return Account(summary=AccountSummary(), loans=())

    api.fakes["anna"].account = nothing


# ---------------------------------------------------------------------- visit


def test_sites_carry_hours_service_desk_and_counts(api):
    body = api.get("/web/api/visit/sites").json()
    assert body["fee"] == 1.0 and body["sites"]
    site = body["sites"][0]
    assert {"title", "open_state", "today", "desk", "service", "fav", "loans", "shelf"} <= set(site)
    assert api.get("/web/api/visit").json()["sites"][0]["branch"] == site["branch"]  # same order


def test_more_lists_other_libraries_choices_and_notes(api):
    loans = api.get("/web/api/loans").json()["loans"]
    branch = loans[0]["library"]
    elsewhere = [x for x in loans if x["library"] != branch]
    body = api.get("/web/api/visit/more", params={"branch": branch}).json()
    assert body["library"]["branch"] == branch
    assert len(body["other"]) == len(elsewhere)  # all of them, packed or not
    assert any(c["branch"] == branch for c in body["choices"])
    assert body["renew_pending"] == 0 and body["orders"] == []
    assert all(body["short_names"][x["library"]] for x in loans)


def test_renew_all_is_a_job_and_writes_the_trip_state(api):
    _only_martin(api)
    fake = api.fakes["martin"]
    asked: list[tuple] = []

    async def renew(barcodes=None, *, check_only=False):
        fake._hit("renew")
        asked.append((tuple(barcodes or ()), check_only))
        return [RenewResult(b, f"T {b}", None, b == barcodes[0], "nope") for b in barcodes or ()]

    fake.renew = renew
    loans = api.get("/web/api/loans").json()["loans"]
    branch = loans[0]["library"]
    here = [x for x in loans if x["library"] == branch and x["barcode"]][:2]
    assert len(here) == 2
    r = api.post("/web/api/visit/renew", json={"branch": branch})
    assert r.status_code == 409  # nothing stays home yet
    for loan in here:
        api.post("/web/api/visit/keep", json={"branch": branch, "key": loan["key"], "put": "in"})
    assert api.get("/web/api/visit/more", params={"branch": branch}).json()["renew_pending"] == 2
    r = api.post("/web/api/visit/renew", json={"branch": branch})
    assert r.status_code == 202 and r.json()["kind"] == "renew"
    job = _wait(api, r.json()["id"])
    assert job["state"] == "done" and job["result"]["renewed"] == 1, job
    assert len(asked) == 1 and asked[0][1] is False  # one real renewal per card, once
    ret = api.get("/web/api/visit", params={"branch": branch}).json()["return"]
    ok = asked[0][0][0]
    kept = [x["barcode"] for x in ret["kept"]]
    assert kept == [ok]  # the refused one goes back to the ones to pack
    failed = next(k for k, v in ret["renew_results"].items() if not v["ok"])
    assert ret["renew_results"][failed]["message"] == "nope"
    assert api.post("/web/api/visit/renew", json={"branch": branch}).status_code == 409


def test_renew_all_respects_the_renew_switch(api):
    _only_martin(api)
    api.app.state.service.settings.allow_renew = False
    calls = api.fakes["martin"].calls.get("renew", 0)
    loan = api.get("/web/api/loans").json()["loans"][0]
    branch = loan["library"]
    api.post("/web/api/visit/keep", json={"branch": branch, "key": loan["key"], "put": "in"})
    job = _wait(api, api.post("/web/api/visit/renew", json={"branch": branch}).json()["id"])
    assert job["result"]["renewed"] == 0
    assert api.fakes["martin"].calls.get("renew", 0) == calls  # nothing reached VÖBB
    ret = api.get("/web/api/visit", params={"branch": branch}).json()["return"]
    assert ret["kept"] == [] and "switched off" in ret["renew_results"][loan["key"]]["message"]


# ---------------------------------------------------------------------- order


def _magazin_wish(api) -> list:
    _site_items(api)
    calls = _order_fake(api, "anna")
    service = api.app.state.service
    api.portal.call(service.wishlist_add, "AK3", "anna")
    api.portal.call(service.item, "AK3")  # the item page cached, as after a check
    return calls


def test_order_preview_is_a_dry_run_from_the_cache(api):
    calls = _magazin_wish(api)
    items = api.fakes["martin"].calls.get("item", 0)
    r = api.get("/web/api/order", params={"item_id": "AK3", "account": "anna", "branch": KIJUBI})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["dry_run"] is True and plan["pickup"] == AGB and plan["expected_fee"] == 0
    assert plan["copy"]["location"] == "Magazin" and plan["copy"]["shelf_mark"] == "M 5"
    assert plan["account"] == "anna" and plan["allowed"] is False  # VOEBB_ALLOW_ORDER off
    assert plan["max_orders"] >= 1 and {c["name"] for c in plan["cards"]} == {"martin", "anna"}
    assert calls == [] and api.fakes["martin"].calls.get("item", 0) == items  # 0 requests
    r = api.get("/web/api/order", params={"item_id": "AK1", "account": "anna"})
    assert r.status_code == 409  # no Magazin copy: the reason, not a plan


def test_order_needs_dry_run_false_and_the_opt_in(api):
    calls = _magazin_wish(api)
    body = {"item_id": "AK3", "account": "anna", "branch": AGB}
    assert api.post("/web/api/order", json=body).status_code == 422  # dry run by default
    r = api.post("/web/api/order", json={**body, "dry_run": False})
    assert r.status_code == 403 and "VOEBB_ALLOW_ORDER" in r.json()["detail"]
    assert calls == []
    api.headers.pop("X-CSRF-Token")
    api.app.state.service.settings.allow_order = True
    assert api.post("/web/api/order", json={**body, "dry_run": False}).status_code == 403
    assert calls == []


def test_order_is_a_job_sent_once(api):
    calls = _magazin_wish(api)
    api.app.state.service.settings.allow_order = True
    body = {"item_id": "AK3", "account": "anna", "branch": AGB, "dry_run": False}
    r = api.post("/web/api/order", json=body)
    assert r.status_code == 202 and r.json()["kind"] == "order" and r.json()["icon"] == "package"
    job = _wait(api, r.json()["id"])
    assert job["state"] == "done" and job["result"]["verified"] is True
    assert "Ordered: Titel AK3" in job["result"]["text"]
    assert calls == [("AK3", AGB, True)]  # the final step, once
    more = api.get("/web/api/visit/more", params={"branch": KIJUBI}).json()
    assert [o["item_id"] for o in more["orders"]] == ["AK3"] and more["orders"][0]["magazin"]
    plan = api.get("/web/api/order", params={"item_id": "AK3", "account": "anna"}).json()
    assert plan["orders_today"] == 1
    assert [(o["account"], o["state"]) for o in plan["ordered_today"]] == [("anna", "ordered")]
    assert (
        api.get("/web/api/order", params={"item_id": "AK9", "account": "anna"})
        .json()
        .get("ordered_today", [])
        == []
    )
    again = _wait(api, api.post("/web/api/order", json=body).json()["id"])
    assert again["state"] == "failed" and calls == [("AK3", AGB, True)]  # no repeat that day


# ---------------------------------------------------------------------- games


def test_games_index_live_and_rescan(api):
    body = api.get("/web/api/games/index").json()
    assert body["games"] == [] and body["branches"] == [] and body["n_games"] == 0
    assert [p["code"] for p in body["platforms"]] == list(
        api.app.state.service.settings.game_platforms
    )
    assert api.get("/web/api/games/live", params={"q": "x"}).status_code == 422
    games = api.app.state.games
    scanned: list[str] = []

    async def refresh(branch: str = ""):
        scanned.append(branch)
        if len(scanned) > 1:
            raise ActionNotAllowed(f"{branch} was already scanned today")
        return {"branch": "ZLB: Kinder- und Jugendbibliothek", "games": 7, "removed": 0}

    games.refresh = refresh
    r = api.post("/web/api/games/refresh", json={"branch": "KiJuBi"})
    assert r.status_code == 202 and r.json()["kind"] == "scan_games"
    job = _wait(api, r.json()["id"])
    assert (
        job["state"] == "done"
        and job["result"]["text"] == "Kinder- und Jugendbibliothek: 7 games found."
    )
    job = _wait(api, api.post("/web/api/games/refresh", json={"branch": "KiJuBi"}).json()["id"])
    assert job["state"] == "failed" and job["error"].startswith("Not rescanned: KiJuBi was already")
    assert scanned == ["KiJuBi", "KiJuBi"]


def test_openapi_has_the_area_routes(api):
    paths = api.get("/web/api/openapi.json").json()["paths"]
    for path in (
        "/web/api/visit/more",
        "/web/api/visit/renew",
        "/web/api/order",
        "/web/api/games/index",
    ):
        assert path in paths
