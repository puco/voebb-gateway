"""Games index (docs/GAMES.md): branch matching, scans, rate limits, MCP/REST/web."""

from __future__ import annotations

import time
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from gateway.app import build_service, create_app
from gateway.config import Settings
from gateway.games import GamesService, copy_view, match_scopes
from gateway.service import ActionNotAllowed
from voebb import Copy, Format, ItemDetail, NetworkError, Throttle
from voebb.parsers import parse_hit_count, parse_scope_options, parse_search_results

from .conftest import soup
from .test_gateway import TOKEN, FakeClient, _rpc
from .test_web import login, web_client

WASSERTURM = "Pankow: Bibliothek am Wasserturm"
SCOPES = parse_scope_options(soup("start.html"))


class GameClient(FakeClient):
    """FakeClient plus scoped searches answered from the recorded games pages."""

    def __init__(self, throttle: Throttle) -> None:
        super().__init__(throttle)
        self.searches: list[dict] = []
        self.pages = ["games_switch.html", "games_switch_p2.html"]
        self.total: int | None = -1  # VÖBB's hit count; -1 = as the first page says (132)

    async def search(self, query, formats=None, limit=20, *, scope="", max_pages=1):
        return (await self.search_counted(query, formats, limit, scope=scope, max_pages=max_pages))[
            0
        ]

    async def search_counted(self, query, formats=None, limit=20, *, scope="", max_pages=1):
        self._hit("search")
        self.searches.append(
            {"query": query, "formats": formats, "scope": scope, "max_pages": max_pages}
        )
        results = []
        for name in self.pages[:max_pages]:
            results += parse_search_results(soup(name))
        total = self.total
        if total == -1:
            total = parse_hit_count(soup(self.pages[0])) if self.pages else 0
        return results[:limit], total

    async def search_scopes(self):
        self._hit("scopes")
        return SCOPES

    async def cover_image(self, code):
        self._hit("cover")
        return (b"\xff\xd8\xff" + b"0" * 900, "image/jpeg") if code.endswith("5") else None


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        api_token=TOKEN,
        card_number="123",
        password="pw",
        data_dir=tmp_path,
        poller_enabled=False,
        preferred_branches=["Wasserturm"],
        game_covers_daily_requests=3,
    )


@pytest.fixture
async def games(settings):
    fake = GameClient(Throttle(daily_budget=200, state_file=settings.throttle_state_path))
    service = build_service(settings, client=fake)  # type: ignore[arg-type]
    await service.store.open()
    try:
        yield GamesService(service)
    finally:
        await service.store.close()


# ----------------------------------------------------------------- branch names


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ("Pankow: Bibliothek am Wasserturm", [WASSERTURM]),
        ("Wasserturm", [WASSERTURM]),
        ("ZLB: Kinder- und Jugendbibliothek mit Lernzentrum", ["ZLB Kinder- und Jugendbibliothek"]),
        ("Neukölln: Helene-Nathan-Bibliothek", ["Neukoelln: Helene-Nathan-Bibliothek"]),
        ("Helene Nathan", ["Neukoelln: Helene-Nathan-Bibliothek"]),
        ("ZLB: Amerika-Gedenkbibliothek", ["ZLB Zentral- und Landesbibliothek"]),
        ("ZLB: Berliner Stadtbibliothek", ["ZLB Zentral- und Landesbibliothek"]),
        ("Atlantis", []),
    ],
)
def test_match_scopes(wanted, expected):
    assert match_scopes([wanted], SCOPES) == expected


def test_district_matches_every_branch_there():
    found = match_scopes(["Pankow"], SCOPES)
    assert WASSERTURM in found and len(found) > 5
    assert "Überall suchen" not in match_scopes(["suchen"], SCOPES)


# ------------------------------------------------------------------------ scans


async def test_scan_builds_the_index_and_listing_costs_nothing(games):
    fake = games.service.client
    assert await games.due_branch() == WASSERTURM
    result = await games.background_tick()
    assert result and result["branch"] == WASSERTURM
    assert fake.searches[0]["scope"] == WASSERTURM
    assert fake.searches[0]["formats"] == [Format.CONSOLE_GAME]
    assert fake.searches[0]["query"] == "Nintendo Switch"
    assert fake.calls["cover"] >= 1  # a few covers after the scan

    calls = dict(fake.calls)
    index = await games.list_games(available_only=False)
    assert fake.calls == calls  # 0 requests
    titles = {g["title"]: g for g in index["games"]}
    assert "Neva" in titles and titles["Neva"]["available_at"] == [WASSERTURM]
    assert "Splatoon raiders" not in titles  # Switch 2 is not in the default platforms
    assert not any(t.startswith("Konsolenspiele für") for t in titles)  # collection records
    assert index["branches"][0]["games"] == 41  # 44 hits, 3 collection records
    assert index["as_of"]

    on_shelf = await games.list_games(available_only=True)
    assert on_shelf["games"] and all(g["available_at"] for g in on_shelf["games"])
    assert any(g["title"] == "Splatoon raiders" for g in (await games.list_games("all"))["games"])
    assert await games.due_branch() is None  # fresh for a week


async def test_scan_keeps_voebbs_hit_count_so_a_truncated_index_shows(games):
    result = await games.scan(WASSERTURM)  # the fake reads 2 pages of 132 hits
    assert result["advertised"] == 132 and result["truncated"]
    [info] = (await games.list_games(available_only=False))["branches"]
    assert (info["advertised"], info["games"], info["truncated"]) == (132, 41, True)
    await games.store.game_scan_started(WASSERTURM, 0)
    games.service.client.total = 44  # VÖBB's count matches what was read
    result = await games.scan(WASSERTURM)
    assert result["advertised"] == 44 and not result["truncated"]
    [info] = (await games.list_games(available_only=False))["branches"]
    assert info["advertised"] == 44 and not info["truncated"]


async def test_complete_rescan_drops_games_that_are_gone(games):
    await games.scan(WASSERTURM)
    games.service.client.pages = ["games_switch.html"]  # page 2 titles are gone now
    result = await games.scan(WASSERTURM)
    assert result["complete"] and result["removed"] == 22
    assert len((await games.list_games("all", available_only=False))["games"]) == 19


async def test_empty_rescan_preserves_the_previous_index(games):
    await games.scan(WASSERTURM)
    games.service.client.pages = []
    result = await games.scan(WASSERTURM)
    assert not result["complete"] and result["removed"] == 0
    assert len((await games.list_games("all", available_only=False))["games"]) == 41


async def test_refresh_is_limited_to_once_a_day_per_branch(games):
    first = await games.refresh("Wasserturm")
    assert first["branch"] == WASSERTURM
    with pytest.raises(ActionNotAllowed, match="once a day"):
        await games.refresh("Wasserturm")
    with pytest.raises(ValueError):
        await games.refresh("Atlantis")


async def test_failed_scan_is_not_retried_at_once(games):
    await games.branches()  # scope list cached
    games.service.client.fail_with = NetworkError("boom")
    with pytest.raises(NetworkError):
        await games.scan(WASSERTURM)
    scans = await games.store.game_scans()
    assert scans[WASSERTURM]["finished_at"] is None
    assert "boom" in scans[WASSERTURM]["error"]
    assert await games.due_branch() is None  # retried after a day, not on the next tick
    await games.store.game_scan_started(WASSERTURM, time.time() - 2 * 86400)
    assert await games.due_branch() == WASSERTURM


async def test_budget_is_checked_before_a_scan(games):
    games.service.throttle.daily_budget = 3
    with pytest.raises(Exception, match="budget"):
        await games.scan(WASSERTURM)
    assert "search" not in games.service.client.calls


# --------------------------------------------------------------- MCP, REST, web


@pytest.fixture
def http(settings):
    fake = GameClient(Throttle(daily_budget=200, state_file=settings.throttle_state_path))
    service = build_service(settings, client=fake)  # type: ignore[arg-type]
    with TestClient(create_app(settings, service=service)) as client:
        client.portal.call(client.app.state.games.scan, WASSERTURM)  # type: ignore[union-attr]
        yield client


def test_mcp_and_rest(http):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    _rpc(http, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})  # fmt: skip
    tools = {t["name"]: t for t in _rpc(http, "tools/list", id_=2)["result"]["tools"]}
    assert tools["list_games"]["annotations"]["readOnlyHint"] is True
    assert tools["refresh_games"]["annotations"]["openWorldHint"] is True
    result = _rpc(http, "tools/call", {"name": "list_games", "arguments": {}}, id_=3)["result"]
    data = result["structuredContent"]
    assert "games index as of" in data["as_of"]
    assert data["count"] and all(g["available_at"] == ["Wasserturm"] for g in data["games"])
    assert data["branches"][0]["advertised"] == 132 and data["branches"][0]["truncated"]
    assert data["warning"] == "index incomplete: Wasserturm: VÖBB lists 132, index has 41"

    r = http.get("/api/v1/games", params={"available": "false"}, headers=auth)
    assert r.status_code == 200
    assert r.json()["count"] == 40  # Switch only (Splatoon raiders is Switch 2)
    assert r.json()["branches"][0]["advertised"] == 132 and r.json()["branches"][0]["truncated"]
    r = http.post("/api/v1/games/refresh", json={"branch": "Wasserturm"}, headers=auth)
    assert r.status_code == 403  # scanned moments ago


def test_web_games_page(tmp_path):
    with web_client(tmp_path, preferred_branches="Wasserturm") as web:
        games = web.app.state.games  # type: ignore[attr-defined]
        rows = [
            {
                "item_id": "AK35347153",
                "title": "Neva",
                "platform": "switch",
                "ean": "5056635612175",
                "available": True,
                "availability": "Verfügbar",
            },
            {"item_id": "AK1", "title": "Lent Game", "platform": "switch", "available": False},
        ]
        web.portal.call(games.store.games_upsert, WASSERTURM, rows, time.time())  # type: ignore[attr-defined]
        web.portal.call(games.store.game_scan_started, WASSERTURM, time.time())  # type: ignore[attr-defined]
        web.portal.call(lambda: games.store.game_scan_finished(WASSERTURM, hits=2, complete=True))  # type: ignore[attr-defined]
        login(web, "/web/games")
        page = web.get("/web/games").text
        assert "Neva" in page and "Lent Game" not in page
        assert 'action="/web/wishlist"' in page and 'value="AK35347153"' in page
        assert "/web/games" in page  # nav entry
        assert "Lent Game" in web.get("/web/games", params={"all": "1"}).text
        web.cookies.set("voebb_lang", "de")
        assert (
            web.get("/web/game-cover/5056635612175").headers["content-type"].startswith("image/svg")
        )  # not fetched yet: placeholder


def test_web_games_page_shows_due_dates_from_cached_item_pages(tmp_path):
    soon, long_ago = date.today() + timedelta(days=6), date.today() - timedelta(days=30)
    lent = lambda due: Copy(WASSERTURM, "Spi 1", "Ausgeliehen", False, due)  # noqa: E731
    with web_client(tmp_path, preferred_branches="Wasserturm") as web:
        games = web.app.state.games  # type: ignore[attr-defined]
        rows = [
            {"item_id": f"AK{n}", "title": f"Lent {n}", "platform": "switch", "available": False}
            for n in (1, 2, 3)
        ]
        store = games.store
        web.portal.call(store.games_upsert, WASSERTURM, rows, time.time())  # type: ignore[attr-defined]
        web.portal.call(store.game_scan_started, WASSERTURM, time.time())  # type: ignore[attr-defined]
        web.portal.call(lambda: store.game_scan_finished(WASSERTURM, hits=3, complete=True))  # type: ignore[attr-defined]
        pages = [  # item id, copy, ttl: a fresh page; an old one with a passed date
            ("AK1", lent(soon), 3600),
            ("AK2", lent(long_ago), -3600),
        ]
        for item_id, copy, ttl in pages:
            item = ItemDetail(item_id=item_id, title=item_id, copies=(copy,))
            web.portal.call(store.cache_put, f"item:{item_id}", item, ttl)  # type: ignore[attr-defined]
        login(web, "/web/games")
        page = web.get("/web/games", params={"all": "1"}).text
        assert page.count('class="gm-due') == 1  # AK1 only; AK3 has no cached item page
        assert f"lent until {soon:%d.%m.}" in page and f"{long_ago:%d.%m.}" not in page
        assert "item" not in web.fakes["martin"].calls  # no extra request  # type: ignore[attr-defined]


def test_copy_view_due_date():
    past = date.today() - timedelta(days=2)
    lent = Copy(WASSERTURM, available=False, due_date=past)
    assert copy_view(lent)["due"] == past  # a fresh page: overdue is real
    assert copy_view(lent, fresh=False)["due"] is None  # an old page: probably back by now
    assert copy_view(Copy(WASSERTURM, available=True, due_date=past))["due"] is None
