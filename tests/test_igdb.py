"""Game covers from IGDB: token, matching, "off without credentials", cover pipeline."""

from __future__ import annotations

import time
from dataclasses import replace
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from books import Cover, GameMatch, Igdb, ProviderError, RateLimiter
from books.igdb import GAMES_URL, IMAGE_URL, TOKEN_URL, clean_title, main_title, pick_match
from gateway.app import build_covers
from gateway.covers import game_cache_key, game_of

from .test_covers import FakeDiscovery, make, opened, wintertag  # noqa: F401 (fixture)
from .test_games import WASSERTURM
from .test_web import login, web_client

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 3000
TOKEN = {"access_token": "tok-1", "expires_in": 5_000_000, "token_type": "bearer"}


def game(name, platforms, image_id="co1abc", game_id=1, alternatives=()):
    return {
        "id": game_id,
        "name": name,
        "cover": {"id": 9, "image_id": image_id},
        "platforms": [{"id": i, "name": n} for i, n in platforms],
        "alternative_names": [{"id": 5, "name": a} for a in alternatives],
    }


SWITCH = (130, "Nintendo Switch")
SWITCH2 = (508, "Nintendo Switch 2")
WII_U = (41, "Wii U")
PS5 = (167, "PlayStation 5")


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def igdb(clock=None, client_id="cid", secret="s3cret") -> Igdb:
    return Igdb(
        client_id=client_id,
        client_secret=secret,
        user_agent="test",
        limiter=RateLimiter(0),
        clock=clock or Clock(),
    )


# ----------------------------------------------------------------- titles / matching


def test_clean_titles():
    assert clean_title("Pikmin 4 : [Nintendo Switch]") == "Pikmin 4"
    assert clean_title("Kukoos : lost pets ; [Nintendo Switch]") == "Kukoos : lost pets"
    assert clean_title("¬Die¬ Legende™ : [Nintendo Switch 2]") == "Die Legende"
    assert main_title("The Legend of Zelda : Tears of the Kingdom") == "The Legend of Zelda"


def test_match_exact_title_on_the_platform():
    games = [
        game("Pikmin 3 Deluxe", [SWITCH], "co3"),
        game("Pikmin 4", [SWITCH], "co4"),
    ]
    assert pick_match(games, "Pikmin 4", "switch").image_id == "co4"
    # VÖBB's ' : ' subtitle vs IGDB's ': '
    zelda = [game("The Legend of Zelda: Tears of the Kingdom", [SWITCH], "cozel")]
    assert pick_match(zelda, "The Legend of Zelda : tears of the kingdom", "switch")


def test_near_miss_is_rejected():
    # the search finds the Wii U game for the Switch title: no cover rather than a wrong one
    games = [game("Mario Kart 8", [WII_U], "comk8"), game("Mario Kart Live", [SWITCH], "colive")]
    assert pick_match(games, "Mario Kart 8 Deluxe", "switch") is None
    # right title, wrong platform
    assert pick_match([game("Pikmin 4", [PS5])], "Pikmin 4", "switch") is None
    # Switch 1 title for a Switch 2 record (different box) and vice versa
    assert pick_match([game("Pikmin 4", [SWITCH])], "Pikmin 4", "switch2") is None
    assert pick_match([game("Pikmin 4", [SWITCH2])], "Pikmin 4", "switch") is None
    # no cover image, unknown platform code
    nocover = game("Pikmin 4", [SWITCH]) | {"cover": None}
    assert pick_match([nocover], "Pikmin 4", "switch") is None
    assert pick_match([game("Pikmin 4", [SWITCH])], "Pikmin 4", "3ds") is None


def test_alternative_names_and_main_title():
    scarlet = game("Pokémon Scarlet", [SWITCH], "coscar", alternatives=["Pokémon Karmesin"])
    assert pick_match([scarlet], "Pokemon Karmesin", "switch").image_id == "coscar"
    # VÖBB adds a subtitle IGDB does not have
    assert pick_match([game("Kukoos", [SWITCH], "cok")], "Kukoos : lost pets", "switch")
    # ... but an exact full-title match wins over that
    games = [game("Kukoos", [SWITCH], "cok"), game("Kukoos: Lost Pets", [SWITCH], "colp", 2)]
    assert pick_match(games, "Kukoos : lost pets", "switch").image_id == "colp"


def test_tie_between_different_covers_is_rejected():
    games = [game("Tetris", [SWITCH], "coa", 1), game("Tetris", [SWITCH], "cob", 2)]
    assert pick_match(games, "Tetris", "switch") is None


# --------------------------------------------------------------------------- token


@respx.mock
async def test_token_is_fetched_once_and_renewed_before_expiry():
    token = respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN))
    api = respx.post(GAMES_URL).mock(
        return_value=httpx.Response(200, json=[game("Pikmin 4", [SWITCH], "co4")])
    )
    clock = Clock()
    client = igdb(clock)
    try:
        assert (await client.find_cover("Pikmin 4", "switch")).image_id == "co4"
        assert await client.find_cover("Pikmin 4", "switch")
        assert token.call_count == 1 and api.call_count == 2

        sent = token.calls[0].request
        assert "s3cret" not in str(sent.url)  # secret in the body, never in a logged URL
        form = parse_qs(sent.content.decode())
        assert form == {
            "client_id": ["cid"],
            "client_secret": ["s3cret"],
            "grant_type": ["client_credentials"],
        }
        call = api.calls[0].request
        assert call.headers["Client-ID"] == "cid"
        assert call.headers["Authorization"] == "Bearer tok-1"
        body = call.content.decode()
        assert body.startswith('search "Pikmin 4";') and "cover.image_id" in body

        clock.now += TOKEN["expires_in"] - 3600  # within a day of expiry -> renew
        await client.find_cover("Pikmin 4", "switch")
        assert token.call_count == 2
        assert "s3cret" not in repr(client) and "tok-1" not in repr(client)
    finally:
        await client.aclose()


@respx.mock
async def test_refused_token_is_dropped_and_errors_raise():
    token = respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN))
    respx.post(GAMES_URL).mock(return_value=httpx.Response(401))
    client = igdb()
    try:
        with pytest.raises(ProviderError):
            await client.find_cover("Pikmin 4", "switch")
        with pytest.raises(ProviderError):
            await client.find_cover("Pikmin 4", "switch")
        assert token.call_count == 2  # a fresh token after the refusal, no retry loop
    finally:
        await client.aclose()


@respx.mock
async def test_bad_credentials_raise_without_echoing_the_secret():
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(403, json={"message": "nope"}))
    client = igdb()
    try:
        with pytest.raises(ProviderError) as err:
            await client.find_cover("Pikmin 4", "switch")
        assert "s3cret" not in str(err.value)
    finally:
        await client.aclose()


def test_quotes_in_titles_cannot_break_the_query():
    from books.igdb import _quote

    assert _quote('Say "hi"; fields *') == '"Say  hi   fields *"'


# --------------------------------------------------------------- off without creds


def test_off_without_credentials(tmp_path):
    covers = make(tmp_path)
    assert build_covers(covers.settings, covers.voebb, FakeDiscovery()).igdb is None  # type: ignore[arg-type]
    assert not covers.games_enabled
    assert not igdb(client_id="", secret="").enabled


@respx.mock
async def test_off_makes_no_requests(tmp_path, opened):  # noqa: F811
    covers = await opened(make(tmp_path))
    covers.igdb = igdb(secret="")  # id without secret = off
    loan = replace(wintertag(), title="Pikmin 4 : [Nintendo Switch]", media_type="Konsolenspiel")
    assert await covers.cover_keys([loan]) == {}
    assert await covers.resolve_games([("Pikmin 4", "switch")], limit=5) == 0
    assert await covers.image("igdb-co4") is None
    assert not respx.calls


def test_build_covers_with_credentials(tmp_path):
    covers = make(tmp_path, igdb_client_id="cid", igdb_client_secret="s3cret")
    built = build_covers(covers.settings, covers.voebb, FakeDiscovery())  # type: ignore[arg-type]
    assert built.igdb is not None and built.igdb.enabled


# ------------------------------------------------------------------ cover pipeline


def test_game_of():
    assert game_of("Pikmin 4 : [Nintendo Switch]") == ("Pikmin 4", "switch")
    assert game_of("Der lange Wintertag") is None
    assert game_of("Catan : [Brettspiel]") is None  # board games stay on tiles


@respx.mock
async def test_lookup_caches_match_and_image(tmp_path, opened):  # noqa: F811
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN))
    api = respx.post(GAMES_URL).mock(
        side_effect=lambda request: httpx.Response(
            200,
            json=[game("Pikmin 4", [SWITCH], "co4")] if b"Pikmin" in request.content else [],
        )
    )
    image = respx.get(IMAGE_URL.format(image_id="co4")).mock(
        return_value=httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
    )
    covers = await opened(make(tmp_path))
    covers.igdb = igdb()
    pikmin = replace(wintertag(), title="Pikmin 4 : [Nintendo Switch]", media_type="Konsolenspiel")
    unknown = replace(
        wintertag(),
        title="Kein Spiel : [Nintendo Switch]",
        media_type="Konsolenspiel",
        barcode="00000000099",
    )
    games = [("Pikmin 4", "switch"), ("Kein Spiel", "switch")]

    assert await covers.resolve_games(games, limit=5) == 1
    assert (await covers.store.cache_get(game_cache_key("Kein Spiel", "switch"))).value == {
        "image_id": ""
    }  # "no match" is remembered
    assert image.call_count == 1  # prefetched
    assert await covers.cover_keys([pikmin, unknown]) == {pikmin.barcode: "igdb-co4"}
    assert await covers.image("igdb-co4") == (JPEG, "image/jpeg")
    assert image.call_count == 1  # served from disk

    assert await covers.resolve_games(games, limit=5) == 0
    assert api.call_count == 2  # neither looked up again


@respx.mock
async def test_lookups_are_capped_and_outages_cache_nothing(tmp_path, opened):  # noqa: F811
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN))
    api = respx.post(GAMES_URL).mock(return_value=httpx.Response(200, json=[]))
    covers = await opened(make(tmp_path))
    covers.igdb = igdb()
    games = [(f"Spiel {n}", "switch") for n in range(5)]
    await covers.resolve_games(games, limit=2)
    assert api.call_count == 2

    api.mock(return_value=httpx.Response(503))
    await covers.resolve_games([("Neu", "switch"), ("Neu 2", "switch")], limit=5)
    assert api.call_count == 3  # stopped at the first failure
    assert await covers.store.cache_get(game_cache_key("Neu", "switch")) is None


@respx.mock
async def test_game_keys_kick_a_background_lookup(tmp_path, opened):  # noqa: F811
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=TOKEN))
    respx.post(GAMES_URL).mock(
        return_value=httpx.Response(200, json=[game("Pikmin 4", [SWITCH], "co4")])
    )
    respx.get(IMAGE_URL.format(image_id="co4")).mock(
        return_value=httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
    )
    covers = await opened(make(tmp_path))
    covers.igdb = igdb()
    assert await covers.game_keys([("Pikmin 4", "switch")]) == {}  # unknown: kicked
    await covers._game_task
    assert await covers.game_keys([("Pikmin 4", "switch")]) == {("Pikmin 4", "switch"): "igdb-co4"}


async def test_cover_route_rejects_bad_game_keys(tmp_path, opened):  # noqa: F811
    covers = await opened(make(tmp_path))
    covers.igdb = igdb()
    for bad in ("igdb-../x", "igdb-", "igdb-CO4", "igdb-co4.img"):
        assert await covers.image(bad) is None


# ---------------------------------------------------------------------- web pages


class FakeIgdb:
    """Stands in for books.Igdb in the web app (no HTTP)."""

    enabled = True

    def __init__(self) -> None:
        self.lookups: list[tuple[str, str]] = []

    async def find_cover(self, title, platform):
        self.lookups.append((title, platform))
        return GameMatch(1, "Neva", "coneva") if title == "Neva" else None

    async def fetch_image(self, image_id):
        return Cover(JPEG, "image/jpeg", "igdb") if image_id == "coneva" else None

    async def aclose(self) -> None:
        pass


def test_games_page_shows_igdb_covers(tmp_path):
    with web_client(tmp_path, preferred_branches="Wasserturm") as web:
        fake = FakeIgdb()
        web.app.state.covers.igdb = fake  # type: ignore[attr-defined]
        games = web.app.state.games  # type: ignore[attr-defined]
        rows = [
            {"item_id": "AK35347153", "title": "Neva", "platform": "switch", "available": True},
            {"item_id": "AK2", "title": "Nichts", "platform": "switch", "available": True},
        ]
        web.portal.call(games.store.games_upsert, WASSERTURM, rows, time.time())  # type: ignore[attr-defined]
        login(web, "/web/games")
        page = web.get("/web/games").text  # starts the lookup in the background
        for _ in range(200):  # background task; generous for slow CI
            if "/web/cover/igdb-coneva" in page:
                break
            time.sleep(0.05)
            page = web.get("/web/games").text
        assert 'src="/web/cover/igdb-coneva?missing=404"' in page
        assert page.count("/web/cover/igdb-") == 1  # "Nichts" keeps its tile
        assert "Game covers: IGDB.com" in page
        assert sorted(fake.lookups) == [("Neva", "switch"), ("Nichts", "switch")]  # once each
        r = web.get("/web/cover/igdb-coneva")
        assert r.status_code == 200 and r.content == JPEG
        assert web.get("/web/cover/igdb-nothing", params={"missing": "404"}).status_code == 404


def test_wishlist_shows_igdb_cover_for_a_game(tmp_path):
    with web_client(tmp_path) as web:
        web.app.state.covers.igdb = FakeIgdb()  # type: ignore[attr-defined]
        service = web.app.state.service  # type: ignore[attr-defined]
        web.portal.call(
            lambda: service.wishlist_add("AK35347153", "martin", title="Neva : [Nintendo Switch]")
        )
        login(web, "/web/wishlist")
        page = web.get("/web/wishlist", params={"view": "cards"}).text
        for _ in range(200):
            if "/web/cover/igdb-coneva" in page:
                break
            time.sleep(0.05)
            page = web.get("/web/wishlist").text
        assert "/web/cover/igdb-coneva" in page


def test_games_page_without_igdb_has_no_credit(tmp_path):
    with web_client(tmp_path) as web:
        login(web, "/web/games")
        assert "IGDB" not in web.get("/web/games").text
