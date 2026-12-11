"""End-to-end flows of VoebbClient against recorded pages (no network)."""

from __future__ import annotations

from urllib.parse import parse_qsl

import httpx
import pytest
import respx

from voebb import AuthError, Credentials, Format, NetworkError, UnknownScope, VoebbClient
from voebb.session import START_URL

from .conftest import APP_URL, BASE, html

AUTHORIZE = f"{BASE}/oidcp/authorize?client_id=adis"
LOGINCHECK = f"{BASE}/oidcp/logincheck"
AFTER_LOGIN = f"{APP_URL}?login=done"


def page(name: str) -> httpx.Response:
    return httpx.Response(200, html=html(name))


def form_of(request: httpx.Request) -> list[tuple[str, str]]:
    return parse_qsl(request.content.decode(), keep_blank_values=True)


@pytest.fixture
def client(throttle):
    return VoebbClient(throttle, Credentials("123456789", "secret"))


@respx.mock
async def test_login_and_read_account(client, throttle):
    respx.get(START_URL).mock(return_value=page("start.html"))
    app_posts = respx.post(APP_URL).mock(
        side_effect=[
            httpx.Response(302, headers={"Location": AUTHORIZE}),  # *SBK -> OIDC login
            page("loans.html"),  # *SZA
        ]
    )
    respx.get(AUTHORIZE).mock(return_value=page("login.html"))
    login = respx.post(LOGINCHECK).mock(
        return_value=httpx.Response(303, headers={"Location": AFTER_LOGIN})
    )
    respx.get(AFTER_LOGIN).mock(return_value=page("account_with_loans.html"))

    account = await client.account()

    assert account.summary.loans == 5
    assert len(account.loans) == 5
    assert account.next_due is not None
    sent = dict(form_of(login.calls.last.request))
    assert sent["L#AUSW"] == "123456789"
    assert sent["LPASSW"] == "secret"
    nav = dict(form_of(app_posts.calls[0].request))
    assert nav["selected"] == "ZTEXT       *SBK"
    assert nav["keyCode"] == "0"
    # start + *SBK(+redirect) + login(+redirect) + *SZA = 6 real hits
    assert throttle.stats().used == 6


@respx.mock
async def test_reused_session_costs_two_requests_and_renew_check(client, throttle):
    respx.get(START_URL).mock(return_value=page("start.html"))
    app_posts = respx.post(APP_URL).mock(
        side_effect=[
            httpx.Response(302, headers={"Location": AUTHORIZE}),
            page("loans.html"),
            # second call reuses the session:
            page("account_with_loans.html"),  # *SBK
            page("loans.html"),  # *SZA
            page("renew_check.html"),  # "Markierte Medien verlängerbar?"
        ]
    )
    respx.get(AUTHORIZE).mock(return_value=page("login.html"))
    respx.post(LOGINCHECK).mock(return_value=httpx.Response(303, headers={"Location": AFTER_LOGIN}))
    respx.get(AFTER_LOGIN).mock(return_value=page("account_with_loans.html"))

    await client.account()
    used = throttle.stats().used
    results = await client.renew(["00000000011", "00000000013"], check_only=True)

    assert throttle.stats().used - used == 3  # *SBK, *SZA, check
    by_code = {r.barcode: r for r in results}
    assert by_code["00000000011"].success is True
    assert by_code["00000000013"].success is False
    assert all(r.checked_only for r in results)
    posted = form_of(app_posts.calls.last.request)
    assert ("$RTable_checkbox[]", "CheckCell") in posted
    assert ("$Button$2", "pressed") in posted  # first "verlängerbar?" button
    assert ("source", "$B") in posted
    assert sum(1 for k, _ in posted if k == "source") == 1  # control overrides form field


@respx.mock
async def test_rejected_login_raises_auth_error_without_retry(client):
    respx.get(START_URL).mock(return_value=page("start.html"))
    respx.post(APP_URL).mock(return_value=httpx.Response(302, headers={"Location": AUTHORIZE}))
    respx.get(AUTHORIZE).mock(return_value=page("login.html"))
    login = respx.post(LOGINCHECK).mock(return_value=page("login.html"))

    with pytest.raises(AuthError):
        await client.account()
    assert login.call_count == 1


@respx.mock
async def test_navigation_is_retried_but_counted(throttle, monkeypatch):
    monkeypatch.setattr("voebb.session.asyncio.sleep", _instant)
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(side_effect=[httpx.Response(503), page("start.html")])
    respx.post(APP_URL).mock(
        return_value=httpx.Response(200, text="<html><body><ul></ul></body></html>")
    )
    results = await client.search("kafka")
    assert results == []
    assert throttle.stats().used >= 3  # failed start + start + search
    await client.aclose()


@respx.mock
async def test_forbidden_is_not_retried(throttle):
    client = VoebbClient(throttle)
    route = respx.get(START_URL).mock(return_value=httpx.Response(403))
    with pytest.raises(NetworkError):
        await client.search("kafka")
    assert route.call_count == 1
    assert throttle.stats().consecutive_failures == 1


@respx.mock
async def test_search_returns_parsed_hits(throttle):
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    search = respx.post(APP_URL).mock(return_value=page("search.html"))
    results = await client.search("Kafka Verwandlung", limit=2)
    assert len(results) == 2
    assert results[0].item_id == "AK03318824"
    sent = dict(form_of(search.calls.last.request))
    assert sent["$Autosuggest"] == "Kafka Verwandlung"
    assert sent["$Button"] == "Suchen"


async def _instant(_: float) -> None:
    return None


WASSERTURM = "Pankow: Bibliothek am Wasserturm"


@respx.mock
async def test_scoped_game_search_follows_next_page(throttle):
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    posts = respx.post(APP_URL).mock(
        side_effect=[
            page("games_switch.html"),  # search
            page("games_switch.html"),  # Medienart filter
            page("games_switch_p2.html"),  # 'nächster'
        ]
    )
    results = await client.search(
        "Nintendo Switch", [Format.CONSOLE_GAME], limit=100, scope=WASSERTURM, max_pages=2
    )
    assert [r.position for r in results] == list(range(1, 45))
    search, filtering, nxt = (dict(form_of(c.request)) for c in posts.calls)
    assert search["$Select"] == WASSERTURM
    assert search["$Autosuggest"] == "Nintendo Switch"
    assert "$CbTree_text" in filtering
    assert nxt["$Toolbar_3.x"] and nxt["$Toolbar_3.y"]
    assert throttle.stats().used == 4  # start + 3 POSTs (redirects not mocked)

    # the result page keeps the scope selected: an unscoped search resets it to "all"
    posts.side_effect = [page("search.html")]
    await client.search("Kafka")
    assert dict(form_of(posts.calls.last.request))["$Select"] == "Überall suchen"


@respx.mock
async def test_unknown_scope_is_refused_before_searching(throttle):
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    posts = respx.post(APP_URL).mock(return_value=page("games_switch.html"))
    with pytest.raises(UnknownScope):
        await client.search("Nintendo Switch", scope="Atlantis: Bibliothek")
    assert not posts.called
    assert WASSERTURM in await client.search_scopes()  # reuses the open start page
    assert throttle.stats().used == 1


@respx.mock
async def test_cover_image(throttle):
    client = VoebbClient(throttle)
    jpeg = b"\xff\xd8\xff" + b"0" * 2000
    respx.get(f"{BASE}/vlb/cover/5056635612175/s").mock(
        return_value=httpx.Response(200, content=jpeg, headers={"content-type": "image/jpeg"})
    )
    respx.get(f"{BASE}/vlb/cover/0000000000000/s").mock(return_value=httpx.Response(404))
    assert await client.cover_image("5056635612175") == (jpeg, "image/jpeg")
    assert await client.cover_image("0000000000000") is None
    assert throttle.stats().consecutive_failures == 0
    assert throttle.stats().used == 2


@respx.mock
async def test_branch_directory_clicks_kontakt(throttle):
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    posts = respx.post(APP_URL).mock(return_value=page("branch_directory.html"))
    branches = await client.branch_directory()
    assert len(branches) > 80 and posts.call_count == 1
    assert throttle.stats().used == 2  # start + click (redirect not mocked)
