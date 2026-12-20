"""Web app (/web): OIDC login with a fake Pocket ID client, session, CSRF, pages."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import urllib.parse
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from starlette.responses import RedirectResponse

from books import BookInfo, BookLookup, Cover
from gateway.app import build_service, create_app
from gateway.config import ConfigError, Settings
from gateway.covers import CoverService
from gateway.discovery import DiscoveryService
from gateway.pickup import split_available
from voebb import CircuitOpen, NetworkError, Throttle

from .test_accounts import ENV
from .test_covers import ISBN, JPEG, FakeDiscovery
from .test_gateway import JANUSZ, TOKEN, WASSERTURM, FakeClient, PagedClient

SECRET = "s" * 40


class FakePocketId:
    """Stands in for Authlib's registered client."""

    def __init__(self) -> None:
        self.claims = {"sub": "u1", "name": "Mama", "email": "m@example.org", "groups": ["voebb"]}

    async def authorize_redirect(self, request, redirect_uri):
        request.session["_state_test"] = {"redirect_uri": redirect_uri}
        return RedirectResponse(
            f"https://id.example.org/authorize?redirect_uri={redirect_uri}", 302
        )

    async def authorize_access_token(self, request):
        return {"access_token": "x", "userinfo": dict(self.claims)}

    async def userinfo(self, token):
        return {}


KAFKA = BookInfo(
    title="Die Verwandlung",
    authors=("Franz Kafka",),
    isbn="9783580633257",
    isbns=("9783580633257",),
    year=2002,
    subjects=("Erzählung",),
    description="Gregor Samsa wacht eines Morgens auf.",
)


class FakeProvider:
    """Metadata provider without network."""

    name = "fake"

    def __init__(self) -> None:
        self.searches: list[dict] = []

    async def by_isbn(self, isbn):
        return KAFKA if isbn in KAFKA.isbns else None

    async def search(self, **criteria):
        self.searches.append(criteria)
        return [KAFKA] if "kafka" in str(criteria).casefold() or criteria.get("subject") else []


class FakeFetcher:
    """Cover source without network: only ISBN has a cover."""

    async def fetch(self, isbn):
        return Cover(JPEG, "image/jpeg", "test") if isbn == ISBN else None

    async def aclose(self):
        pass


class FakeOAuth:
    def __init__(self) -> None:
        self.pocketid = FakePocketId()


def web_settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "api_token": TOKEN,
        "accounts": "martin,anna",
        "account_env": ENV,
        "data_dir": tmp_path,
        "poller_enabled": False,
        "oidc_issuer": "https://id.example.org",
        "oidc_client_id": "voebb",
        "web_public_url": "http://testserver",  # TestClient speaks http: no Secure cookie
        "web_session_secret": SECRET,
        **overrides,
    }
    return Settings(**values)


@pytest.fixture
def web(tmp_path):
    with web_client(tmp_path) as client:
        yield client


@contextlib.contextmanager
def web_client(tmp_path, client_cls=FakeClient, **overrides):
    settings = web_settings(tmp_path, **overrides)
    throttle = Throttle(daily_budget=50, state_file=settings.throttle_state_path)
    fakes = {"martin": client_cls(throttle), "anna": client_cls(throttle)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    oauth = FakeOAuth()
    discovery = FakeDiscovery(
        [BookInfo(title="Der lange Wintertag", authors=("Erika Beispiel",), isbn=ISBN)]
    )
    covers = CoverService(settings, service, discovery, FakeFetcher())  # type: ignore[arg-type]
    discovery_service = DiscoveryService(settings, service, BookLookup([FakeProvider()]))
    app = create_app(
        settings, service=service, oauth=oauth, covers=covers, discovery=discovery_service
    )
    with TestClient(app, follow_redirects=False) as client:
        client.fakes = fakes  # type: ignore[attr-defined]
        client.oauth = oauth  # type: ignore[attr-defined]
        yield client


def login(client: TestClient, next_url: str = "/web/") -> None:
    r = client.get("/web/login", params={"next": next_url})
    assert r.status_code == 302 and r.headers["location"].startswith("https://id.example.org/")
    assert "redirect_uri=http://testserver/web/auth/callback" in r.headers["location"]
    r = client.get("/web/auth/callback", params={"code": "c", "state": "s"})
    assert r.status_code == 303, r.text


def csrf(client: TestClient, path: str = "/web/") -> str:
    match = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


# ------------------------------------------------------------------ config


def test_web_needs_session_secret_and_public_url(tmp_path):
    with pytest.raises(ConfigError, match="VOEBB_WEB_SESSION_SECRET") as info:
        web_settings(tmp_path, web_session_secret="short", web_public_url="")
    assert "VOEBB_WEB_PUBLIC_URL" in str(info.value)


def test_web_is_off_without_oidc(tmp_path):
    settings = Settings(_env_file=None, api_token=TOKEN, data_dir=tmp_path, poller_enabled=False)
    with TestClient(create_app(settings), follow_redirects=False) as client:
        assert client.get("/web/").status_code == 404
        assert client.get("/").status_code == 404


# ------------------------------------------------------------------- login


def test_pages_redirect_to_login(web):
    assert web.get("/").headers["location"] == "/app/"  # the new app (its data needs the login)
    r = web.get("/web/search", params={"q": "kafka"})
    assert r.status_code == 303
    assert r.headers["location"] == "/web/login?next=/web/search%3Fq%3Dkafka"


def test_login_then_dashboard_shows_every_card(web):
    login(web)
    r = web.get("/web/")
    assert r.status_code == 200
    assert "Martin" in r.text and "Anna" in r.text and "Mama" in r.text
    assert web.fakes["anna"].calls == {"account": 1}


def test_login_returns_to_the_requested_page_but_never_off_site(web):
    web.get("/web/login", params={"next": "/web/wishlist"})
    r = web.get("/web/auth/callback")
    assert r.headers["location"] == "/web/wishlist"
    for evil in ("https://evil.example/web/", "//evil.example/web/", "/mcp"):
        web.get("/web/login", params={"next": evil})
        assert web.get("/web/auth/callback").headers["location"] == "/web/"


def test_user_outside_the_group_is_refused(web):
    web.oauth.pocketid.claims["groups"] = ["family"]
    web.get("/web/login")
    r = web.get("/web/auth/callback")
    assert r.status_code == 403 and "voebb" in r.text
    assert web.get("/web/").status_code == 303  # still not logged in


def test_session_cookie_is_scoped_and_http_only(web):
    login(web)
    cookie = next(c for c in web.cookies.jar if c.name == "voebb_web")
    assert cookie.path == "/web"
    assert cookie.has_nonstandard_attr("HttpOnly") or "httponly" in str(cookie._rest).lower()


def test_session_does_not_open_the_api(web):
    login(web)
    assert web.get("/api/v1/status").status_code == 401  # API stays bearer-only


# ----------------------------------------------------------- forms & pages


def test_post_without_csrf_token_is_refused(web):
    login(web)
    r = web.post("/web/renew", data={"account": "anna", "barcodes": ["00000000011"]})
    assert r.status_code == 403
    assert "renew" not in web.fakes["anna"].calls


def test_renew_check_then_confirm(web):
    login(web)
    token = csrf(web)
    r = web.post("/web/renew/check", data={"csrf": token, "account": "martin"})
    assert r.status_code == 200 and "Nothing has changed yet" in r.text
    r = web.post(
        "/web/renew", data={"csrf": token, "account": "martin", "barcodes": ["00000000011"]}
    )
    assert r.status_code == 303
    assert web.fakes["martin"].calls["renew"] == 2  # the check + the real renewal


def test_renew_switch_off_is_respected(web):
    login(web)
    token = csrf(web)
    r = web.post("/web/renew/check", data={"csrf": token, "account": "anna"})
    assert "switched off" in r.text  # the check works, the button is not offered
    r = web.post("/web/renew", data={"csrf": token, "account": "anna", "barcodes": ["1"]})
    assert r.status_code == 502 and "disabled" in r.text
    assert web.fakes["anna"].calls["renew"] == 1  # only the check reached VÖBB


def test_error_page_try_again_reloads_a_get(web):
    login(web)
    for fake in web.fakes.values():
        fake.fail_with = NetworkError("GET https://www.voebb.de/x -> HTTP 503")
    r = web.get("/web/search", params={"q": "kafka nix"})
    assert r.status_code == 502
    assert "voebb.de is not answering right now" in r.text
    assert "usually back within a few minutes" in r.text
    assert 'href="/web/search?q=kafka+nix" data-retry' in r.text  # Try again = same URL
    assert "data-history-back" in r.text  # Go back stays


def test_error_page_says_when_live_lookups_resume(web):
    login(web)
    until = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=20)
    for fake in web.fakes.values():
        fake.fail_with = CircuitOpen("paused", retry_at=until)
    r = web.get("/web/search", params={"q": "kafka"}, headers={"Accept-Language": "de"})
    assert r.status_code == 502 and "pausieren die Live-Abfragen eine Weile" in r.text
    local = until.astimezone(ZoneInfo("Europe/Berlin"))
    assert f"{local:%H:%M}" in r.text


def test_error_page_after_a_post_goes_back_to_the_form_page(web):
    login(web)
    token = csrf(web)
    data = {"csrf": token, "account": "anna", "barcodes": ["1"]}
    r = web.post("/web/renew", data=data, headers={"Referer": "http://testserver/web/?due=week"})
    assert r.status_code == 502 and 'href="/web/?due=week" data-retry' in r.text
    # a foreign Referer is ignored: the form's next or the overview, never off-site
    r = web.post("/web/renew", data=data, headers={"Referer": "https://evil.example/web/x"})
    assert 'href="/web/" data-retry' in r.text
    r = web.post("/web/read", data={"csrf": token, "account": "nobody", "next": "/web/reading"})
    assert r.status_code == 502 and 'href="/web/reading" data-retry' in r.text


def test_search_item_and_wishlist(web):
    login(web)
    r = web.get("/web/search", params={"q": "kafka"})
    assert r.status_code == 200 and "/web/item/AK03318824" in r.text
    r = web.get("/web/item/AK1", params={"account": "anna"})
    assert r.status_code == 200 and "Janusz-Korczak" in r.text
    token = csrf(web, "/web/item/AK1")
    r = web.post(
        "/web/wishlist",
        data={"csrf": token, "item_id": "AK1", "account": "anna", "title": "Die Verwandlung"},
    )
    assert r.status_code == 303
    page = web.get("/web/wishlist").text
    assert "Die Verwandlung" in page
    page = web.get("/web/wishlist", params={"view": "cards"}).text
    assert 'class="wcard' in page and "Die Verwandlung" in page and "Remove" in page
    assert 'class="wcard' in web.get("/web/wishlist").text  # remembered


def test_search_results_have_wishlist_buttons_and_a_cards_view(web):
    login(web)
    r = web.get("/web/search", params={"q": "kafka"})
    assert 'name="item_id" value="AK03318824"' in r.text and 'class="wish-btn"' in r.text
    web.get("/web/who", params={"account": "martin", "next": "/web/search?q=kafka"})
    token = csrf(web, "/web/search?q=kafka")
    r = web.post(
        "/web/wishlist",
        data={
            "csrf": token,
            "item_id": "AK03318824",
            "account": "martin",
            "title": "Der Process",
            "next": "/web/search?q=kafka",
        },
    )
    assert r.status_code == 303 and r.headers["location"] == "/web/search?q=kafka"
    r = web.get("/web/search", params={"q": "kafka", "view": "cards"})
    assert 'class="hit-grid"' in r.text and "Watching" in r.text and "wish is-on" in r.text
    r = web.get("/web/search", params={"q": "kafka"})  # the view is remembered
    assert 'class="hit-grid"' in r.text
    assert web.get("/web/cover/9780000000002", params={"missing": "404"}).status_code == 404


def test_wishlist_heart_swaps_itself_with_htmx(web):
    login(web)
    token = csrf(web, "/web/search?q=kafka")
    data = {"csrf": token, "item_id": "AK1", "account": "anna", "title": "Die Verwandlung"}
    r = web.post("/web/wishlist", data={**data, "look": "icon"}, headers={"HX-Request": "true"})
    assert r.status_code == 200 and "<html" not in r.text  # only the button, no redirect
    assert "wish is-on look-icon" in r.text and "Watching" in r.text
    page = web.get("/web/wishlist").text
    assert "Die Verwandlung" in page and 'class="flash' not in page  # no flash for htmx
    r = web.post(
        "/web/wishlist/book",
        data={"csrf": token, "account": "anna", "isbn": KAFKA.isbn, "title": "Die Verwandlung"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200 and "wish is-on look-row" in r.text


def test_games_get_no_read_button_and_a_platform_badge(web):
    from voebb.models import SearchResult

    async def search(query, formats=None, limit=20):
        return [
            SearchResult(
                1, "Pikmin 4 : [Nintendo Switch]", item_id="AK9", media_type="Konsolenspiel"
            ),
            SearchResult(2, "Die Verwandlung", item_id="AK1", media_type="Buch"),
        ]

    for fake in web.fakes.values():
        fake.search = search  # type: ignore[method-assign]
    login(web)
    page = web.get("/web/search", params={"q": "pikmin", "view": "cards"}).text
    assert 'class="platform-badge switch on-cover"' in page and ">Switch<" in page
    assert page.count('action="/web/read"') == 1  # the book only, not the game
    page = web.get("/web/search", params={"q": "pikmin", "view": "list"}).text
    assert page.count('action="/web/read"') == 1


def test_item_page_lists_copies_of_your_libraries_first(tmp_path):
    with web_client(tmp_path, preferred_branches="Pankow") as client:
        login(client)
        page = client.get("/web/item/AK03318824").text
        assert "Janusz-Korczak" in page and "Philipp-Schaeffer" not in page.split("copy-table")[1]
        assert "/web/trip?branch=Pankow" in page  # Plan a visit: the library with a copy
        page = client.get("/web/item/AK03318824", params={"copies": "all"}).text
        rows = page.split("copy-table")[1]
        assert rows.index("Janusz-Korczak") < rows.index("Philipp-Schaeffer")
        assert "lent until" in rows


def test_book_page_loads_more_like_this_lazily(web):
    login(web)
    page = web.get("/web/book", params={"isbn": KAFKA.isbn}).text
    assert 'hx-get="/web/discover?similar=' in page
    strip = web.get("/web/discover", params={"similar": KAFKA.isbn, "part": "strip"}).text
    assert "<html" not in strip  # the strip only (empty here: the fake knows one book)


def test_unknown_account_shows_an_error_page(web):
    login(web)
    r = web.get("/web/item/AK1", params={"account": "bob"})
    assert r.status_code == 502 and "unknown account" in r.text


def test_logout_ends_the_session(web):
    login(web)
    r = web.post("/web/logout", data={"csrf": csrf(web)})
    assert r.status_code == 200 and "Logged out" in r.text
    assert web.get("/web/").status_code == 303


# ------------------------------------------------------------------ covers


def test_cover_needs_login(web):
    assert web.get(f"/web/cover/{ISBN}").status_code == 303


def test_dashboard_shows_covers_once_resolved(web):
    login(web)
    page = web.get("/web/").text  # starts the metadata lookup in the background
    for _ in range(200):  # background task; generous for slow CI
        if f'src="/web/cover/{ISBN}"' in page:
            break
        time.sleep(0.05)
        page = web.get("/web/").text
    assert f'src="/web/cover/{ISBN}"' in page
    assert "cover-ph" in page  # loans without a known edition keep a placeholder

    r = web.get(f"/web/cover/{ISBN}")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.content == JPEG and "private" in r.headers["cache-control"]
    r = web.get("/web/cover/9783000000024")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert web.get("/web/cover/..%2F..%2Fetc%2Fpasswd").status_code in (200, 404)
    assert b"root:" not in web.get("/web/cover/..%2F..%2Fetc%2Fpasswd").content


# ---------------------------------------------------------------- discover


def test_discover_search_costs_no_voebb_requests(web):
    login(web)
    r = web.get("/web/discover", params={"author": "Kafka"})
    assert r.status_code == 200 and "Die Verwandlung" in r.text
    assert "/web/book?isbn=9783580633257" in r.text
    assert f'src="/web/cover/{KAFKA.isbn}?missing=404"' in r.text  # no placeholder over the jacket
    assert 'class="jacket" style="--jacket: #' in r.text  # under it: a cloth jacket with the title
    assert "search" not in web.fakes["martin"].calls  # metadata only


def test_book_page_checks_voebb_once(web):
    login(web)
    r = web.get("/web/book", params={"isbn": KAFKA.isbn})
    assert r.status_code == 200
    assert "Gregor Samsa" in r.text and "this edition" in r.text
    assert "/web/item/AK03318824" in r.text
    calls = dict(web.fakes["martin"].calls)
    assert calls["search"] == 1  # one catalogue search (cached after)
    assert calls.get("item", 0) <= 2  # at most BOOK_ITEM_CHECKS available matches opened
    web.get("/web/book", params={"isbn": KAFKA.isbn})
    assert web.fakes["martin"].calls == calls  # all cached on the second view


def test_book_page_needs_isbn_or_title(web):
    login(web)
    r = web.get("/web/book")
    assert r.status_code == 502 and "ISBN or a title" in r.text


def test_follow_and_unfollow_author(web):
    login(web)
    token = csrf(web, "/web/discover")
    assert web.post("/web/authors", data={"account": "anna", "name": "Kafka"}).status_code == 403
    r = web.post("/web/authors", data={"csrf": token, "account": "anna", "name": " Franz  Kafka "})
    assert r.status_code == 303
    page = web.get("/web/discover").text
    assert "now follows Franz Kafka" in page and 'value="Franz Kafka"' in page
    r = web.post(
        "/web/authors/remove", data={"csrf": token, "account": "anna", "name": "Franz Kafka"}
    )
    assert r.status_code == 303
    assert 'value="Franz Kafka"' not in web.get("/web/discover").text


# --------------------------------------------------------------- languages


def test_language_from_browser_then_switcher(web):
    login(web)
    r = web.get("/web/", headers={"Accept-Language": "de-DE,de;q=0.9"})
    assert '<html lang="de">' in r.text and "Ausleihen" in r.text
    r = web.get("/web/lang/sk", params={"next": "/web/wishlist"})
    assert r.status_code == 303 and r.headers["location"] == "/web/wishlist"
    page = web.get("/web/wishlist", headers={"Accept-Language": "de"}).text
    assert '<html lang="sk">' in page and "Zoznam želaní" in page  # the choice beats the header
    assert (
        web.get("/web/lang/xx", params={"next": "https://evil.example"}).headers["location"]
        == "/web/"
    )


def test_flash_and_errors_are_translated(web):
    login(web)
    web.get("/web/lang/de")
    token = csrf(web, "/web/discover")
    web.post("/web/authors", data={"csrf": token, "account": "anna", "name": "Franz Kafka"})
    assert "folgt jetzt Franz Kafka" in web.get("/web/discover").text
    r = web.get("/web/book")
    assert r.status_code == 502 and "Bitte eine ISBN oder einen Titel angeben." in r.text


def test_switcher_works_without_login(web):
    r = web.get("/web/lang/de", params={"next": "/web/"})
    assert r.status_code == 303 and "voebb_lang=de" in r.headers["set-cookie"]
    assert "httponly" in r.headers["set-cookie"].lower()


# ------------------------------------------------------ no login (trusted LAN)

LAN = "http://voebb.lan:8080"


def lan_app(tmp_path, **overrides):
    values = {
        "oidc_issuer": "",
        "oidc_client_id": "",
        "web_no_login": True,
        "web_public_url": LAN,
        "public_hosts": "voebb.example.org",
        **overrides,
    }
    settings = web_settings(tmp_path, **values)
    throttle = Throttle(daily_budget=50, state_file=settings.throttle_state_path)
    fakes = {"martin": FakeClient(throttle), "anna": FakeClient(throttle)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    covers = CoverService(settings, service, FakeDiscovery(), FakeFetcher())  # type: ignore[arg-type]
    oauth = FakeOAuth() if settings.oidc_enabled else None
    return create_app(settings, service=service, covers=covers, oauth=oauth)


def lan_client(app, address="192.168.1.20", base_url=LAN):
    return TestClient(app, base_url=base_url, client=(address, 50000), follow_redirects=False)


def test_no_login_on_the_lan(tmp_path):
    with lan_client(lan_app(tmp_path)) as client:
        r = client.get("/web/")
        assert r.status_code == 200 and "Martin" in r.text and "Anna" in r.text
        assert "Home network" in r.text and "/web/logout" not in r.text
        # forms still need the CSRF token
        r = client.post("/web/renew", data={"account": "martin", "barcodes": ["1"]})
        assert r.status_code == 403
        assert client.get("/web/login").headers["location"] == "/web/"


@pytest.mark.parametrize(
    ("address", "base_url", "headers"),
    [
        ("192.168.1.20", "https://voebb.example.org", {}),  # tunnel hostname
        ("172.18.0.5", LAN, {"cf-connecting-ip": "8.8.8.8"}),  # via Cloudflare
        ("192.168.1.20", LAN, {"x-forwarded-for": "8.8.8.8"}),  # public proxy client
        ("8.8.8.8", LAN, {}),
        ("::ffff:8.8.8.8", LAN, {}),  # IPv4-mapped public address
        ("192.0.2.1", LAN, {}),  # documentation range: not a LAN  # public source address
        ("192.168.1.20", "http://other.example.net", {}),  # unexpected host
    ],
)
def test_no_login_refuses_anything_not_from_the_lan(tmp_path, address, base_url, headers):
    with lan_client(lan_app(tmp_path), address, base_url) as client:
        r = client.get("/web/", headers=headers)
        assert r.status_code == 403
        assert "Martin" not in r.text


def test_no_login_with_oidc_falls_back_to_login_from_outside(tmp_path):
    app = lan_app(tmp_path, oidc_issuer="https://id.example.org", oidc_client_id="voebb")
    with lan_client(app, "192.168.1.20", "https://voebb.example.org") as client:
        assert client.get("/web/").headers["location"].startswith("/web/login")
    with lan_client(app) as client:
        assert client.get("/web/").status_code == 200


@pytest.mark.parametrize(
    "url", ["https://voebb.example.org", "http://8.8.8.8:8080", "http://voebb.example.lan.evil.com"]
)
def test_no_login_refused_for_public_urls(tmp_path, url):
    with pytest.raises(ConfigError, match="VOEBB_WEB_NO_LOGIN"):
        web_settings(tmp_path, web_no_login=True, web_public_url=url)


def test_no_login_refused_when_lan_name_is_also_a_public_host(tmp_path):
    with pytest.raises(ConfigError, match="VOEBB_WEB_NO_LOGIN"):
        web_settings(tmp_path, web_no_login=True, web_public_url=LAN, public_hosts="voebb.lan")


def test_search_results_show_covers(web):
    login(web)
    page = web.get("/web/search", params={"q": "kafka"}).text
    assert 'src="/web/cover/9783580633257"' in page  # ISBN from the result list, no extra request
    assert web.fakes["martin"].calls == {"search": 1}


def test_favicon_is_public(web):
    r = web.get("/favicon.ico")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")


def test_overdue_loans_read_as_days_overdue(web):
    login(web)
    page = web.get("/web/").text
    assert "days overdue" in page  # fixture loans are long overdue
    assert not re.search(r"\(-\d+ d\)", page)  # no negative day counts
    page = web.get("/web/", headers={"Accept-Language": "sk"}).text
    assert "dní po termíne" in page


def test_status_page_renders(web):
    login(web)
    r = web.get("/web/status")
    assert r.status_code == 200 and "of 50" in r.text  # budget from the throttle
    assert "up for " in r.text and "no requests since the gateway started" in r.text


def test_status_page_after_a_real_request_shows_berlin_time(tmp_path):
    """The throttle reports the last request as a datetime (the store's times are
    timestamps): the page broke as soon as the poller had asked VÖBB once. Times are
    Berlin time even when the server runs on UTC, as the container does."""
    at = datetime(2026, 12, 14, 23, 5, tzinfo=UTC)  # 00:05 on the 15th in Berlin
    throttle = Throttle(daily_budget=50, now=lambda: at, sleep=_no_sleep, min_interval=0)

    async def one_request():
        async with throttle.slot():
            pass

    asyncio.run(one_request())
    with web_client(tmp_path) as web:
        login(web)
        for fake in web.fakes.values():
            fake.throttle = throttle
        web.app.state.service.throttle = throttle
        page = web.get("/web/status").text
    assert "<dd>15.12. 00:05</dd>" in page


async def _no_sleep(seconds: float) -> None:
    pass


def test_status_shows_uptime_and_voebb_latency(web):
    login(web)
    throttle = web.fakes["martin"].throttle
    for seconds in (0.2, 0.3, 0.4, 2.5):
        throttle.record_latency(seconds)
    page = web.get("/web/status").text
    assert "median 350 ms · p95 2.5 s" in page and "last 4 requests" in page
    page = web.get("/web/status", headers={"Accept-Language": "de"}).text
    assert "Median 350 ms · p95 2,5 s" in page and "läuft seit" in page
    status = web.get("/api/v1/status", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert status["latency_ms"] == {"median": 350, "p95": 2500, "samples": 4}
    assert status["uptime_seconds"] >= 0 and status["started_at"]


def test_wishlist_from_discover_finds_the_voebb_record(web):
    login(web)
    token = csrf(web, "/web/discover")
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert 'action="/web/wishlist/book"' in page
    r = web.post(
        "/web/wishlist/book",
        data={
            "csrf": token,
            "account": "anna",
            "isbn": KAFKA.isbn,
            "title": "Die Verwandlung",
            "author": "Franz Kafka",
            "next": "/web/discover?author=Kafka",
        },
    )
    assert r.status_code == 303 and r.headers["location"] == "/web/discover?author=Kafka"
    # the background lookup swaps the placeholder for the VÖBB record and checks it
    for _ in range(200):  # background task; generous for slow CI
        page = web.get("/web/wishlist").text
        # the record shows first, the availability check (item page) right after it
        found = "/web/item/AK03318824?account=anna" in page
        if found and web.fakes["martin"].calls.get("item"):
            break
        time.sleep(0.05)
    assert "/web/item/AK03318824?account=anna" in page
    # the first view after the POST also shows the flash "... - looking it up in VÖBB.";
    # a fresh view has only the rows
    assert "looking it up" not in web.get("/web/wishlist").text
    assert web.fakes["martin"].calls.get("search") == 1  # one catalogue search
    assert web.fakes["martin"].calls.get("item") == 1  # one availability check


def test_wishlist_from_discover_not_in_catalogue(web):
    login(web)
    token = csrf(web, "/web/discover")
    for fake in web.fakes.values():
        fake.search = _no_results  # type: ignore[method-assign]
    web.post(
        "/web/wishlist/book",
        data={"csrf": token, "account": "anna", "title": "Ganz neues Buch", "author": "X Y"},
    )
    for _ in range(200):  # background task; generous for slow CI
        page = web.get("/web/wishlist").text
        if "not in the VÖBB catalogue yet" in page:
            break
        time.sleep(0.05)
    assert "Ganz neues Buch" in page and "not in the VÖBB catalogue yet" in page


async def _no_results(query, formats=None, limit=20):
    return []


def test_wishlist_person_is_picked_once_at_the_top(web):
    login(web)
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert page.count('action="/web/who"') == 1  # one picker, not one per result
    assert 'name="account" value="mama"' in page  # the login's own reader (created at login)
    r = web.get("/web/who", params={"account": "anna", "next": "/web/discover?author=Kafka"})
    assert r.headers["location"] == "/web/discover?author=Kafka"
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert 'name="account" value="anna"' in page and 'value="anna" selected' in page
    assert web.get("/web/who", params={"account": "bob"}).status_code == 502  # unknown person


def test_discover_language_filter(web, request):
    login(web)
    provider = web.app.state.discovery.lookup.providers[0]
    page = web.get("/web/discover", params={"author": "Kafka", "language": "ger"}).text
    assert provider.searches[-1]["language"] == "ger"
    assert 'value="ger" lang="ger" selected' in page and "· Deutsch" in page
    web.get("/web/discover", params={"author": "Kafka", "language": "xx'"})
    assert provider.searches[-1]["language"] == ""  # unknown codes are ignored


def test_book_page_rows_show_isbn(web):
    login(web)
    page = web.get("/web/book", params={"isbn": KAFKA.isbn}).text
    assert "ISBN 9783580633257" in page.split("this edition", 1)[1]  # in the VÖBB record row


def test_split_mine_vs_other():
    s = split_available(["Mitte: B", "Pankow: A", "Spandau: C"], ["spandau", "pankow"])
    assert s.mine == ("Spandau: C", "Pankow: A") and s.other == ("Mitte: B",) and s.known
    assert not split_available(["Mitte: B"], []).known


@pytest.mark.parametrize(
    ("preferred", "expected"),
    [
        (
            "Pankow",
            'On the shelf at your libraries: <span class="bname" title="Pankow: Janusz-Korczak-Bibliothek"><span class="fav"',
        ),
        (
            "Spandau",
            'Only at other VÖBB libraries: <span class="bname" title="Pankow: Janusz-Korczak-Bibliothek">Janusz-Korczak</span>',
        ),
        (
            "",
            'On the shelf at: <span class="bname" title="Pankow: Janusz-Korczak-Bibliothek">Janusz-Korczak</span>',
        ),
    ],
)
def test_item_page_says_whether_it_is_at_my_libraries(tmp_path, preferred, expected):
    with web_client(tmp_path, preferred_branches=preferred) as client:
        login(client)
        page = client.get("/web/item/AK03318824").text
        assert expected in page


def test_book_page_says_available_at_my_libraries(tmp_path):
    with web_client(tmp_path, preferred_branches="Pankow") as client:
        login(client)
        page = client.get("/web/book", params={"isbn": KAFKA.isbn}).text
        assert "Available now at your libraries" in page
    with web_client(tmp_path / "b", preferred_branches="Spandau") as client:
        login(client)
        page = client.get("/web/book", params={"isbn": KAFKA.isbn}).text
        assert "Available only at other VÖBB libraries" in page


def test_search_uses_cached_item_pages_only(tmp_path):
    with web_client(tmp_path, preferred_branches="Pankow") as client:
        login(client)
        page = client.get("/web/search", params={"q": "Kafka"}).text
        assert "your libraries" not in page and "item" not in client.fakes["martin"].calls
        client.get("/web/item/AK03318824")
        page = client.get("/web/search", params={"q": "Kafka"}).text
        assert "On the shelf at your libraries" in page and "★" in page


def test_loans_list_and_card_views(web):
    login(web)
    page = web.get("/web/").text
    assert 'class="loan-cards"' not in page and 'class="loan-row"' in page
    page = web.get("/web/", params={"view": "cards"}).text
    assert 'class="loan-cards"' in page and 'class="on" aria-current=true data-view="cards"' in page
    assert 'class="lc-due' in page and 'class="ico"' in page
    assert 'class="loan-cards"' in web.get("/web/").text  # remembered
    assert 'class="loan-cards"' not in web.get("/web/", params={"view": "list"}).text
    assert 'class="loan-cards"' not in web.get("/web/", params={"view": "bogus"}).text


def test_loans_are_mixed_sorted_and_filtered(web):
    login(web)
    page = web.get("/web/", params={"view": "list"}).text
    assert "lib-card person" not in page and page.count("<h1>Loans") == 1
    assert page.count('action="/web/renew/check"') == 1  # the renew page switches cards
    cards = web.get("/web/cards").text
    assert cards.count("lib-card person") == 2 and cards.count("renew/check") == 2
    assert 'href="/web/?card=anna"' in page  # card filter
    only = web.get("/web/", params={"card": "anna"}).text
    assert 'class="who-tag dk"' not in only  # one card: no card tags
    by_title = web.get("/web/", params={"sort": "title"}).text
    assert 'value="title" selected' in by_title
    assert 'value="title" selected' in web.get("/web/").text  # sort remembered
    none = web.get("/web/", params={"branch": "Nowhere"}).text
    assert "No loans match these filters." in none and "Clear filters" in none


def test_loan_sort_keys():
    from datetime import date

    from gateway.web import LOAN_SORTS
    from voebb import Loan

    rows = [
        ({}, Loan(title="b", author="X", due_date=date(2026, 1, 2))),
        ({}, Loan(title="A", author="Zeh", due_date=None)),
        ({}, Loan(title="c", author="Adams", due_date=date(2026, 1, 1))),
    ]
    assert [r[1].title for r in sorted(rows, key=LOAN_SORTS["due"])] == ["c", "b", "A"]
    assert [r[1].title for r in sorted(rows, key=LOAN_SORTS["title"])] == ["A", "b", "c"]
    assert [r[1].title for r in sorted(rows, key=LOAN_SORTS["author"])] == ["c", "A", "b"]


def test_trip_to_a_library(web):
    login(web)
    page = web.get("/web/trip").text
    assert 'href="/web/trip?branch=' in page  # branches with loans to pick from
    branch = urllib.parse.unquote_plus(page.split('href="/web/trip?branch=', 1)[1].split('"', 1)[0])
    page = web.get("/web/trip", params={"branch": branch, "sort": "shelf"}).text
    assert "Still to pack" in page and "0 of" in page and 'class="shelf"' in page
    token = csrf(web, "/web/trip?" + urllib.parse.urlencode({"branch": branch}))
    key = page.split('name="key" value="', 1)[1].split('"', 1)[0]
    r = web.post("/web/trip/bag", data={"csrf": token, "branch": branch, "key": key, "put": "in"})
    assert r.status_code == 303 and "/web/trip?branch=" in r.headers["location"]
    page = web.get("/web/trip", params={"branch": branch}).text
    # (both fake cards hold the same copy, so one tick packs it twice)
    assert re.search(r"[1-9] of \d+ in the bag", page)
    assert re.search(rf'class="pack-row" data-key="{key}"[^>]*hidden>', page)  # row hidden
    assert re.search(rf'class="bag-row" data-key="{key}"[^>]* >', page)  # ... and in the bag
    r = web.post(  # "put" is idempotent: a second "in" keeps it in, JSON for the JS
        "/web/trip/bag",
        data={"csrf": token, "branch": branch, "key": key, "put": "in"},
        headers={"Accept": "application/json"},
    )
    assert r.status_code == 200 and r.json()["in_bag"] is True
    r = web.post(  # undo
        "/web/trip/bag",
        data={"csrf": token, "branch": branch, "key": key, "put": "out"},
        headers={"Accept": "application/json"},
    )
    assert r.json()["in_bag"] is False and r.json()["percent"] == 0
    web.post("/web/trip/bag", data={"csrf": token, "branch": branch, "clear": "true"})
    assert "0 of" in web.get("/web/trip", params={"branch": branch}).text


def test_shelf_marks_sort_naturally():
    from gateway.viewmodels import shelf_key as _shelf_key

    marks = ["Mus 400 VIOL", "1.10 ABC", "", "1.2 LANG", "1.2 BEIS"]
    assert sorted(marks, key=_shelf_key) == ["1.2 BEIS", "1.2 LANG", "1.10 ABC", "Mus 400 VIOL", ""]


def test_covers_open_in_lightbox_not_new_tab(web):
    login(web)
    page = web.get("/web/", params={"view": "cards"}).text
    assert 'id="lightbox"' in page and 'target="_blank"><img' not in page


def test_series_page_spends_no_voebb_requests_until_asked(web):
    login(web)
    page = web.get("/web/series", params={"name": "Beispielreihe"}).text
    assert 'action="/web/series"' in page
    assert not any(f.calls.get("search") for f in web.fakes.values())  # metadata + loans only


AGB = "ZLB: Amerika-Gedenkbibliothek (AGB)"
KIJUBI = "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum"


def _wait_job(web, url: str, params: dict | None = None) -> dict:
    for _ in range(200):
        status = web.get(url, params=params or {}).json()
        if status and not status["running"]:
            return status
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def _site_items(web) -> None:
    """Every title: open shelf at AGB, Magazin at KiJuBi, lent at Wasserturm."""
    from voebb.models import Copy, ItemDetail

    async def get_item(item_id: str) -> ItemDetail:
        web.fakes["martin"]._hit("item")
        mark = {"AK1": "Kaf 2", "AK2": "Kaf 10", "AK3": ""}[item_id]
        copies = [Copy(branch=AGB, shelf_mark=mark, location="Freihand", available=True)]
        if item_id == "AK3":  # only in the Magazin here
            copies = [Copy(branch=KIJUBI, shelf_mark="M 5", location="Magazin", available=True)]
        return ItemDetail(item_id=item_id, title=f"Titel {item_id}", copies=tuple(copies))

    web.fakes["martin"].get_item = get_item


def test_visit_find_tab_lists_everyones_wishes_by_shelf_mark(web):
    login(web)
    _site_items(web)
    token = csrf(web, "/web/wishlist")
    for item_id, who in (("AK2", "anna"), ("AK1", "martin"), ("AK3", "anna"), ("AK1", "anna")):
        web.post("/web/wishlist", data={"csrf": token, "item_id": item_id, "account": who})
    r = web.get("/web/pickup")  # the old page is the Find tab now
    assert r.status_code == 303 and r.headers["location"] == "/web/trip?tab=find"
    url = "/web/trip?" + urllib.parse.urlencode({"branch": KIJUBI, "tab": "find"})
    page = web.get(url).text
    assert "never checked" in page and "<h1>AGB / KiJuBi" in page
    r = web.post(
        "/web/trip/check",
        data={"csrf": token, "branch": KIJUBI},
        headers={"Accept": "application/json"},
    )
    assert r.json()["total"] == 3
    status = _wait_job(web, "/web/trip/check", {"branch": AGB})  # same site, same job
    assert status["done"] == 3 and not status["error"]
    assert web.fakes["martin"].calls["item"] == 3  # one item page per title, not per wish
    find = web.get("/web/trip", params={"branch": AGB, "part": "find"}).text
    shelf = find.split("On the shelf", 1)[1].split("In the Magazin", 1)[0]
    assert shelf.index("Kaf 2") < shelf.index("Kaf 10")  # natural shelf-mark order
    assert shelf.count("Titel AK1") == 1  # two readers, one row
    assert 'class="section-tag">AGB<' in shelf
    magazin = find.split("In the Magazin", 1)[1]
    assert "Titel AK3" in magazin and "KiJuBi" in magazin and "Bereitstellung" in magazin


def test_agb_and_kijubi_are_one_site():
    from gateway.places import same_site, site_key, site_of

    assert site_of(AGB) == site_of(KIJUBI) == "AGB / KiJuBi"
    assert same_site(AGB, "ZLB Kinder- und Jugendbibliothek") and site_key(AGB) == site_key(KIJUBI)
    assert not same_site(AGB, "ZLB: Berliner Stadtbibliothek (BStB)")
    assert same_site("Pankow: Bibliothek am Wasserturm", "Pankow: Bibliothek am Wasserturm")


def test_loans_refresh_runs_in_the_background_and_lists_returns(web, monkeypatch):
    from gateway import service as service_module
    from voebb import Account

    monkeypatch.setattr(service_module, "MIN_REFRESH_SECONDS", 0)
    login(web)
    page = web.get("/web/").text
    assert "Refreshed " in page and 'action="/web/loans/refresh"' in page
    real = web.fakes["anna"].account

    async def one_returned():
        acc = await real()
        return Account(summary=acc.summary, loans=acc.loans[1:])

    first = asyncio.run(_first_title(web))
    web.fakes["anna"].account = one_returned
    web.fakes["martin"].account = one_returned
    token = csrf(web, "/web/")
    r = web.post("/web/loans/refresh", data={"csrf": token}, headers={"Accept": "application/json"})
    assert r.status_code == 200 and r.json()["total"] == 2
    status = _wait_job(web, "/web/loans/refresh")
    assert [x["title"] for x in status["result"]["returned"]] == [first, first]
    page = web.get("/web/").text
    assert "Returned and registered · 2" in page and 'class="sheet refresh-result"' in page


def test_web_jobs_are_tracked_jobs_with_rows_and_events(web):
    """The pages' background jobs run on the JobRunner: stored rows, job events, and the
    account reads announce invalidations (docs/SPA_API.md)."""
    login(web)
    bus = web.app.state.events
    start = bus.last_id
    token = csrf(web, "/web/")
    r = web.post("/web/loans/refresh", data={"csrf": token}, headers={"Accept": "application/json"})
    assert r.json()["state"] in ("queued", "running", "done") and r.json()["id"]
    status = _wait_job(web, "/web/loans/refresh")
    assert status["state"] == "done"
    [job] = web.portal.call(web.app.state.jobs.list)
    assert job.kind == "refresh_loans" and job.key == "loans" and job.total == 2
    events = bus.since(start)
    assert [e.data["state"] for e in events if e.type == "job"][-1] == "done"
    keys = {k for e in events if e.type == "invalidate" for k in e.data["keys"]}
    assert {"account:martin", "account:anna"} <= keys


async def _first_title(web) -> str:
    return (await web.app.state.service.account("anna")).data.loans[0].title


def _pick(**data) -> str:
    return json.dumps(data)


def test_bulk_wishlist_from_search_skips_already_wished(web):
    login(web)
    page = web.get("/web/search", params={"q": "kafka"}).text
    assert 'id="bulk-wish"' in page and 'form="bulk-wish"' in page
    token = csrf(web, "/web/search?q=kafka")
    data = {"csrf": token, "account": "martin", "kind": "item", "next": "/web/search?q=kafka"}
    first = [("pick", _pick(id="AK03318824", title="Der Process", author="Kafka"))]
    r = web.post("/web/wishlist/bulk", content=_form(data, first), headers=FORM)
    assert r.status_code == 303 and r.headers["location"] == "/web/search?q=kafka"
    picks = [*first, ("pick", _pick(id="AK1", title="Die Verwandlung")), ("pick", "not json")]
    r = web.post("/web/wishlist/bulk", content=_form(data, picks), headers=FORM)
    assert r.status_code == 303
    assert "1 was already on it" in web.get("/web/search?q=kafka").text
    page = web.get("/web/wishlist").text
    assert "Der Process" in page and "Die Verwandlung" in page
    assert web.fakes["martin"].calls.get("item", 0) == 0  # no VÖBB request for adding


def test_bulk_wishlist_from_discover_is_capped(web, monkeypatch):
    from gateway import viewmodels

    monkeypatch.setattr(viewmodels, "BULK_DISCOVER_MAX", 2)
    for fake in web.fakes.values():
        fake.search = _no_results  # type: ignore[method-assign]
    login(web)
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert 'name="kind" value="book"' in page and 'form="bulk-wish"' in page
    token = csrf(web, "/web/discover")
    data = {"csrf": token, "account": "anna", "kind": "book", "next": "/web/discover"}
    picks = [("pick", _pick(isbn="", title=f"Buch {i}", author="X Y")) for i in range(4)]
    r = web.post("/web/wishlist/bulk", content=_form(data, picks), headers=FORM)
    assert r.status_code == 303
    flash_page = web.get("/web/discover").text
    assert "2 titles added" in flash_page and "at most 2 at once" in flash_page
    page = web.get("/web/wishlist").text
    assert "Buch 0" in page and "Buch 1" in page and "Buch 2" not in page
    # ticking the same book again is skipped, not duplicated
    r = web.post("/web/wishlist/bulk", content=_form(data, picks[:1]), headers=FORM)
    assert "1 was already on it" in web.get("/web/discover").text


def test_bulk_wishlist_from_a_series_keeps_series_and_number(web):
    """Series page, "Wish all unread": volumes already found in VÖBB are added as records
    (no request), the others as placeholders looked up in the background."""
    for fake in web.fakes.values():
        fake.search = _no_results  # type: ignore[method-assign]
    login(web)
    token = csrf(web, "/web/discover")
    data = {"csrf": token, "account": "anna", "kind": "book", "next": "/web/discover"}
    picks = [
        ("pick", _pick(id="AK1", title="Der Anfang", author="X Y", series="Waldläufer", no=1)),
        ("pick", _pick(id="", title="Die Spur", author="X Y", series="Waldläufer", no="2")),
        ("pick", _pick(id="", title="Das Ende", author="X Y", series="Waldläufer", no=None)),
    ]
    r = web.post("/web/wishlist/bulk", content=_form(data, picks), headers=FORM)
    assert r.status_code == 303 and "3 titles added" in web.get("/web/discover").text
    entries = asyncio.run(web.app.state.service.wishlist("anna"))
    got = {e.title: (e.pending, e.series, e.series_number) for e in entries}
    assert got == {
        "Der Anfang": (False, "Waldläufer", 1),
        "Die Spur": (True, "Waldläufer", 2),
        "Das Ende": (True, "Waldläufer", None),
    }
    assert web.fakes["anna"].calls.get("item", 0) == 0


def test_mark_as_read_shows_a_notice_and_can_be_undone(web):
    login(web)
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert 'action="/web/read"' in page and "read it" not in page
    token = csrf(web, "/web/discover")
    book = {"isbn": KAFKA.isbn, "title": "Die Verwandlung", "author": "Franz Kafka"}
    r = web.post(
        "/web/read", data={"csrf": token, "account": "anna", "next": "/web/discover", **book}
    )
    assert r.status_code == 303
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert "Anna read it" in page or "anna read it" in page.lower()
    assert 'name="undo"' not in page  # the picker is on Martin: his ✓ is not pressed
    web.get("/web/who", params={"account": "anna", "next": "/web/discover"})
    page = web.get("/web/discover", params={"author": "Kafka"}).text
    assert f'name="undo" value="{KAFKA.isbn}"' in page
    web.post("/web/read", data={"csrf": token, "account": "anna", "undo": KAFKA.isbn, **book})
    assert "read it" not in web.get("/web/discover", params={"author": "Kafka"}).text
    assert "search" not in web.fakes["martin"].calls  # all local


def test_bulk_mark_as_read_from_search(web):
    login(web)
    token = csrf(web, "/web/search?q=kafka")
    data = {
        "csrf": token,
        "account": "martin",
        "kind": "item",
        "do": "read",
        "next": "/web/search?q=kafka",
    }
    picks = [("pick", _pick(id="AK03318824", isbn="", title="Der Process", author="Franz Kafka"))]
    r = web.post("/web/wishlist/bulk", content=_form(data, picks), headers=FORM)
    assert r.status_code == 303
    page = web.get("/web/search", params={"q": "kafka"}).text
    assert "1 title marked as read" in page and "read it" in page
    assert "Der Process" not in web.get("/web/wishlist").text  # not wished


FORM = {"content-type": "application/x-www-form-urlencoded"}


def _form(data: dict, pairs: list[tuple[str, str]]) -> str:
    from urllib.parse import urlencode

    return urlencode([*data.items(), *pairs])


def _trip_branch(web) -> str:
    page = web.get("/web/trip").text
    return urllib.parse.unquote_plus(page.split('href="/web/trip?branch=', 1)[1].split('"', 1)[0])


def _only_martin_has_loans(web) -> None:
    """Both fake cards hold the same copies; give anna none so each key has one card."""
    from voebb import Account

    real = web.fakes["anna"].account

    async def no_loans():
        acc = await real()
        return Account(summary=acc.summary, loans=())

    web.fakes["anna"].account = no_loans


def _renew_answers(web, name: str, ok: bool) -> list:
    from voebb.models import RenewResult

    calls: list = []

    async def renew(barcodes=None, *, check_only=False):
        calls.append((list(barcodes or []), check_only))
        return [
            RenewResult(b, "t", None, ok, "" if ok else "Vorgemerkt", check_only)
            for b in barcodes or []
        ]

    web.fakes[name].renew = renew
    return calls


@pytest.mark.parametrize("ok", [True, False])
def test_trip_keep_at_home_and_renew_all(web, ok):
    login(web)
    _only_martin_has_loans(web)
    calls = _renew_answers(web, "martin", ok)
    branch = _trip_branch(web)
    url = "/web/trip?" + urllib.parse.urlencode({"branch": branch})
    page = web.get(url).text
    token = csrf(web, url)
    key = page.split('action="/web/trip/keep"', 1)[1].split('name="key" value="', 1)[1]
    key = key.split('"', 1)[0]
    web.post("/web/trip/bag", data={"csrf": token, "branch": branch, "key": key, "put": "in"})
    r = web.post("/web/trip/keep", data={"csrf": token, "branch": branch, "key": key})
    assert r.status_code == 303
    page = web.get(url).text
    assert "Stays home" in page and "Renew 1 item" in page
    assert f'data-key="{key}"' not in page.split('id="keep"')[0]  # not still to find ...
    assert "1 of" not in page  # ... and taken out of the bag

    r = web.post("/web/trip/renew", data={"csrf": token, "branch": branch})
    assert r.status_code == 303
    assert calls == [([key], False)]  # one real renewal, only what stays home
    page = web.get(url).text
    if ok:
        assert "1 renewed - it can stay home." in page and "Renewed · " in page
        assert "Renew 1 item" not in page  # nothing left to renew
        loans = web.get("/web/", params={"view": "list"}).text
        assert ">Stays home</span>" in loans
    else:
        assert "could not be renewed - pack them" in page
        assert "Not renewed - pack it." in page and "Vorgemerkt" in page
        assert 'id="keep"' not in page  # back with the ones still to find
    web.post("/web/trip/renew", data={"csrf": token, "branch": branch})
    assert len(calls) == 1  # renewing again does not ask VÖBB again


def test_trip_renew_leaves_the_bag_free_while_voebb_answers(web):
    """The renewal's VÖBB requests run without the bag lock: ticks are not held up."""
    from gateway.places import site_key
    from voebb.models import RenewResult

    login(web)
    _only_martin_has_loans(web)
    branch = _trip_branch(web)
    service = web.app.state.service
    held: list[bool] = []

    async def renew(barcodes=None, *, check_only=False):
        held.append(service.trip_lock(site_key(branch)).locked())
        return [RenewResult(b, "t", None, True, "", check_only) for b in barcodes or []]

    web.fakes["martin"].renew = renew
    url = "/web/trip?" + urllib.parse.urlencode({"branch": branch})
    page = web.get(url).text
    token = csrf(web, url)
    key = page.split('action="/web/trip/keep"', 1)[1].split('name="key" value="', 1)[1]
    web.post("/web/trip/keep", data={"csrf": token, "branch": branch, "key": key.split('"')[0]})
    web.post("/web/trip/renew", data={"csrf": token, "branch": branch})
    assert held == [False]
    assert "1 renewed - it can stay home." in web.get(url).text


def test_trip_renew_respects_the_cards_switch(web):
    """anna has VOEBB_ACCOUNT_ANNA_ALLOW_RENEW=false: nothing reaches VÖBB, it must be packed."""
    from voebb import Account

    login(web)
    calls = _renew_answers(web, "anna", True)
    real = web.fakes["martin"].account

    async def no_loans():
        acc = await real()
        return Account(summary=acc.summary, loans=())

    web.fakes["martin"].account = no_loans  # the loans are on anna's card only
    branch = _trip_branch(web)
    url = "/web/trip?" + urllib.parse.urlencode({"branch": branch})
    token = csrf(web, url)
    page = web.get(url).text
    key = page.split('action="/web/trip/keep"', 1)[1].split('name="key" value="', 1)[1]
    key = key.split('"', 1)[0]
    web.post("/web/trip/keep", data={"csrf": token, "branch": branch, "key": key})
    web.post("/web/trip/renew", data={"csrf": token, "branch": branch})
    assert calls == []
    page = web.get(url).text
    assert "Renewing is switched off for this card." in page and "Not renewed - pack it." in page


def test_loans_page_shows_what_is_in_the_bag(web):
    login(web)
    branch = _trip_branch(web)
    url = "/web/trip?" + urllib.parse.urlencode({"branch": branch})
    token = csrf(web, url)
    key = web.get(url).text.split('name="key" value="', 1)[1].split('"', 1)[0]
    assert ">In the bag</span>" not in web.get("/web/", params={"view": "list"}).text
    web.post("/web/trip/bag", data={"csrf": token, "branch": branch, "key": key, "put": "in"})
    assert ">In the bag</span>" in web.get("/web/", params={"view": "list"}).text
    assert ">In the bag</span>" in web.get("/web/", params={"view": "cards"}).text
    bag = web.get("/web/", params={"due": "bag", "view": "list"}).text  # only what is packed
    assert bag.count('class="loan-row"') == 2  # (both fake cards hold this copy)


def test_version_and_source_link_only_on_status(web):
    from gateway.version import build_info

    login(web)
    label = build_info()["label"]
    assert label not in web.get("/web/").text  # no footer on every page
    status = web.get("/web/status").text
    assert label in status and "github.com/puco/voebb-gateway" in status


def test_pwa_service_worker_manifest_and_offline_page(web):
    r = web.get("/web/sw.js")  # no login: the browser fetches it on its own
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert r.headers["service-worker-allowed"] == "/web/"
    assert "networkFirst" in r.text
    m = web.get("/web/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    manifest = m.json()
    assert manifest["start_url"] == "/web/" and manifest["display"] == "standalone"
    assert {i["sizes"] for i in manifest["icons"]} == {"192x192", "512x512"}
    for icon in manifest["icons"]:
        assert web.get(icon["src"]).content.startswith(b"\x89PNG")
    assert "no copy of it on this device" in web.get("/web/offline").text
    login(web)
    page = web.get("/web/").text
    assert 'rel="manifest"' in page and "/web/static/offline.js" in page
    assert 'id="offline-banner"' in page and "data-offline=" in page


def test_local_css_edits_change_the_cached_url_without_restart(web, tmp_path, monkeypatch):
    assets = tmp_path / "static"
    assets.mkdir()
    monkeypatch.setattr("gateway.web.STATIC", assets)
    css = assets / "app.css"

    def stylesheet():
        html = web.get("http://localhost/web/offline").text
        return re.search(r"/web/static/css/app\.css\?v=[a-f0-9]+", html).group()

    css.write_text("body {}")
    original = stylesheet()
    assert stylesheet() == original
    css.write_text("body { color: teal; }")
    assert stylesheet() != original


def test_logout_clears_the_offline_copies(web):
    login(web)
    r = web.post("/web/logout", data={"csrf": csrf(web)})
    assert 'id="clear-offline"' in r.text


def _order_fake(web, name: str) -> list:
    from voebb.models import AccountSummary, OrderPreview

    calls: list = []

    async def order(item_id, pickup_branch, *, confirm=False):
        calls.append((item_id, pickup_branch, confirm))
        return OrderPreview(
            item_id, "Titel", pickup_branch, placed=False, summary=AccountSummary(orders=1)
        )

    web.fakes[name].order = order
    return calls


def test_wishlist_stamps_shelf_marks_and_filters(web):
    login(web)
    _site_items(web)
    service = web.app.state.service
    for item_id, who in (("AK1", "anna"), ("AK3", "anna"), ("AK2", "martin"), ("AK2", "anna")):
        web.portal.call(service.store.wishlist_add, who, item_id)  # any library
    for e in asyncio.run(service.wishlist("all")):
        if (e.account, e.item_id) != ("martin", "AK2"):  # stays unchecked
            asyncio.run(service.wishlist_check(e))
    asyncio.run(  # anna's AK2 only at Wasserturm: on the shelf elsewhere = not here
        service.store.wishlist_record_check("anna", "AK2", available=False, branches=[])
    )
    calls = dict(web.fakes["martin"].calls)
    page = web.get("/web/wishlist").text
    assert web.fakes["martin"].calls == calls  # cached item pages only
    assert ">On the shelf</span>" in page and '<span class="shelf">Kaf 2</span>' in page
    assert (
        ">In the Magazin</span>" in page and "closed stacks" in page and ">Not here</span>" in page
    )
    assert "Order to the pickup shelf" in page and "not checked yet" in page
    page = web.get("/web/wishlist", params={"status": "magazin"}).text
    assert "/web/item/AK3?" in page and "/web/item/AK1?" not in page
    page = web.get("/web/wishlist", params={"reader": "martin", "status": ""}).text
    assert "/web/item/AK2?account=martin" in page and "/web/item/AK3?" not in page
    page = web.get("/web/wishlist", params={"view": "cards", "reader": ""}).text
    assert page.count('class="wcard') == 4


def test_platform_of_names_the_console():
    from gateway.web import TEMPLATES

    platform_of = TEMPLATES.env.globals["platform_of"]
    assert platform_of("Mario Kart 8 Deluxe : [Nintendo Switch]") == "Nintendo Switch"
    assert platform_of("Momo") == ""
    badge = TEMPLATES.env.from_string(
        '{% from "_platform.html" import platform_badge %}{{ platform_badge(x) }}'
    )
    assert badge.render(x="PlayStation 5") == '<span class="platform-badge ps">PS5</span>'
    assert badge.render(x="Nintendo Switch 2").startswith('<span class="platform-badge switch">')
    assert badge.render(x="") == ""


def test_magazin_order_needs_the_opt_in_and_goes_to_the_agb(web):
    login(web)
    _site_items(web)
    calls = _order_fake(web, "anna")
    token = csrf(web, "/web/wishlist")
    web.post("/web/wishlist", data={"csrf": token, "item_id": "AK3", "account": "anna"})
    asyncio.run(_check_all(web))  # item page cached, as after a check
    page = web.get("/web/wishlist").text
    assert "Order to the pickup shelf" in page and "In the Magazin at KiJuBi" in page
    page = web.get("/web/order", params={"item_id": "AK3", "account": "anna"}).text
    assert "Order from the Magazin" in page and "AGB" in page and "0.00 €" in page
    assert "Ordering is switched off" in page and "disabled" in page  # VOEBB_ALLOW_ORDER off
    r = web.post("/web/order", data={"csrf": token, "item_id": "AK3", "account": "anna"})
    assert r.status_code == 303 and calls == []  # refused before anything reached VÖBB

    web.app.state.service.settings.allow_order = True
    r = web.post("/web/order", data={"csrf": token, "item_id": "AK3", "account": "anna"})
    assert calls == [("AK3", "ZLB: Amerika-Gedenkbibliothek (AGB)", True)]  # once, for real
    page = web.get("/web/wishlist").text
    assert "Ordered: Titel AK3" in page  # verified by the account counters (0 -> 1 order)
    pickup = web.get("/web/trip", params={"branch": KIJUBI, "tab": "pickup"}).text
    assert "Ordered · on the way" in pickup and "Titel AK3" in pickup  # the AGB: same site
    sheet = web.get(  # opened from the Find tab: only the confirm sheet, for the dialog
        "/web/order", params={"item_id": "AK3", "account": "anna"}, headers={"HX-Request": "true"}
    ).text
    assert 'class="sheet order-sheet"' in sheet and "<html" not in sheet


async def _check_all(web) -> None:
    service = web.app.state.service
    for e in await service.wishlist("all"):
        await service.wishlist_check(e)


def _game_and_book(web) -> None:
    """martin: one console game (overdue) and one book (due in 3 days); anna: nothing."""
    from datetime import date, timedelta

    from voebb import Account, AccountSummary, Loan

    async def account():
        return Account(
            summary=AccountSummary(pickup_code="12 Mu", ready_for_pickup=2),
            loans=(
                Loan("Kosmo-Kart : [Nintendo Switch]", date.today() - timedelta(days=1),
                     AGB, media_type="Konsolenspiel", barcode="G1"),
                Loan("Ein Buch", date.today() + timedelta(days=3), AGB, barcode="B1"),
            ),
        )  # fmt: skip

    async def nothing():
        return Account(summary=AccountSummary(), loans=())

    web.fakes["martin"].account = account
    web.fakes["anna"].account = nothing


def test_games_cannot_be_marked_read_and_show_their_console(web):
    login(web)
    _game_and_book(web)
    for view in ("list", "cards"):
        page = web.get("/web/", params={"view": view}).text
        assert page.count('action="/web/read"') == 1  # the book only, not the game
    assert (
        'class="platform-badge switch lc-corner">Switch<' in page
    )  # cards view: console in the cover's corner
    assert 'class="lc-jacket game nintendo"' in page  # no cover: the console's colour


def test_loans_quick_filters_and_groups(web):
    login(web)
    _game_and_book(web)
    page = web.get("/web/", params={"view": "list"}).text
    assert "Overdue · 1" in page and "This week · 1" in page and "1 overdue" in page
    overdue = web.get("/web/", params={"due": "overdue"}).text
    assert "Kosmo-Kart" in overdue and "Ein Buch" not in overdue
    assert "Ein Buch" in web.get("/web/", params={"due": "bogus"}).text  # ignored


def test_visit_pickup_groups_by_the_cards_pickup_code(web):
    login(web)
    _game_and_book(web)
    page = web.get("/web/trip", params={"branch": AGB, "tab": "pickup"}).text
    assert 'class="code-box"' in page and "12 Mu" in page and "2 items ready" in page
    assert "Nothing is waiting" not in page
    choose = web.get("/web/trip", params={"branch": ""}).text
    assert "2 to return" in choose and "1 overdue" in choose


def test_renew_result_page_after_the_renewal(web):
    from voebb.models import RenewResult

    login(web)
    _game_and_book(web)

    async def renew(barcodes=None, *, check_only=False):
        return [RenewResult("B1", "Ein Buch", None, True, "", check_only),
                RenewResult("G1", "Kosmo-Kart", None, False, "Vorgemerkt", check_only)]  # fmt: skip

    web.fakes["martin"].renew = renew
    token = csrf(web)
    page = web.post("/web/renew/check", data={"csrf": token, "account": "martin"}).text
    assert "Nothing has changed yet" in page and page.count('name="barcodes" value=') == 1
    r = web.post("/web/renew", data={"csrf": token, "account": "martin", "barcodes": ["B1", "G1"]})
    assert r.status_code == 303 and r.headers["location"] == "/web/renew?account=martin"
    page = web.get(r.headers["location"]).text  # a reload shows the result, never renews again
    assert "1 renewed, 1 must go back." in page and "Pack these · 1" in page
    assert "Vorgemerkt" in page
    assert web.get("/web/renew", params={"account": "anna"}).status_code == 303  # no result


def test_cards_page_shows_the_switches(web):
    login(web)
    page = web.get("/web/cards").text
    assert "VOEBB_ALLOW_RENEW" in page  # anna: renewing switched off
    assert page.count("VOEBB_ALLOW_ORDER") == 2  # ordering off by default
    assert "Refresh all" in page and 'name="next" value="/web/cards"' in page


def _wishes_to_check(web, delay: float = 0.0) -> list[str]:
    """AK1 (both), AK2 (martin, on the shelf at the last check, just now), AK3 (anna); every
    record on a shelf at VÖBB. Returns the item pages asked for, in order."""
    _site_items(web)
    service = web.app.state.service
    asked: list[str] = []
    get_item = web.fakes["martin"].get_item

    async def slow_get_item(item_id: str):
        asked.append(item_id)
        await asyncio.sleep(delay)
        return await get_item(item_id)

    web.fakes["martin"].get_item = slow_get_item
    for item_id, who in (("AK1", "anna"), ("AK2", "martin"), ("AK3", "anna"), ("AK1", "martin")):
        web.portal.call(service.store.wishlist_add, who, item_id)
    web.portal.call(
        lambda: service.store.wishlist_record_check("martin", "AK2", available=True, branches=[AGB])
    )
    return asked


JSON = {"Accept": "application/json"}


def test_wishlist_check_now_runs_in_the_background_oldest_first(web):
    login(web)
    asked = _wishes_to_check(web)
    page = web.get("/web/wishlist").text
    assert 'action="/web/wishlist/check"' in page and "Check now" in page
    assert "Last checked" in page and "never checked" in page
    token = csrf(web, "/web/wishlist")
    r = web.post("/web/wishlist/check", data={"csrf": token}, headers=JSON)
    assert r.json()["total"] == 3 and r.json()["result"]["wanted"] == 3
    status = _wait_job(web, "/web/wishlist/check")
    assert status["done"] == 3 and not status["error"] and not status["result"]["limited"]
    assert asked[-1] == "AK2"  # checked just now: last
    assert web.fakes["martin"].calls["item"] == 3  # one item page per record, not per wish
    assert status["result"]["new"] == 2  # AK1 and AK3; AK2 was on the shelf already
    page = web.get("/web/wishlist").text
    assert "2 newly on the shelf." in page and "checked 0 minutes ago" in page
    assert "not checked yet" not in page


def test_wishlist_check_respects_the_reader_filter_and_works_without_js(web):
    login(web)
    _wishes_to_check(web)
    token = csrf(web, "/web/wishlist")
    r = web.post("/web/wishlist/check", data={"csrf": token, "reader": "martin"})
    assert r.status_code == 303
    assert r.headers["location"] == "/web/wishlist?reader=martin&status="
    status = _wait_job(web, "/web/wishlist/check", {"reader": "martin"})
    assert status["total"] == 2 and status["done"] == 2  # AK1, AK2 - not anna's AK3
    assert web.get("/web/wishlist/check").json() == {}  # "everyone" is another job
    page = web.get(r.headers["location"]).text
    assert "2 titles checked" in page and 'name="reader" value="martin"' in page


def test_wishlist_check_second_click_joins_and_shows_progress(web):
    login(web)
    _wishes_to_check(web, delay=0.3)
    token = csrf(web, "/web/wishlist")
    first = web.post("/web/wishlist/check", data={"csrf": token}, headers=JSON).json()
    second = web.post("/web/wishlist/check", data={"csrf": token}, headers=JSON).json()
    assert second["running"] and second["started_at"] == first["started_at"]
    page = web.get("/web/wishlist").text
    live = page.split('<div id="wl-live">', 1)[1]
    assert 'data-running="true"' in live and 'class="meter"' in live
    assert re.search(r"Checking \d of 3…", live)
    assert 'http-equiv="refresh"' in page  # without JS the page reloads while it runs
    status = _wait_job(web, "/web/wishlist/check")
    assert status["done"] == 3 and web.fakes["martin"].calls["item"] == 3  # one run


def test_wishlist_check_is_capped_by_the_budget(web):
    login(web)
    _wishes_to_check(web)
    throttle = web.app.state.service.throttle
    throttle.charge(46 - throttle.stats().used)  # 4 of 50 left: 2 item pages
    token = csrf(web, "/web/wishlist")
    r = web.post("/web/wishlist/check", data={"csrf": token}, headers=JSON)
    assert r.json()["total"] == 2 and r.json()["result"]["limited"] == "budget"
    status = _wait_job(web, "/web/wishlist/check")
    assert status["done"] == 2 and web.fakes["martin"].calls["item"] == 2
    page = web.get("/web/wishlist").text
    assert "Checked 2 of 3, budget for today used." in page


def test_wishlist_check_stops_when_the_budget_runs_out_midway(web):
    login(web)
    asked = _wishes_to_check(web)
    throttle = web.app.state.service.throttle
    get_item = web.fakes["martin"].get_item

    async def greedy(item_id: str):  # something else spends the rest of today's budget
        throttle.charge(49 - throttle.stats().used)
        return await get_item(item_id)

    web.fakes["martin"].get_item = greedy
    token = csrf(web, "/web/wishlist")
    web.post("/web/wishlist/check", data={"csrf": token}, headers=JSON)
    status = _wait_job(web, "/web/wishlist/check")
    assert status["done"] == 1 and status["result"]["limited"] == "budget"
    assert len(asked) == 1  # stopped, no retry
    web.post("/web/wishlist/check", data={"csrf": token}, headers=JSON)  # nothing left
    status = _wait_job(web, "/web/wishlist/check")
    assert status["total"] == 0 and len(asked) == 1
    assert "Checked 0 of 3, budget for today used." in web.get("/web/wishlist").text


# ------------------------------------------------------- search: more + shelf


def test_search_show_more_without_js_is_a_plain_link(tmp_path):
    with web_client(tmp_path, client_cls=PagedClient) as client:
        login(client)
        fake = client.fakes["martin"]
        page = client.get("/web/search", params={"q": "kafka"}).text
        assert page.count('class="find-hit') == 22 and ">22 results<" in page
        assert 'href="?q=kafka&amp;view=list&amp;pages=2#hit-23"' in page
        assert "part=more" in page and "about 2 VÖBB requests" in page
        assert "At my libraries" not in page  # martin has no preferred branches
        page = client.get("/web/search", params={"q": "kafka", "pages": "2"}).text
        assert page.count('class="find-hit') == 44 and 'id="hit-44"' in page
        assert fake.log == [("kafka", "", 1), ("kafka", "", 2)]  # page 1 from the cache
        page = client.get("/web/search", params={"q": "kafka", "pages": "3"}).text
        assert page.count('class="find-hit') == 50
        assert "Show more results" not in page and "End of the list" in page
        client.get("/web/search", params={"q": "kafka", "pages": "3", "view": "cards"})
        assert len(fake.log) == 3  # every page cached


def test_search_show_more_with_htmx_appends_only_the_new_rows(tmp_path):
    with web_client(tmp_path, client_cls=PagedClient) as client:
        login(client)
        client.get("/web/search", params={"q": "kafka"})
        r = client.get(
            "/web/search",
            params={"q": "kafka", "pages": "2", "part": "more"},
            headers={"HX-Request": "true"},
        )
        assert r.status_code == 200 and "<html" not in r.text
        assert r.text.count('class="find-hit') == 22
        assert 'id="hit-23"' in r.text and 'id="hit-44"' in r.text and 'id="hit-1"' not in r.text
        assert 'id="hit-count" hx-swap-oob="true">44 results<' in r.text
        assert "pages=3" in r.text  # the next "Show more"
        # cards view: cards, and the control is a grid cell, not a list item
        client.get("/web/search", params={"q": "kafka", "view": "cards"})
        r = client.get(
            "/web/search",
            params={"q": "kafka", "pages": "3", "part": "more"},
            headers={"HX-Request": "true"},
        )
        assert r.text.count('class="hit-card') == 6 and '<div class="more-row end">' in r.text


def test_search_show_more_failure_is_shown_in_place(tmp_path):
    with web_client(tmp_path, client_cls=PagedClient) as client:
        login(client)
        client.get("/web/search", params={"q": "kafka"})
        client.fakes["martin"].fail_with = NetworkError("timeout")
        r = client.get(
            "/web/search",
            params={"q": "kafka", "pages": "2", "part": "more"},
            headers={"HX-Request": "true"},
        )
        assert r.status_code == 200 and "more-error" in r.text and "Try again" in r.text
        # without htmx it is the usual error page
        r = client.get("/web/search", params={"q": "kafka", "pages": "2"})
        assert r.status_code == 502


SHELF = {"preferred_branches": "Janusz-Korczak,Wasserturm,Philipp-Schaeffer"}


def test_search_on_the_shelf_at_my_libraries(tmp_path):
    with web_client(tmp_path, client_cls=PagedClient, search_shelf_branches=2, **SHELF) as client:
        login(client)
        fake = client.fakes["martin"]
        page = client.get("/web/search", params={"q": "kafka"}).text
        assert "At my libraries" in page and "shelf=1" in page
        assert fake.log == [("kafka", "", 1)]  # the chip itself costs nothing
        client.get("/web/item/AK7")  # an eMedia hit whose item page is cached (Janusz copy)
        page = client.get("/web/search", params={"q": "kafka", "shelf": "1"}).text
        # one scoped search per checked library; the third is named as not checked
        assert sorted(fake.log[1:]) == [("kafka", WASSERTURM, 1), ("kafka", JANUSZ, 1)]
        assert fake.calls["scopes"] == 1
        titles = re.findall(r"<span>Titel (\d+)</span>", page)
        expected = [n for n in range(1, 23) if n % 3 == 0 or n % 5 == 0 or n == 7]
        assert sorted(map(int, titles)) == expected
        assert "Checked 44 hits at your libraries" in page
        assert "Not checked: Philipp-Schaeffer" in page
        assert "The lists go on" in page and "shelf=1" in page.split("more-row")[1]
        assert "On the shelf at your libraries: " in page  # the branch the scope says
        # 'Show more' fetches page 2 of both lists, and only the new hits are appended
        r = client.get(
            "/web/search",
            params={"q": "kafka", "shelf": "1", "pages": "2", "part": "more"},
            headers={"HX-Request": "true"},
        )
        added = sorted(map(int, re.findall(r"<span>Titel (\d+)</span>", r.text)))
        assert added == [n for n in range(23, 31) if n % 3 == 0 or n % 5 == 0]
        assert 'id="shelf-note" hx-swap-oob="true"' in r.text and "End of the list" in r.text
        assert sorted(fake.log[-2:]) == [("kafka", WASSERTURM, 2), ("kafka", JANUSZ, 2)]


def test_search_shelf_filter_off_without_preferred_branches(web):
    login(web)
    page = web.get("/web/search", params={"q": "kafka", "shelf": "1"}).text
    assert "At my libraries" not in page and "shelf-note" not in page
    assert web.fakes["martin"].calls == {"search": 1}  # the plain search


def test_wishlist_keeps_a_series_together_in_volume_order():
    from gateway.store import WishlistEntry
    from gateway.viewmodels import wish_series as _wish_series
    from gateway.web import _series_order, _volume_no

    def row(item_id, added_at, title, series="", number=None, account="first"):
        e = WishlistEntry(
            item_id, account, title=title, added_at=added_at, series=series, series_number=number
        )
        s, n, own = _wish_series(e)
        return {"entry": e, "series": s, "number": n, "title": own}

    rows = [
        row("a", 1, "Erstes Buch"),
        row("b", 2, "Herr der Dinge", "Waldläufer - die Rückkehr", 2),
        row("c", 3, "Waldläufer. - [Band 3]. Das Ende"),  # series read from the VÖBB title
        row("d", 4, "Zweites Buch"),
        row("e", 5, "Das Erbe", "Waldläufer - die Rückkehr", 1),
        row("f", 6, "Waldläufer. - [Band 1]. Der Anfang"),
        row("g", 7, "Waldläufer. - [Band 2]. Die Spur", account="second"),
    ]
    assert rows[2]["series"] == "Waldläufer" and rows[2]["title"] == "Das Ende"
    order = [r["entry"].item_id for r in _series_order(rows)]
    # each reader's series sits where its first wish was added, in volume order;
    # "die Rückkehr" is a series of its own, not mixed into "Waldläufer"
    assert order == ["a", "e", "b", "f", "c", "d", "g"]
    assert [_volume_no(t) for t in ("5", " 12 ", "", "0", "x", "1000")] == [
        5,
        12,
        None,
        None,
        None,
        None,
    ]
