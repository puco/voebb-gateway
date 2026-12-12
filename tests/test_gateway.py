"""Gateway: caching semantics, REST + auth, and the MCP endpoint over HTTP."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from gateway.app import build_service, create_app
from gateway.config import Settings
from voebb import (
    Account,
    BudgetExhausted,
    Copy,
    ItemDetail,
    NotSupportedYet,
    ParseError,
    Throttle,
)
from voebb.parsers import parse_account_summary, parse_loans, parse_search_results

from .conftest import soup

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeClient:
    """Stands in for VoebbClient; counts 'live' calls."""

    def __init__(self, throttle: Throttle) -> None:
        self.throttle = throttle
        self.calls: dict[str, int] = {}
        self.fail_with: Exception | None = None

    def _hit(self, name: str) -> None:
        if self.fail_with:
            raise self.fail_with
        self.calls[name] = self.calls.get(name, 0) + 1

    async def account(self) -> Account:
        self._hit("account")
        return Account(
            summary=parse_account_summary(soup("account_with_loans.html")),
            loans=tuple(parse_loans(soup("loans.html"))),
        )

    async def search(self, query, formats=None, limit=20):
        self._hit("search")
        return parse_search_results(soup("search.html"))[:limit]

    async def get_item(self, item_id: str) -> ItemDetail:
        self._hit("item")
        return ItemDetail(
            item_id=item_id,
            title="Die Verwandlung",
            copies=(
                Copy(branch="Pankow: Janusz-Korczak-Bibliothek", available=True),
                Copy(
                    branch="Mitte: Philipp-Schaeffer-Bibliothek",
                    available=False,
                    due_date=date.today() + timedelta(days=9),
                ),
            ),
        )

    async def reservations(self):
        self._hit("reservations")
        raise NotSupportedYet("reading reservations is not implemented yet (ROADMAP M4)")

    async def order(self, item_id, pickup_branch, *, confirm=False):
        self._hit("order")
        raise NotSupportedYet("placing orders is not implemented yet (ROADMAP M4)")

    async def renew(self, barcodes=None, *, check_only=False):
        self._hit("renew")
        return []

    async def logout_if_idle(self, max_idle=None) -> bool:
        return False

    async def aclose(self) -> None:
        pass


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        api_token=TOKEN,
        card_number="123",
        password="pw",
        data_dir=tmp_path,
        poller_enabled=False,
        preferred_branches=["Janusz-Korczak"],
    )


@pytest.fixture
def fake(settings) -> FakeClient:
    return FakeClient(Throttle(daily_budget=50, state_file=settings.throttle_state_path))


@pytest.fixture
def service(settings, fake):
    return build_service(settings, client=fake)  # type: ignore[arg-type]


@pytest.fixture
def http(settings, service):
    with TestClient(create_app(settings, service=service)) as client:
        yield client


# ------------------------------------------------------------------- service


async def test_cache_hit_avoids_live_request(service, fake):
    await service.store.open()
    try:
        first = await service.account()
        second = await service.account()
        assert first.source == "live" and second.source == "cache"
        assert fake.calls["account"] == 1
    finally:
        await service.store.close()


async def test_forced_refresh_right_after_fetch_is_ignored(service, fake):
    await service.store.open()
    try:
        await service.account()
        again = await service.account(refresh=True)
        assert again.source == "cache"
        assert fake.calls["account"] == 1
    finally:
        await service.store.close()


async def test_stale_cache_served_when_budget_exhausted(service, fake):
    await service.store.open()
    try:
        await service.account()
        await service.store.cache_expire("account:default")
        fake.fail_with = BudgetExhausted("daily budget used up")
        result = await service.account()
        assert result.source == "stale"
        assert "budget" in (result.warning or "")
    finally:
        await service.store.close()


async def test_wishlist_becomes_available_is_detected(service, fake):
    await service.store.open()
    try:
        entry = await service.wishlist_add("AK1", title="Die Verwandlung", branches=["Pankow"])
        after = await service.wishlist_check(entry)
        assert after and after.available is True
        assert after.available_branches == ["Pankow: Janusz-Korczak-Bibliothek"]
        events = await service.store.recent_events()
        assert events[0]["kind"] == "wishlist_available"
    finally:
        await service.store.close()


# ---------------------------------------------------------------------- REST


def test_healthz_is_open(http):
    assert http.get("/healthz").json()["ok"] is True


@pytest.mark.parametrize("path", ["/api/v1/status", "/api/v1/account", "/mcp", "/docs"])
def test_everything_else_needs_the_token(http, path):
    assert http.get(path).status_code == 401
    assert http.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_account_endpoint_shape_for_home_assistant(http):
    body = http.get("/api/v1/account", headers=AUTH).json()
    assert body["loans_count"] == 5
    assert body["next_due"] == "2026-10-14"
    assert body["summary"]["pickup_code"] == "12 Mu"
    assert "checkbox" not in body["loans"][0]


def test_search_rejects_unknown_format(http):
    r = http.get("/api/v1/search", params={"q": "kafka", "formats": "laserdisc"}, headers=AUTH)
    assert r.status_code == 422


def test_budget_exhausted_maps_to_503(http, fake):
    fake.fail_with = BudgetExhausted("daily budget used up")
    r = http.get("/api/v1/search", params={"q": "kafka"}, headers=AUTH)
    assert r.status_code == 503
    assert r.json()["error"] == "traffic_limited"


def test_wishlist_roundtrip(http):
    assert (
        http.post(
            "/api/v1/wishlist", json={"item_id": "AK1", "title": "X"}, headers=AUTH
        ).status_code
        == 201
    )
    assert http.get("/api/v1/wishlist", headers=AUTH).json()["count"] == 1
    assert http.delete("/api/v1/wishlist/AK1", headers=AUTH).status_code == 200


# ----------------------------------------------------------------------- MCP


def _rpc(http: TestClient, method: str, params: dict | None = None, id_: int = 1) -> dict:
    r = http.post(
        "/mcp",
        headers={
            **AUTH,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        content=json.dumps({"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}),
    )
    assert r.status_code == 200, r.text
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        data = [line[5:].strip() for line in r.text.splitlines() if line.startswith("data:")]
        return json.loads(data[-1])
    return r.json()


def test_mcp_initialize_list_and_call(http):
    init = _rpc(
        http,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    )
    assert init["result"]["serverInfo"]["name"] == "voebb"
    assert "voebb.de" in init["result"]["instructions"]

    tools = {t["name"]: t for t in _rpc(http, "tools/list", id_=2)["result"]["tools"]}
    assert {
        "search_catalog",
        "get_item",
        "get_account",
        "renew_loans",
        "wishlist_add",
        "gateway_status",
        "list_games",
        "refresh_games",
    } <= set(tools)
    assert tools["renew_loans"]["annotations"]["destructiveHint"] is True
    assert tools["get_account"]["annotations"]["readOnlyHint"] is True

    result = _rpc(http, "tools/call", {"name": "get_account", "arguments": {}}, id_=3)["result"]
    assert result.get("isError") is not True
    payload = result["structuredContent"]
    assert len(payload["loans"]) == 5
    assert "as of" in payload["as_of"]


def test_mcp_rejects_foreign_host_header(http):
    r = http.post(
        "/mcp",
        headers={
            **AUTH,
            "Host": "evil.example.com",
            "Accept": "application/json, text/event-stream",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert r.status_code == 421


# ------------------------------------------------------------ pickup & orders


def test_pickup_plan_endpoint(http):
    body = http.get("/api/v1/items/AK1/pickup", headers=AUTH).json()
    first = body["options"][0]
    assert first["kind"] == "walk_in" and "Janusz-Korczak" in first["pickup_branch"]
    assert first["fee"] == 0


def test_order_dry_run_estimates_fee_without_ordering(http, fake):
    r = http.post("/api/v1/orders", json={"item_id": "AK1"}, headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dry_run"] is True and body["expected_fee"] == 1.0  # hold at preferred branch
    assert "not implemented" in body["note"]
    assert fake.calls.get("order") == 1  # preview attempted, never confirmed


def test_real_order_needs_opt_in(http):
    r = http.post("/api/v1/orders", json={"item_id": "AK1", "dry_run": False}, headers=AUTH)
    assert r.status_code == 403 and "VOEBB_ALLOW_ORDER" in r.json()["detail"]


def test_real_order_reports_not_implemented_when_allowed(http, settings):
    settings.allow_order = True
    r = http.post("/api/v1/orders", json={"item_id": "AK1", "dry_run": False}, headers=AUTH)
    assert r.status_code == 501


def test_order_fee_cap(http, settings):
    settings.max_order_fee = 0.5
    r = http.post("/api/v1/orders", json={"item_id": "AK1"}, headers=AUTH)
    assert r.status_code == 403 and "MAX_ORDER_FEE" in r.json()["detail"]


def test_reservations_not_implemented_is_501(http):
    assert http.get("/api/v1/reservations", headers=AUTH).status_code == 501


def test_history_after_account_fetch(http):
    http.get("/api/v1/account", headers=AUTH)
    assert len(http.get("/api/v1/history", headers=AUTH).json()["history"]) == 5


def test_lookup_rejects_invalid_isbn(http):
    assert http.get("/api/v1/books/123", headers=AUTH).status_code == 422


async def test_canary_ok_then_parse_failure_alerts(service, fake):
    await service.store.open()
    assert (await service.canary())["ok"]
    assert fake.calls == {"search": 1, "item": 1}  # always live, never from the cache
    fake.fail_with = ParseError("no 'Titel' row")
    result = await service.canary()
    assert not result["ok"] and "ParseError" in result["error"]
    events = await service.store.recent_events(5)
    assert events[0]["kind"] == "canary_failed"
    assert (await service.status())["canary"]["error"] == result["error"]


async def test_canary_skips_on_traffic_limits(service, fake):
    await service.store.open()
    fake.fail_with = BudgetExhausted("used up")
    result = await service.canary()
    assert result.get("skipped") and not result["ok"]
    assert not [e for e in await service.store.recent_events(5) if e["kind"] == "canary_failed"]


def test_version_is_open_and_names_the_build(http, monkeypatch):
    from gateway.version import build_info

    build_info.cache_clear()
    monkeypatch.setenv("VOEBB_BUILD_COMMIT", "0123456789abcdef")
    monkeypatch.setenv("VOEBB_BUILD_TIME", "2026-12-12T16:19:03Z")
    try:
        body = http.get("/version").json()  # no token needed
        assert body["commit"] == "0123456789abcdef" and body["version"]
        assert body["url"].endswith("/commit/0123456789abcdef")
        assert http.get("/healthz").json()["commit"] == "0123456"
        assert build_info()["built_text"] == "12.12.2026 17:19"  # Berlin time
    finally:
        build_info.cache_clear()
