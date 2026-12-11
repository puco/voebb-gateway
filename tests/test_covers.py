"""Covers for loans: metadata ISBNs, exact VÖBB matching (capped), image cache."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
import respx

from books import BookInfo, CoverFetcher, ProviderError, RateLimiter
from gateway.app import build_service
from gateway.config import Settings
from gateway.covers import (
    CoverService,
    LoanTitle,
    author_surname,
    loan_title,
    main_title,
    parse_loan_title,
    title_matches,
)
from voebb import Copy, ItemDetail, SearchResult, Throttle
from voebb.parsers import parse_loans

from .conftest import soup
from .test_gateway import TOKEN, FakeClient

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 3000
ISBN = "9783000000017"
EXACT_ISBN = "9783000000024"


def loans():
    return parse_loans(soup("loans.html"))


def wintertag():
    return next(loan for loan in loans() if loan.barcode == "00000000013")


class FakeDiscovery:
    def __init__(self, books: list[BookInfo] | None = None, fail: bool = False) -> None:
        self.books = books or []
        self.fail = fail
        self.calls: list[dict] = []

    async def search_books(self, **criteria):
        self.calls.append(criteria)
        if self.fail:
            raise ProviderError("down")
        return self.books


class CatalogueClient(FakeClient):
    """Two records of the title; only AK2 has a copy at the loan's branch + shelf mark."""

    def __init__(self, throttle: Throttle, loan) -> None:
        super().__init__(throttle)
        self.loan = loan

    async def search(self, query, formats=None, limit=20):
        self._hit("search")
        self.throttle.charge(3)
        return [
            SearchResult(1, "Der lange Wintertag", item_id="AK1", author="Beispiel", isbn=ISBN),
            SearchResult(2, "Der lange Wintertag", item_id="AK2", author="Beispiel"),
        ]

    async def get_item(self, item_id):
        self._hit("item")
        self.throttle.charge(2)
        shelf = self.loan.shelf_mark if item_id == "AK2" else "9.9 ANDERS"
        return ItemDetail(
            item_id=item_id,
            title="Der lange Wintertag",
            isbn=EXACT_ISBN if item_id == "AK2" else ISBN,
            copies=(Copy(branch=self.loan.library, shelf_mark=shelf),),
        )


def make(tmp_path, *, discovery=None, client_cls=FakeClient, **overrides) -> CoverService:
    settings = Settings(
        _env_file=None,
        api_token=TOKEN,
        card_number="123",
        password="pw",
        data_dir=tmp_path,
        poller_enabled=False,
        **overrides,
    )
    throttle = Throttle(daily_budget=100, state_file=settings.throttle_state_path)
    client = (
        client_cls(throttle, wintertag()) if client_cls is CatalogueClient else client_cls(throttle)
    )
    service = build_service(settings, client=client)  # type: ignore[arg-type]
    fetcher = CoverFetcher(user_agent="test", limiter=RateLimiter(0))
    covers = CoverService(settings, service, discovery or FakeDiscovery(), fetcher)  # type: ignore[arg-type]
    covers.fake = client  # type: ignore[attr-defined]
    return covers


@pytest.fixture
async def opened():
    stores = []

    async def _open(covers: CoverService) -> CoverService:
        await covers.store.open()
        stores.append(covers)
        return covers

    yield _open
    for covers in stores:
        await covers.aclose()
        await covers.store.close()


# ------------------------------------------------------------------ parsing


def test_main_title_and_author_surname():
    loan = wintertag()
    assert main_title(loan.title) == "Der lange Wintertag"
    assert author_surname(loan.author) == "beispiel"
    assert author_surname("von Erika Beispiel") == "beispiel"
    assert author_surname("Beispiel, Erika") == "beispiel"
    assert author_surname("Text: Erika Beispiel ; Bilder: Max Muster") == "beispiel"
    assert author_surname("") == ""


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "Reihe Beispiel. - 1. Zusammen sind wir stark!",
            ("Reihe Beispiel", "Zusammen sind wir stark!"),
        ),
        ("Reihe Beispiel. - [Band 4]. Fremde Wege", ("Reihe Beispiel", "Fremde Wege")),
        ("Reihe Beispiel. - 10. Der Schatz : ein Abenteuer", ("Reihe Beispiel", "Der Schatz")),
        ("Tiere im Wald - Hunde und Katzen", ("", "Tiere im Wald")),
        ("Reihe : die Rückkehr. - 2. Herr der Dinge", ("Reihe", "Herr der Dinge")),
        ("Ko\u0308rper und mehr", ("", "Körper und mehr")),
    ],
)
def test_series_and_volume_titles(title, expected):
    assert parse_loan_title(title) == expected


@pytest.mark.parametrize(
    ("responsibility", "surname"),
    [
        ("X", ""),  # VÖBB placeholder
        ("Illustration: Erika Beispiel ; Text: Max Muster", "muster"),
        ("Ill. von Erika Beispiel", ""),  # only an illustrator: no author
        ("Illustrationen: Erika Beispiel ; Gestaltung: Max Muster", ""),
        ("[diese Geschichte wurde von Erika Beispiel geschrieben", ""),
        ("Dorothe\u0301e Bo\u0308hlke", "böhlke"),
    ],
)
def test_author_roles(responsibility, surname):
    assert author_surname(responsibility) == surname


def test_games_are_skipped():
    game = replace(wintertag(), media_type="Konsolenspiel")
    assert loan_title(game) is None


def test_title_matching_rules():
    plain = LoanTitle("Woodland")
    assert title_matches(plain, "Woodland") == 2
    assert title_matches(plain, "Woodland Tales") == 0  # no author/series: exact only
    with_author = LoanTitle("Woodland", author="beispiel")
    assert title_matches(with_author, "Woodland Tales") == 1
    series = LoanTitle("Tatort Wiese", series="Die drei")
    assert title_matches(series, "Die drei", "Tatort Wiese", "") == 1
    assert title_matches(series, "Ganz anders", "Tatort Wiese") == 0  # series must match


# ----------------------------------------------------------- stage 1: metadata


async def test_metadata_finds_isbn_and_remembers_misses(tmp_path, opened):
    discovery = FakeDiscovery(
        [
            BookInfo(title="Ganz anderes Buch", authors=("Erika Beispiel",), isbn="9783000000048"),
            BookInfo(title="Der lange Wintertag", authors=("Beispiel, Erika",), isbn=ISBN),
        ]
    )
    covers = await opened(make(tmp_path, discovery=discovery))
    loan = wintertag()
    assert await covers.resolve_metadata([loan]) == 1
    assert discovery.calls[0] == {"title": "Der lange Wintertag", "author": "beispiel", "limit": 10}
    assert await covers.isbns_for([loan]) == {loan.barcode: ISBN}
    assert (await covers.entry(loan.barcode)).exact is False

    others = [other for other in loans() if other.barcode != loan.barcode]
    discovery.books = []
    await covers.resolve_metadata(others)
    asked = len(discovery.calls)
    await covers.resolve_metadata(others)  # misses are not asked again for two weeks
    assert len(discovery.calls) == asked
    assert await covers.isbns_for(loans()) == {loan.barcode: ISBN}


async def test_metadata_outage_caches_nothing(tmp_path, opened):
    discovery = FakeDiscovery(fail=True)
    covers = await opened(make(tmp_path, discovery=discovery))
    assert await covers.resolve_metadata(loans()) == 0
    assert len(discovery.calls) == 1  # stops at the first failure
    assert await covers.entry(wintertag().barcode) is None


# -------------------------------------------------------------- stage 2: exact


async def test_exact_match_by_branch_and_shelf_mark(tmp_path, opened):
    covers = await opened(make(tmp_path, client_cls=CatalogueClient))
    loan = wintertag()
    assert await covers.resolve_exact([loan]) == 1
    entry = await covers.entry(loan.barcode)
    assert (entry.exact, entry.item_id, entry.isbn) == (True, "AK2", EXACT_ISBN)
    assert covers.fake.calls == {"search": 1, "item": 2}
    assert await covers.resolve_exact([loan]) == 0  # done: never looked up again
    assert covers.fake.calls == {"search": 1, "item": 2}


async def test_exact_respects_the_daily_cap(tmp_path, opened):
    covers = await opened(make(tmp_path, client_cls=CatalogueClient, covers_voebb_daily_requests=6))
    loan = wintertag()
    # 6 requests: search (3) + one item (2); a second item would exceed the cap
    assert await covers.resolve_exact([loan]) == 0
    assert covers.fake.calls == {"search": 1, "item": 1}
    entry = await covers.entry(loan.barcode)
    assert entry.exact is False and entry.exact_tried_at > 0  # not retried for 30 days
    # the cap is per day and shared: nothing left for other loans today
    assert await covers._voebb_allowance(None) == 1
    others = [o for o in loans() if o.barcode != loan.barcode]
    assert await covers.resolve_exact(others) == 0
    assert covers.fake.calls == {"search": 1, "item": 1}


async def test_exact_off_when_cap_is_zero(tmp_path, opened):
    covers = await opened(make(tmp_path, client_cls=CatalogueClient, covers_voebb_daily_requests=0))
    assert await covers.resolve_exact(loans()) == 0
    assert covers.fake.calls == {}


# ------------------------------------------------------------------ images


@respx.mock
async def test_image_falls_back_to_open_library_and_is_cached(tmp_path, opened):
    dnb = respx.get("https://portal.dnb.de/opac/mvb/cover").mock(return_value=httpx.Response(404))
    ol = respx.get(f"https://covers.openlibrary.org/b/isbn/{ISBN}-M.jpg").mock(
        return_value=httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})
    )
    covers = await opened(make(tmp_path))
    assert await covers.image(ISBN) == (JPEG, "image/jpeg")
    assert await covers.image(ISBN) == (JPEG, "image/jpeg")
    assert (dnb.call_count, ol.call_count) == (1, 1)  # second time from disk


@respx.mock
async def test_missing_image_is_remembered_and_outage_is_not(tmp_path, opened):
    respx.get("https://portal.dnb.de/opac/mvb/cover").mock(return_value=httpx.Response(404))
    ol = respx.get(f"https://covers.openlibrary.org/b/isbn/{ISBN}-M.jpg").mock(
        return_value=httpx.Response(404)
    )
    covers = await opened(make(tmp_path))
    assert await covers.image(ISBN) is None
    assert await covers.image(ISBN) is None
    assert ol.call_count == 1

    respx.get("https://portal.dnb.de/opac/mvb/cover").mock(side_effect=httpx.ConnectError("x"))
    respx.get(f"https://covers.openlibrary.org/b/isbn/{EXACT_ISBN}-M.jpg").mock(
        side_effect=httpx.ConnectError("x")
    )
    assert await covers.image(EXACT_ISBN) is None
    assert not (covers.dir / f"{EXACT_ISBN}.none").exists()  # retried next time


async def test_image_rejects_non_isbn_paths(tmp_path, opened):
    covers = await opened(make(tmp_path))
    for bad in ("../../etc/passwd", "123", "9783000000017.img"):
        assert await covers.image(bad) is None
