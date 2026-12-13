from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from books import BookLookup, DnbSru, OpenLibrary, RateLimiter
from books.isbn import extract, isbn10_to_13, normalize
from books.models import BookInfo, merge, normalize_title, surname
from books.providers import parse_dnb_marcxml, parse_google_books, parse_openlibrary_search

FIX = Path(__file__).parent / "fixtures" / "books"
ISBN = json.loads((FIX / "isbns.json").read_text())


async def _no_sleep(_: float) -> None:
    return None


# ----------------------------------------------------------------------- isbn


class TestIsbn:
    def test_isbn10_converts_to_13(self):
        assert normalize("3-630-87487-8") == "9783630874876"
        assert isbn10_to_13("3630874878") == "9783630874876"

    def test_hyphens_and_spaces(self):
        assert normalize(" 978-3-630-87001-4 ") == ISBN["hard"]

    @pytest.mark.parametrize("bad", ["9783630870015", "3630874870", "123", "", "abc"])
    def test_invalid_rejected(self, bad):
        assert normalize(bad) is None

    def test_extract_from_cover_url_and_text(self):
        text = f"https://www.voebb.de/vlb/cover/{ISBN['hard']}/s and ISBN 3-630-87487-8."
        assert extract(text) == [ISBN["hard"], "9783630874876"]


class TestModels:
    def test_title_normalisation(self):
        assert normalize_title("Die Dorfgeschichte : Roman") == "dorfgeschichte"
        assert normalize_title("¬Der¬ lange Wintertag") == "lange wintertag"

    def test_surname_both_orders(self):
        assert surname("Zeh, Juli") == surname("Juli Zeh") == "zeh"

    def test_merge_fills_gaps_and_unions(self):
        a = BookInfo(title="X", authors=("A B",), isbns=("1",), sources=("dnb",))
        b = BookInfo(
            title="X", cover_url="c", isbns=("1", "2"), description="d", sources=("openlibrary",)
        )
        m = merge(a, b)
        assert m.isbns == ("1", "2") and m.cover_url == "c" and m.description == "d"
        assert m.sources == ("dnb", "openlibrary")


# ------------------------------------------------------------------- parsers


def test_dnb_marcxml():
    books = parse_dnb_marcxml((FIX / "dnb_search.xml").read_bytes())
    assert len(books) == 2
    print_ed, audio = books
    assert print_ed.title == "Die Dorfgeschichte"  # non-sort markers removed
    assert print_ed.authors == ("Juli Zeh",)
    assert print_ed.isbns == (ISBN["hard"], ISBN["ebook"])  # 020 + 776 other form
    assert print_ed.year == 2016 and print_ed.page_count == 635
    assert print_ed.publisher == "Luchterhand" and print_ed.language == "ger"
    assert "Brandenburg" in print_ed.subjects
    assert audio.isbns == (ISBN["audio"],)  # 787 related item
    assert audio.authors == ("Juli Zeh",)  # narrator (nrt) not an author
    assert audio.year == 2025  # from 008
    assert audio.publisher == "Der Hörverlag"  # 710 fallback


def test_openlibrary_search():
    (book,) = parse_openlibrary_search(json.loads((FIX / "openlibrary_search.json").read_text()))
    assert book.work_id == "OL1000001W"
    assert set(book.isbns) == {ISBN["paper"], ISBN["hard"], ISBN["ebook"]}  # junk dropped
    assert book.cover_url.endswith("/1234567-M.jpg")
    assert book.language == "ger"


def test_google_books():
    (book,) = parse_google_books(json.loads((FIX / "googlebooks_search.json").read_text()))
    assert book.isbns == (ISBN["hard"],)
    assert book.cover_url.startswith("https://")
    assert book.language == "ger" and book.year == 2016
    assert book.description


# -------------------------------------------------------------------- lookup


def _lookup() -> BookLookup:
    kw = {"user_agent": "test", "limiter": RateLimiter(0, sleep=_no_sleep)}
    return BookLookup([DnbSru(**kw), OpenLibrary(**kw)])


@respx.mock
async def test_lookup_merges_providers_and_fetches_description():
    respx.get(DnbSru.URL).mock(
        return_value=httpx.Response(200, content=(FIX / "dnb_search.xml").read_bytes())
    )
    respx.get(f"{OpenLibrary.BASE}/search.json").mock(
        return_value=httpx.Response(
            200, json=json.loads((FIX / "openlibrary_search.json").read_text())
        )
    )
    respx.get(f"{OpenLibrary.BASE}/works/OL1000001W.json").mock(
        return_value=httpx.Response(200, json={"description": {"value": "Ein Dorf."}})
    )
    book = await _lookup().by_isbn(ISBN["hard"])
    assert book is not None
    assert book.sources == ("dnb", "openlibrary")
    assert book.publisher == "Luchterhand"  # from DNB (first)
    assert book.cover_url  # from Open Library
    assert {ISBN["hard"], ISBN["paper"], ISBN["ebook"]} <= set(book.isbns)
    assert book.description == "Ein Dorf."


@respx.mock
async def test_lookup_survives_a_failing_provider():
    respx.get(DnbSru.URL).mock(return_value=httpx.Response(503))
    respx.get(f"{OpenLibrary.BASE}/search.json").mock(
        return_value=httpx.Response(
            200, json=json.loads((FIX / "openlibrary_search.json").read_text())
        )
    )
    respx.get(url__regex=r".*/works/.*").mock(return_value=httpx.Response(404))
    book = await _lookup().by_isbn(ISBN["hard"])
    assert book is not None and book.sources == ("openlibrary",)
    assert book.isbn == ISBN["hard"]  # primary ISBN = the one asked for


@respx.mock
async def test_lookup_survives_a_provider_returning_html():
    respx.get(DnbSru.URL).respond(200, content=(FIX / "dnb_search.xml").read_bytes())
    respx.get(f"{OpenLibrary.BASE}/search.json").respond(200, text="<html>Maintenance</html>")
    lookup = _lookup()
    try:
        book = await lookup.by_isbn(ISBN["hard"])
        assert book is not None and book.sources == ("dnb",)
    finally:
        await lookup.aclose()


@respx.mock
async def test_search_merges_same_work_across_providers():
    respx.get(DnbSru.URL).mock(
        return_value=httpx.Response(200, content=(FIX / "dnb_search.xml").read_bytes())
    )
    respx.get(f"{OpenLibrary.BASE}/search.json").mock(
        return_value=httpx.Response(
            200, json=json.loads((FIX / "openlibrary_search.json").read_text())
        )
    )
    books = await _lookup().search(author="Juli Zeh")
    assert len(books) == 1  # print, audio (DNB) and OL work are one work
    assert {ISBN["hard"], ISBN["audio"], ISBN["paper"]} <= set(books[0].isbns)


def test_lookup_rejects_bad_isbn():
    with pytest.raises(ValueError):
        import asyncio

        asyncio.run(_lookup().by_isbn("123"))


async def test_rate_limiter_gap_and_cap():
    slept: list[float] = []
    clock = [0.0]

    async def sleep(s: float) -> None:
        slept.append(s)
        clock[0] += s

    limiter = RateLimiter(1.0, daily_cap=2, monotonic=lambda: clock[0], sleep=sleep)
    async with limiter.slot():
        pass
    async with limiter.slot():
        pass
    assert slept == [1.0]
    from books import RateLimited

    with pytest.raises(RateLimited):
        async with limiter.slot():
            pass


@respx.mock
async def test_all_providers_down_raises_instead_of_not_found():
    from books import ProviderError

    respx.get(DnbSru.URL).mock(return_value=httpx.Response(503))
    respx.get(f"{OpenLibrary.BASE}/search.json").mock(return_value=httpx.Response(503))
    with pytest.raises(ProviderError):
        await _lookup().by_isbn(ISBN["hard"])


@respx.mock
async def test_language_filter_is_sent_to_each_provider():
    dnb = respx.get(DnbSru.URL).mock(
        return_value=httpx.Response(200, content=(FIX / "dnb_search.xml").read_bytes())
    )
    ol = respx.get(f"{OpenLibrary.BASE}/search.json").mock(
        return_value=httpx.Response(
            200, json=json.loads((FIX / "openlibrary_search.json").read_text())
        )
    )
    books = await _lookup().search(author="Juli Zeh", language="ger")
    assert dnb.calls.last.request.url.params["query"] == 'per="Juli Zeh" and spr="ger"'
    assert ol.calls.last.request.url.params["language"] == "ger"
    assert books and all(b.language == "ger" for b in books)
    await _lookup().search(author="Juli Zeh")
    assert "spr=" not in dnb.calls.last.request.url.params["query"]
    assert "language" not in ol.calls.last.request.url.params


# --- real responses captured 2026-12-11 (public bibliographic data, DNB = CC0) ---------


def test_dnb_live_search_parses():
    books = parse_dnb_marcxml((FIX / "dnb_live_search.xml").read_bytes())
    assert books and all(b.title and b.sources == ("dnb",) for b in books)
    assert any(b.title.startswith("Unterleuten") and "Zeh" in " ".join(b.authors) for b in books)
    assert any(b.isbn.startswith("978") for b in books)
    assert all("\x98" not in b.title for b in books)


def test_dnb_live_series_volumes_from_partof():
    books = parse_dnb_marcxml((FIX / "dnb_live_partof.xml").read_bytes())
    numbered = {b.series_number: b for b in books if b.series_number}
    assert {"10", "14", "16"} <= set(numbered)
    assert numbered["14"].title == "Ach du Schreck!"
    assert numbered["14"].series == "Die Schule der magischen Tiere"
    assert "1140553771" in numbered["14"].series_ids
    assert all("\x98" not in b.title and "\x9c" not in b.series for b in books)


def test_openlibrary_live_search_parses():
    books = parse_openlibrary_search(json.loads((FIX / "openlibrary_live_search.json").read_text()))
    assert [b.title for b in books] == ["Unterleuten", "Unterleuten"]
    assert books[0].isbn == "9783630874876" and books[0].openlibrary_work == "OL20051146W"


def test_relevance_puts_the_authors_own_books_first():
    from books.lookup import relevance

    mention = BookInfo("Der Polarkreis", ("Liza Marklund",), subtitle="Kriminalroman")
    about = BookInfo("Als Astrid Lindgren mit Erich Kästner tanzte", ("Roswitha Budeus-Budde",))
    own = BookInfo("Emil und die Detektive", ("Erich Kästner",))
    assert relevance(mention, "Kästner") == 0
    assert relevance(own, "kastner") == 2  # accents and case do not matter
    assert relevance(about, "Kästner") == 2
    assert relevance(own, "Erich Kästner Emil") == 1  # title has some of the words
    assert relevance(own, "9783791530123") == 0  # an ISBN search keeps the providers' order
    ranked = sorted([mention, about, own], key=lambda b: -relevance(b, "Kästner"))
    assert ranked == [about, own, mention]
