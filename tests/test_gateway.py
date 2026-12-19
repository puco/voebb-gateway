"""Gateway: caching semantics, REST + auth, and the MCP endpoint over HTTP."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from books import BookInfo
from gateway.app import build_service, create_app
from gateway.config import Settings
from gateway.service import MIN_REFRESH_SECONDS, ActionNotAllowed
from gateway.visit import miss_key
from voebb import (
    BACKGROUND,
    Account,
    BudgetExhausted,
    Copy,
    ItemDetail,
    NetworkError,
    NotSupportedYet,
    OrderPreview,
    ParseError,
    SearchResult,
    Throttle,
)
from voebb.parsers import (
    parse_account_summary,
    parse_item_detail,
    parse_loans,
    parse_search_results,
)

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


JANUSZ = "Pankow: Janusz-Korczak-Bibliothek"
WASSERTURM = "Pankow: Bibliothek am Wasserturm"
SCHAEFFER = "Mitte: Philipp-Schaeffer-Bibliothek"


class PagedClient(FakeClient):
    """A catalogue with long result lists: 50 hits unscoped, 30 per branch scope (22 a
    page, like VÖBB). Item AK<n> is on the shelf in Janusz-Korczak when n % 3 == 0, in
    Wasserturm when n % 5 == 0; AK7 shows no availability (eMedia). Tracks which page the
    'session' shows, so a following page costs 2 like the real client."""

    def __init__(self, throttle: Throttle) -> None:
        super().__init__(throttle)
        self.log: list[tuple[str, str, int]] = []  # (query, scope, page)
        self.at: tuple[str, str, int] | None = None

    def _hits(self, scope: str, number: int) -> list[SearchResult]:
        total = 50 if scope == "" else 30
        out = []
        for n in range((number - 1) * 22 + 1, min(number * 22, total) + 1):
            if n == 7:
                available, label = None, "siehe Vollanzeige"
            elif scope == "":
                available, label = n % 2 == 0, ""
            else:
                available = n % (3 if scope == JANUSZ else 5 if scope == WASSERTURM else 7) == 0
                label = ""
            out.append(
                SearchResult(n, f"Titel {n}", item_id=f"AK{n}", available=available,
                             availability=label or ("Verfügbar" if available else "Entliehen"))
            )  # fmt: skip
        return out

    async def search(self, query, formats=None, limit=20, *, scope="", max_pages=1):
        self._hit("search")
        self.log.append((query, scope, 1))
        self.at = (query, scope, 1)
        return self._hits(scope, 1)[:limit]

    async def search_page(self, query, formats=None, number=2, *, scope=""):
        self._hit("page")
        self.log.append((query, scope, number))
        self.throttle.charge(self.search_page_cost(query, formats, number, scope=scope))
        self.at = (query, scope, number)
        return self._hits(scope, number)

    def search_page_cost(self, query, formats=None, number=2, *, scope=""):
        if self.at == (query, scope, number - 1):
            return 2
        return 3 + 2 * bool(formats) + 2 * (number - 1)

    async def search_scopes(self):
        self._hit("scopes")
        return ["Überall suchen", "Bibliotheksbestand", WASSERTURM, JANUSZ, SCHAEFFER]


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


async def test_visit_shelf_miss_rechecks_and_marks_recent_return(service, fake, monkeypatch):
    detail = parse_item_detail(soup("item_lent.html"), "AK34395705")
    (lent,) = detail.copies
    available = replace(lent, available=True, due_date=None, status="Verfügbar")
    other = replace(available, branch=JANUSZ)
    copies = (lent, other)

    async def get_item(_item_id):
        assert not BACKGROUND.get()
        fake._hit("item")
        return replace(detail, copies=copies)

    monkeypatch.setattr(fake, "get_item", get_item)
    await service.store.open()
    try:
        reader = await service.reader_create("Test reader")
        await service.wishlist_add(detail.item_id)
        result = await service.wishes_at(lent.branch)
        assert result["unknown"][0]["checked_at"] is None
        await service.item(detail.item_id)
        result = await service.wishes_at(lent.branch)
        assert not result["lent"][0]["returned_recently"]
        copies = (available, other)
        await service.store.db.execute(
            "UPDATE cache SET fetched_at = fetched_at - ? WHERE key = ?",
            (MIN_REFRESH_SECONDS + 1, f"item:{detail.item_id}"),
        )
        await service.store.db.commit()
        token = BACKGROUND.set(True)
        try:
            miss = await service.not_on_shelf("", detail.item_id, lent.branch)
        finally:
            BACKGROUND.reset(token)
        assert miss["source"] == "live"
        assert miss["next_branch"] == JANUSZ
        assert miss["copies"][0].returned_recently and miss["copies"][0].not_on_shelf
        assert miss["copies"][0].location_lines == ("Freihand Berliner Lernzentrum",)
        assert (await service.not_on_shelf("", detail.item_id, lent.branch))["source"] == "cache"
        assert fake.calls["item"] == 2  # a repeated miss does not repeat the live request
        shelf = (await service.wishes_at(lent.branch))["shelf"][0]
        assert shelf["returned_recently"] and shelf["not_on_shelf"]
        assert shelf["checked_at"] == miss["checked_at"] and detail.item_id in shelf["url"]
        assert not (await service.wishes_at(lent.branch, reader=reader))["shelf"][0]["not_on_shelf"]
        await service.store.db.execute("UPDATE cache SET expires_at = 0 WHERE key LIKE 'shelf_%'")
        shelf = (await service.wishes_at(lent.branch))["shelf"][0]
        assert not shelf["returned_recently"] and not shelf["not_on_shelf"]
    finally:
        await service.store.close()


async def test_shelf_misses_validate_branches_and_share_the_items_refresh_guard(service, fake):
    await service.store.open()
    try:
        with pytest.raises(ValueError, match="known VÖBB branch"):
            await service.not_on_shelf("", "AK1", "Invented branch")
        assert not fake.calls
        first, second = await asyncio.gather(
            service.not_on_shelf("", "AK1", JANUSZ),
            service.not_on_shelf("", "AK1", WASSERTURM),
        )
        assert fake.calls["item"] == 1
        assert first["checked_at"] == second["checked_at"]
        repeat = await service.not_on_shelf("", "AK1", f" {JANUSZ.upper()} ")
        assert repeat["miss_expires_at"] == first["miss_expires_at"]
        assert repeat["copies"][0].not_on_shelf
    finally:
        await service.store.close()


async def test_shelf_miss_failed_fetch_leaves_the_report_retryable(service, fake):
    await service.store.open()
    try:
        fake.fail_with = NetworkError("fixture outage")
        with pytest.raises(NetworkError, match="fixture outage"):
            await service.not_on_shelf("", "AK1", JANUSZ)
        key = miss_key(service.resolve_reader(""), "AK1", JANUSZ)
        assert await service.store.cache_get(key) is None
        fake.fail_with = None
        retry = await service.not_on_shelf("", "AK1", JANUSZ)
        assert retry["source"] == "live" and retry["copies"][0].not_on_shelf
    finally:
        await service.store.close()


async def test_game_watch_shared_check_and_alert(service, fake, monkeypatch):
    detail = parse_item_detail(soup("item_game.html"), "AK35347153")
    local = next(c for c in detail.copies if c.branch == JANUSZ)
    other = next(c for c in detail.copies if c.branch != JANUSZ)
    due = date(2027, 1, 2)
    copies = (
        replace(local, available=False, due_date=due),
        replace(other, available=False, due_date=due + timedelta(days=1)),
    )
    notifications = []

    async def get_item(_item_id):
        fake._hit("item")
        return replace(detail, copies=copies)

    async def send(kind, title, message, **data):
        notifications.append((kind, title, data))

    monkeypatch.setattr(fake, "get_item", get_item)
    monkeypatch.setattr(service.notifier, "send", send)
    await service.store.open()
    try:
        reader = await service.reader_create("Test reader")
        item_id = detail.item_id
        await service.watch_game(item_id, dry_run=True)
        assert not (await service.list_watched_games())["games"]
        await service.watch_game(item_id)
        await service.watch_game(item_id, reader, notify=False)
        game = (await service.list_watched_games())["games"][0]
        assert game["kind"] == "switch"
        assert game["earliest_due_date"] == due and game["outside_copies"] == 1
        assert not game["on_shelf"] and game["checked_at"]
        assert fake.calls["item"] == 1

        copies = (replace(local, available=True, due_date=None), copies[1])
        service.settings.ttl_watched_game = 1
        for _ in range(2):
            await service.store.db.execute("UPDATE watched_games SET last_attempt_at = 0")
            await service.store.db.execute("UPDATE cache SET fetched_at = 0, expires_at = 0")
            await service.check_watched_games()

        assert fake.calls["item"] == 3  # a single fetch per round for both readers
        ((kind, title, data),) = notifications
        assert (kind, title, data["branch"], data["shelf_mark"]) == (
            "game_available",
            detail.title,
            JANUSZ,
            local.shelf_mark,
        )
        events = await service.store.recent_events()
        assert [e["reader"] for e in events if e["kind"] == "game_available"] == ["default"]
        assert (await service.list_watched_games(reader))["games"][0]["on_shelf"] == [copies[0]]
        assert (await service.unwatch_game(item_id, reader, dry_run=True))["would_remove"]
        assert (await service.unwatch_game(item_id, reader))["removed"]
        assert (await service.list_watched_games())["count"] == 1
    finally:
        await service.store.close()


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


async def test_refresh_after_renewal_fetches_live(service, fake):
    await service.store.open()
    try:
        await service.account()
        await service.renew(None, dry_run=False)
        assert (await service.account(refresh=True)).source == "live"
        assert fake.calls["account"] == 2
    finally:
        await service.store.close()


async def test_wishlist_failure_keeps_last_observation_without_realerting(service, fake):
    await service.store.open()
    try:
        wish = await service.wishlist_add("AK1")
        first = await service.wishlist_check(wish)
        await service.store.cache_expire("item:AK1")
        fake.fail_with = BudgetExhausted("daily budget used up")
        failed = await service.wishlist_check(wish, refresh=True)
        assert failed.available is True and failed.available_since == first.available_since
        assert "budget" in failed.last_error

        fake.fail_with = None
        assert (await service.wishlist_check(wish, refresh=True)).last_error is None
        assert [e["kind"] for e in await service.store.recent_events()] == ["wishlist_available"]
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


@pytest.fixture
async def paged(settings):
    client = PagedClient(Throttle(daily_budget=60, state_file=settings.throttle_state_path))
    service = build_service(settings, client=client)  # type: ignore[arg-type]
    await service.store.open()
    try:
        yield service, client
    finally:
        await service.store.close()


async def test_search_pages_are_cached_one_by_one(paged):
    service, client = paged
    assert await service.search_cost("kafka", pages=2) == 5  # nothing cached: 3 + 2
    first = await service.search("kafka", limit=22)
    assert [r.position for r in first.data] == list(range(1, 23))
    assert await service.search_cost("kafka", pages=1) == 0
    assert await service.search_cost("kafka", pages=2) == 2  # VÖBB still shows page 1
    assert await service.search_cost("kafka", pages=2, walk=True) == 5
    two = await service.search("Kafka ", limit=44, pages=2)  # same key: query is normalised
    assert [r.position for r in two.data] == list(range(1, 45))
    assert client.log == [("kafka", "", 1), ("Kafka", "", 2)]
    three = await service.search("kafka", limit=99, pages=5)  # page 3 is short: the end
    assert len(three.data) == 50 and client.log[-1] == ("kafka", "", 3)
    assert await service.search_cost("kafka", pages=5) == 0  # the end is known
    again = await service.search("kafka", limit=99, pages=3)
    assert len(again.data) == 50 and len(client.log) == 3  # all from the cache
    assert again.source == "cache"


async def test_search_pages_are_capped(paged, settings):
    service, client = paged
    settings.search_max_pages = 2
    result = await service.search("kafka", limit=999, pages=10)
    assert len(result.data) == 44 and [p for *_, p in client.log] == [1, 2]


async def test_search_refuses_more_pages_than_the_budget_allows(paged):
    service, client = paged
    service.throttle.daily_budget = 4
    with pytest.raises(BudgetExhausted):
        await service.search("kafka", pages=2)  # needs 5: refused before any request
    assert client.log == []


async def test_scoped_searches_are_cached_per_scope(paged):
    service, client = paged
    lists = await service.search_in("kafka", None, [JANUSZ, WASSERTURM])
    assert set(lists) == {JANUSZ, WASSERTURM}
    assert all(r.available == (r.position % 3 == 0) for r in lists[JANUSZ].data if r.position != 7)
    await service.search_in("kafka", None, [JANUSZ, WASSERTURM])  # cached
    assert client.calls["search"] == 2
    # the next page: Wasserturm (still open at VÖBB) first, then Janusz searched again
    await service.search_in("kafka", None, [JANUSZ, WASSERTURM], pages=2)
    assert client.log[-2:] == [("kafka", WASSERTURM, 2), ("kafka", JANUSZ, 2)]
    unscoped = await service.search("kafka")
    assert unscoped.data[0].available is False  # its own cache entry, not a scope's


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


def test_followed_series_rest_roundtrip(http, fake, settings, monkeypatch):
    async def search_books(**criteria):
        return [
            BookInfo("First", series="River", series_number="1"),
            BookInfo("Second", series="River", series_number="2"),
        ]

    monkeypatch.setattr(http.app.state.discovery, "search_books", search_books)
    path = "/api/v1/readers/default/followed-series"
    response = http.post(path, headers=AUTH, json={"series": "River", "in_order": True})
    assert response.status_code == 200
    assert response.json()["follow"]["series_key"] == "river"
    assert http.get(path, headers=AUTH).json()["count"] == 0
    assert response.json()["dry_run"]
    http.post(path, headers=AUTH, json={"series": "River", "in_order": True, "dry_run": False})
    response = http.post(
        path, headers=AUTH, json={"series": "River", "language": "eng", "dry_run": False}
    )
    assert response.json()["follow"]["in_order"]
    response = http.get(path, headers=AUTH)
    [followed] = response.json()["series"]
    assert followed["next_volume"]["title"] == "First"
    assert followed["status"] == "not_checked" and followed["as_of"]
    assert fake.calls == {}
    settings.discovery_voebb_checks = 0
    response = http.get(f"{path}/river", headers=AUTH)
    assert response.json()["volumes"][1]["after"] == 1
    preview = http.delete(f"{path}/river", headers=AUTH)
    assert preview.json() == {"dry_run": True, "removed": False}
    assert http.get(path, headers=AUTH).json()["count"] == 1
    assert http.delete(f"{path}/river?dry_run=false", headers=AUTH).status_code == 200
    assert http.get(f"{path}/river", headers=AUTH).status_code == 404


def test_wishlist_add_defaults_to_the_readers_branches(http):
    """Like the web app: without branches, alerts are for the reader's own libraries (not
    any branch in Berlin); an explicit empty list still means any."""
    r = http.post("/api/v1/wishlist", json={"item_id": "AK1"}, headers=AUTH)
    assert r.json()["branches"] == ["Janusz-Korczak"]
    r = http.post("/api/v1/wishlist", json={"item_id": "AK2", "branches": []}, headers=AUTH)
    assert r.json()["branches"] == []


async def test_wish_without_branches_alerts_only_for_the_readers_branches(settings, fake):
    service = build_service(
        settings.model_copy(update={"preferred_branches": ["Wasserturm"]}), client=fake
    )
    await service.store.open()
    try:
        entry = await service.wishlist_add("AK1")  # on the shelf in Janusz-Korczak only
        assert entry.branches == ["Wasserturm"]
        after = await service.wishlist_check(entry)
        assert after and after.available is False
        assert await service.store.recent_events() == []  # no alert for another library
        book = await service.wishlist_add_book(isbn="9783580633257")
        assert book.branches == ["Wasserturm"]
    finally:
        await service.store.close()


async def test_returned_loans_are_one_event_and_one_notification(service, fake):
    sent: list[tuple] = []

    async def send(kind, title, message, **data):
        sent.append((kind, title, message, data))

    service.notifier.send = send  # type: ignore[method-assign]
    await service.store.open()
    try:
        first = await service.account()
        assert sent == []  # the first read returns nothing
        real = fake.account

        async def two_returned() -> Account:
            acc = await real()
            return Account(summary=acc.summary, loans=acc.loans[2:])

        fake.account = two_returned
        await service.store.cache_expire("account:default")
        await service.account()
        gone = sorted((loan.title for loan in first.data.loans[:2]), key=str.casefold)
        [(kind, title, message, data)] = sent
        assert kind == "loans_returned" and title == "VÖBB: 2 loans returned"
        assert data["titles"] == gone and message == "\n".join(gone)
        assert data["account"] == "default" and data["display_name"]
        events = await service.store.recent_events()
        assert events[0]["kind"] == "loans_returned" and events[0]["titles"] == gone
        await service.store.cache_expire("account:default")
        await service.account()  # nothing new gone: no second notification
        assert len(sent) == 1
    finally:
        await service.store.close()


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
        "follow_series",
        "unfollow_series",
        "list_followed_series",
        "watch_game",
        "unwatch_game",
        "list_watched_games",
    } <= set(tools)
    assert tools["renew_loans"]["annotations"]["destructiveHint"] is True
    assert tools["get_account"]["annotations"]["readOnlyHint"] is True

    result = _rpc(http, "tools/call", {"name": "get_account", "arguments": {}}, id_=3)["result"]
    assert result.get("isError") is not True
    payload = result["structuredContent"]
    assert len(payload["loans"]) == 5
    assert "as of" in payload["as_of"]
    assert tools["follow_series"]["inputSchema"]["properties"]["dry_run"]["default"] is True
    assert tools["unfollow_series"]["inputSchema"]["properties"]["dry_run"]["default"] is True


def test_mcp_series_writes_require_explicit_commit(http, fake, settings, monkeypatch):
    async def search_books(**criteria):
        return [BookInfo("First", series="River", series_number="1")]

    monkeypatch.setattr(http.app.state.discovery, "search_books", search_books)

    def call(name, **arguments):
        return _rpc(http, "tools/call", {"name": name, "arguments": arguments})["result"]

    assert call("follow_series", series="River")["structuredContent"]["dry_run"]
    assert call("list_followed_series")["structuredContent"]["count"] == 0
    settings.allow_follow_series = False
    assert call("follow_series", series="River", dry_run=False)["isError"]
    settings.allow_follow_series = True
    assert not call("follow_series", series="River", dry_run=False)["structuredContent"]["dry_run"]
    assert call("unfollow_series", key="river")["structuredContent"]["would_remove"]
    assert call("list_followed_series")["structuredContent"]["count"] == 1
    assert call("unfollow_series", key="river", dry_run=False)["structuredContent"]["removed"]
    assert call("list_followed_series")["structuredContent"]["count"] == 0
    assert fake.calls == {}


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


async def test_order_rejects_an_explicit_unmatched_pickup(service, settings, fake):
    settings.allow_order = True
    await service.store.open()
    try:
        with pytest.raises(ActionNotAllowed, match="requested pickup"):
            await service.order_item("AK1", WASSERTURM, dry_run=False)
        assert "order" not in fake.calls
    finally:
        await service.store.close()


async def test_orders_reserve_daily_capacity_before_submitting(service, settings, fake):
    settings.allow_order = True
    settings.max_orders_per_day = 1
    entered, finish = asyncio.Event(), asyncio.Event()

    async def order(item_id, pickup_branch, *, confirm):
        assert confirm
        entered.set()
        await finish.wait()
        return OrderPreview(item_id, "A title", pickup_branch)

    fake.order = order
    await service.store.open()
    try:
        first = asyncio.create_task(service.order_item("AK1", dry_run=False))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            with pytest.raises(ActionNotAllowed, match="daily order limit"):
                await service.order_item("AK2", dry_run=False)
        finally:
            finish.set()
            result = await first
        assert result["verified"] is False
        assert "Check your account" in result["message"]
        assert [e["kind"] for e in await service.store.recent_events()] == ["order_unknown"]
        assert await service.orders_today() == 1
        assert (await service.account()).source == "live"
    finally:
        await service.store.close()


async def test_any_order_is_confirmed_by_the_account_counters(service, settings, fake):
    """No success wording, but one more order in the counters than just before: confirmed."""
    settings.allow_order = True
    before = (await fake.account()).summary

    async def order(item_id, pickup_branch, *, confirm):
        after = replace(before, orders=(before.orders or 0) + 1)
        return OrderPreview(item_id, "A title", pickup_branch, summary=after)

    fake.order = order
    await service.store.open()
    try:
        result = await service.order_item("AK1", dry_run=False)
        assert result["verified"] is True and result["preview"].pickup_branch
        assert [e["kind"] for e in await service.store.recent_events()] == ["ordered"]
    finally:
        await service.store.close()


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


# --------------------------------------------------- stale-while-revalidate


async def _settle_revalidation(service) -> None:
    for _ in range(50):
        if not service._revalidating:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("background refresh did not finish")


async def test_swr_answers_with_the_expired_entry_and_refreshes_once(service, fake):
    from voebb import BACKGROUND

    seen: list[str] = []
    service.listeners.append(seen.append)
    modes: list[bool] = []
    real = fake.account

    async def account():
        modes.append(BACKGROUND.get())
        await asyncio.sleep(0.02)
        return await real()

    await service.store.open()
    try:
        await service.account()
        assert seen == ["account:default"]  # the live fetch is announced
        await service.store.cache_expire("account:default")
        fake.account = account
        first, second = await asyncio.gather(service.account(swr=True), service.account(swr=True))
        assert first.source == second.source == "stale"
        assert first.refreshing and second.refreshing and modes == []  # answered at once
        await _settle_revalidation(service)
        assert modes == [True]  # ONE refresh, on the background budget
        assert fake.calls["account"] == 2
        assert seen == ["account:default", "account:default"]
        assert (await service.account(swr=True)).source == "cache"
    finally:
        await service.store.close()


async def test_swr_is_opt_in_and_only_within_stale_grace(service, fake):
    await service.store.open()
    try:
        await service.account()
        await service.store.cache_expire("account:default")
        assert (await service.account()).source == "live"  # default: unchanged, live
        await service.store.db.execute("UPDATE cache SET expires_at = 0, fetched_at = 1")
        assert (await service.account(swr=True)).source == "live"  # too old to show
        assert fake.calls["account"] == 3 and not service._revalidating
    finally:
        await service.store.close()


async def test_swr_failed_refresh_pauses_instead_of_looping(service, fake):
    await service.store.open()
    try:
        await service.account()
        await service.store.cache_expire("account:default")
        fake.fail_with = BudgetExhausted("background budget used up")
        assert (await service.account(swr=True)).refreshing
        await _settle_revalidation(service)
        again = await service.account(swr=True)  # within SWR_RETRY_SECONDS: no new refresh
        assert again.source == "stale" and not again.refreshing
        assert not service._revalidating and fake.calls["account"] == 1
    finally:
        await service.store.close()
