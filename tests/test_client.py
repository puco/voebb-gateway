"""End-to-end flows of VoebbClient against recorded pages (no network)."""

from __future__ import annotations

from urllib.parse import parse_qsl

import httpx
import pytest
import respx

from voebb import (
    AdisError,
    AuthError,
    BudgetExhausted,
    Credentials,
    Format,
    NetworkError,
    OrderRefused,
    UnknownPickup,
    UnknownScope,
    VoebbClient,
)
from voebb.errors import OrderOutcomeUnknown
from voebb.session import START_URL, AdisSession, item_url

from .conftest import APP_URL, BASE, html

AUTHORIZE = f"{BASE}/oidcp/authorize?client_id=adis"
LOGINCHECK = f"{BASE}/oidcp/logincheck"
AFTER_LOGIN = f"{APP_URL}?login=done"


def page(name: str) -> httpx.Response:
    return httpx.Response(200, html=html(name))


def form_of(request: httpx.Request) -> list[tuple[str, str]]:
    return parse_qsl(request.content.decode(), keep_blank_values=True)


@respx.mock
async def test_redirect_requires_its_own_budget_slot(throttle):
    throttle.daily_budget = 1
    respx.get(START_URL).respond(302, headers={"Location": APP_URL})
    target = respx.get(APP_URL).mock(return_value=page("start.html"))
    session = AdisSession(throttle, user_agent="test")
    try:
        with pytest.raises(BudgetExhausted):
            await session.start()
        assert target.call_count == 0 and throttle.stats().used == 1
    finally:
        await session.aclose()


@respx.mock
async def test_non_idempotent_post_is_not_replayed_through_redirect(throttle):
    respx.post(LOGINCHECK).respond(307, headers={"Location": AFTER_LOGIN})
    target = respx.post(AFTER_LOGIN).respond(200)
    session = AdisSession(throttle, user_agent="test")
    try:
        with pytest.raises(NetworkError, match="non-idempotent"):
            await session._request("POST", LOGINCHECK, data=[("test", "1")], idempotent=False)
        assert target.call_count == 0 and throttle.stats().used == 1
    finally:
        await session.aclose()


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
    assert throttle.stats().latency_samples == 1  # an answer, even an error, has a duration


@respx.mock
async def test_answered_requests_report_their_duration(throttle):
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    respx.post(APP_URL).mock(return_value=page("search.html"))
    await client.search("kafka")
    stats = throttle.stats()
    assert stats.latency_samples == 2  # start page + search
    assert stats.latency_median is not None and 0 <= stats.latency_p95 < 5
    await client.aclose()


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
    results, total = await client.search_counted(
        "Nintendo Switch", [Format.CONSOLE_GAME], limit=100, scope=WASSERTURM, max_pages=2
    )
    assert [r.position for r in results] == list(range(1, 45))
    assert total == 132  # VÖBB's hit count: the scan read 2 of 6 pages (games index)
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
async def test_search_page_continues_on_the_open_result_list(throttle):
    """'Show more': page 2 right after page 1 is one 'nächster' click (2 requests)."""
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    posts = respx.post(APP_URL).mock(
        side_effect=[page("games_switch.html"), page("games_switch_p2.html")]
    )
    first = await client.search("Nintendo Switch", limit=50)
    assert [r.position for r in first] == list(range(1, 23))
    assert client.search_page_cost("Nintendo  switch", number=2) == 2  # same search
    assert client.search_page_cost("Nintendo Switch", number=3) == 7  # not on page 2
    assert client.search_page_cost("Zelda", number=2) == 5
    used = throttle.stats().used
    second = await client.search_page("Nintendo Switch", number=2)
    assert [r.position for r in second] == list(range(23, 45))
    assert dict(form_of(posts.calls.last.request))["$Toolbar_3.x"]
    assert throttle.stats().used == used + 1  # one POST (its redirect is not mocked)
    assert posts.call_count == 2


@respx.mock
async def test_search_page_walks_again_when_the_session_moved_on(throttle):
    client = VoebbClient(throttle)
    respx.get(item_url(ITEM)).mock(return_value=page("item.html"))  # before the start URL
    respx.get(START_URL).mock(return_value=page("start.html"))
    posts = respx.post(APP_URL).mock(
        side_effect=[
            page("games_switch.html"),  # first search
            page("games_switch.html"),  # search again (the item page replaced the list)
            page("games_switch_p2.html"),  # 'nächster'
        ]
    )
    await client.search("Nintendo Switch")
    await client.get_item(ITEM)  # the session now shows an item page
    assert client.search_page_cost("Nintendo Switch", number=2) == 5
    second = await client.search_page("Nintendo Switch", number=2)
    assert [r.position for r in second] == list(range(23, 45))
    search, nxt = (dict(form_of(c.request)) for c in posts.calls[1:])
    assert search["$Autosuggest"] == "Nintendo Switch" and "$Toolbar_3.x" in nxt


@respx.mock
async def test_search_page_past_the_end_is_empty(throttle):
    client = VoebbClient(throttle)
    respx.get(START_URL).mock(return_value=page("start.html"))
    respx.post(APP_URL).mock(return_value=page("search.html"))  # no 'nächster' button
    await client.search("Kafka")
    assert await client.search_page("Kafka", number=2) == []
    assert respx.calls.call_count == 2  # nothing to click: no request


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


# ------------------------------------------------------------------------- orders

ITEM = "AK03318824"
AGB = "ZLB: Amerika-Gedenkbibliothek (AGB)"


def step_page(heading: str, body: str, buttons: tuple[str, ...] = ()) -> httpx.Response:
    """A minimal aDIS page for steps not captured live yet (after 'Weiter')."""
    inputs = "".join(
        f'<input type="submit" name="$Button${i}" value="{b}">' for i, b in enumerate(buttons)
    )
    return httpx.Response(
        200,
        html=f"""<html><head><title>Katalog</title></head><body><main>
        <form name="Form0" method="post" action="/aDISWeb/_testsessiontoken0000000000000000/app">
        <input type="hidden" name="identity" value="x"><input type="hidden" name="requestCount" value="9">
        <h1><span class="invisible">Aktuelle Seite: </span>{heading}</h1>{body}{inputs}
        <input type="submit" name="$Button" value="Suchen">
        <input type="button" name="SUO1_AUTHFU_1" value="Abmelden">
        </form></main></body></html>""",
    )


def mock_order_form(app_posts_after: list[httpx.Response]) -> tuple[respx.Route, respx.Route]:
    """item page -> 'Bestellen/Vormerken' -> OIDC login -> 'Bestellvorgang' (as seen live)."""
    from voebb.session import item_url

    respx.get(item_url(ITEM)).mock(return_value=page("item.html"))
    app_posts = respx.post(APP_URL).mock(
        side_effect=[httpx.Response(302, headers={"Location": AUTHORIZE}), *app_posts_after]
    )
    respx.get(AUTHORIZE).mock(return_value=page("login.html"))
    login = respx.post(LOGINCHECK).mock(
        return_value=httpx.Response(303, headers={"Location": AFTER_LOGIN})
    )
    respx.get(AFTER_LOGIN).mock(return_value=page("order_form.html"))
    return app_posts, login


@respx.mock
async def test_order_dry_run_stops_on_the_form(client, throttle):
    app_posts, login = mock_order_form([])

    preview = await client.order(ITEM, "amerika-gedenkbibliothek", confirm=False)

    assert preview.placed is False and preview.title == "Franz Kafka, Die Verwandlung"
    assert preview.pickup_branch == AGB and AGB in preview.pickup_options
    assert "Bereitstellung" in preview.message
    assert app_posts.call_count == 1  # only 'Bestellen/Vormerken' - never 'Weiter'
    assert ("$Button$1", "Bestellen/Vormerken") in form_of(app_posts.calls[0].request)
    assert login.call_count == 1
    # item, click(+redirect to OIDC), login(+redirect) -> form; live 8 (the permalink and the
    # OIDC callback redirect once more)
    assert throttle.stats().used == 5


@respx.mock
async def test_order_confirm_sends_weiter_once_without_express(client):
    app_posts, _ = mock_order_form(
        [
            step_page("Bestellung", "<p>Ihre Bestellung wurde erfolgreich ausgeführt.</p>"),
            page("account_with_loans.html"),  # *SBK: counters
        ]
    )

    placed = await client.order(ITEM, AGB, confirm=True)

    assert placed.placed is True and "erfolgreich" in placed.message
    assert placed.summary is not None and placed.summary.loans == 5
    sent = form_of(app_posts.calls[1].request)
    assert (("$Select", AGB) in sent) and (("$Button", "Weiter") in sent)
    assert ("$Select$0", "Ja") in sent  # notification stays on
    assert not any(k.startswith("$Checkbox") for k, _ in sent)  # never express
    assert app_posts.call_count == 3


@respx.mock
async def test_order_post_is_never_retried(client):
    app_posts, _ = mock_order_form([httpx.Response(503)])

    with pytest.raises(OrderOutcomeUnknown):
        await client.order(ITEM, AGB, confirm=True)
    assert app_posts.call_count == 2  # the click + ONE 'Weiter'


@respx.mock
async def test_order_unknown_further_step_clicks_nothing_more(client):
    app_posts, _ = mock_order_form(
        [step_page("Bestellvorgang", "<p>Bitte bestätigen Sie.</p>", ("Bestellen", "Zurück"))]
    )

    with pytest.raises(AdisError, match="further order step"):
        await client.order(ITEM, AGB, confirm=True)
    assert app_posts.call_count == 2


@respx.mock
async def test_order_form_again_is_a_refusal(client):
    mock_order_form([page("order_form.html")])

    with pytest.raises(OrderRefused):
        await client.order(ITEM, AGB, confirm=True)


@respx.mock
async def test_order_unknown_pickup_is_refused_before_weiter(client):
    app_posts, _ = mock_order_form([httpx.Response(302, headers={"Location": AUTHORIZE})])

    with pytest.raises(UnknownPickup):
        await client.order(ITEM, "Kinder- und Jugendbibliothek", confirm=True)
    with pytest.raises(UnknownPickup, match="several"):
        await client.order(ITEM, "Pankow", confirm=False)
    assert all(("$Button", "Weiter") not in form_of(call.request) for call in app_posts.calls)
