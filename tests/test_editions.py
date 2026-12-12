"""Editions: wishes prefer the printed book, all VÖBB versions shown (docs/DISCOVERY.md)."""

from __future__ import annotations

import pytest

from gateway.discovery import editions_of, is_print, rank_matches
from voebb import Copy, ItemDetail, SearchResult

from .test_discovery import KAFKA, discovery  # noqa: F401  (fixture re-use)
from .test_gateway import settings  # noqa: F401
from .test_web import csrf, login

BOOK = SearchResult(
    1,
    "Woodwalkers. - 1. Carags Verwandlung",
    "AKBOOK",
    "Katja Brandis",
    media_type="Buch",
    available=False,
    availability="Entliehen",
)
CD = SearchResult(
    2,
    "Woodwalkers. - 1. Carags Verwandlung [Tonträger]",
    "AKCD",
    "Katja Brandis",
    media_type="CD",
    available=True,
    availability="Verfügbar",
)
EBOOK = SearchResult(
    3,
    "Woodwalkers 1",
    "AKEBOOK",
    "Katja Brandis",
    media_type="eBook",
    available=True,
    availability="Verfügbar",
)


def test_print_beats_a_free_audiobook():
    assert is_print(BOOK) and not is_print(CD) and not is_print(EBOOK)
    assert rank_matches([CD, EBOOK, BOOK])[0] is BOOK
    assert rank_matches([CD, EBOOK])[0] is CD  # no book: the free one
    exact = SearchResult(4, "Woodwalkers", "AKCD2", media_type="CD", isbn="9783000000001")
    assert rank_matches([BOOK, exact], edition="9783000000001")[0] is exact  # scanned edition


def test_editions_list_printed_first_without_duplicates():
    eds = editions_of([CD, BOOK, EBOOK, CD])
    assert [e["item_id"] for e in eds] == ["AKBOOK", "AKCD", "AKEBOOK"]
    assert eds[0]["print"] and not eds[1]["print"]


async def test_wish_from_discover_resolves_to_the_book(discovery):  # noqa: F811
    async def search(query, formats=None, limit=20, **kw):
        return [CD, BOOK, EBOOK]

    discovery.fake_client.search = search
    entry = await discovery.voebb.wishlist_add_book(title=BOOK.title, author="Katja Brandis")
    after = await discovery.resolve_wishlist(entry)
    assert after.item_id == "AKBOOK"
    eds = await discovery.editions("AKBOOK")  # remembered for the wishlist page
    assert {e["item_id"] for e in eds} == {"AKBOOK", "AKCD", "AKEBOOK"}


async def test_series_volume_lists_every_edition(discovery):  # noqa: F811
    async def search(query, formats=None, limit=20, **kw):
        return [CD, BOOK]

    discovery.fake_client.search = search
    overview = await discovery.series_overview(
        series="Woodwalkers", volumes=[{"number": 1, "title": BOOK.title, "author": "Brandis"}]
    )
    volume = overview.volumes[0]
    assert volume.item_id == "AKBOOK"
    assert [e["media_type"] for e in volume.editions] == ["Buch", "CD"]


@pytest.fixture
def wished_cd(tmp_path):
    """A web client whose reader 'anna' watches the audiobook CD; item pages cached."""
    from .test_web import web_client

    with web_client(tmp_path) as web:
        service = web.app.state.service  # type: ignore[attr-defined]
        discovery = web.app.state.discovery  # type: ignore[attr-defined]
        call = web.portal.call
        call(
            lambda: service.store.wishlist_add(
                "anna", "AKCD", title=BOOK.title, author="Katja Brandis", note="birthday"
            )
        )
        cd = ItemDetail(
            item_id="AKCD",
            title=CD.title,
            media_type="CD",
            copies=(Copy(branch="Pankow: Bibliothek am Wasserturm"),),
        )
        call(lambda: service.store.cache_put("item:AKCD", cd, 3600))
        web.discovery = discovery  # type: ignore[attr-defined]
        yield web


def test_wishlist_offers_the_book_for_an_audiobook_wish(wished_cd):
    web = wished_cd
    login(web, "/web/wishlist")
    page = web.get("/web/wishlist").text
    assert "Look for the book" in page and "Switch to the book" not in page  # not looked up yet

    async def search(query, formats=None, limit=20, **kw):
        return [CD, BOOK, EBOOK]

    for fake in web.fakes.values():  # type: ignore[attr-defined]
        fake.search = search
    token = csrf(web, "/web/wishlist")
    r = web.post(
        "/web/wishlist/editions", data={"csrf": token, "account": "anna", "item_id": "AKCD"}
    )
    assert r.status_code == 303
    page = web.get("/web/wishlist").text
    assert "1 printed edition found." in page
    assert "Other editions:" in page and 'value="AKBOOK"' in page and "Switch to the book" in page

    bad = web.post(
        "/web/wishlist/switch",
        data={"csrf": token, "account": "anna", "item_id": "AKCD", "to": "AKOTHER"},
    )
    assert "not one of this wish" in bad.text  # only versions found for this wish
    web.post(
        "/web/wishlist/switch",
        data={"csrf": token, "account": "anna", "item_id": "AKCD", "to": "AKBOOK"},
    )
    service = web.app.state.service  # type: ignore[attr-defined]
    wishes = web.portal.call(service.wishlist, "anna")
    assert [(e.item_id, e.note) for e in wishes] == [("AKBOOK", "birthday")]  # note kept
    page = web.get("/web/wishlist").text
    assert "now watching the book" in page and "Switch to the book" not in page
    assert "Other editions:" in page  # the CD and eBook stay one click away


def test_book_page_groups_versions_with_a_wish_button_each(wished_cd):
    web = wished_cd
    login(web, "/web/book")

    async def search(query, formats=None, limit=20, **kw):
        return [CD, BOOK, EBOOK]

    for fake in web.fakes.values():  # type: ignore[attr-defined]
        fake.search = search
    page = web.get("/web/book", params={"title": BOOK.title, "author": "Katja Brandis"}).text
    books, other = page.index(">Books<"), page.index(">Other formats<")
    assert books < page.index("AKBOOK") < other < page.index('value="AKEBOOK"')
    assert page.count('action="/web/wishlist"') == 3
