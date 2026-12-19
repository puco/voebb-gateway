"""DiscoveryService with a fake metadata lookup and the FakeClient from test_gateway."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import pytest

from books import BookInfo
from gateway.app import build_service
from gateway.discovery import DiscoveryService, match_results
from voebb import BudgetExhausted, Throttle
from voebb.parsers import parse_search_results

from .conftest import soup
from .test_gateway import FakeClient, settings  # noqa: F401  (fixture re-use)

KAFKA = BookInfo(
    title="Die Verwandlung",
    authors=("Franz Kafka",),
    isbn="9783580633257",
    isbns=("9783580633257",),
    subjects=("Erzählung",),
    sources=("dnb",),
)
THIS_YEAR = datetime.now().year


class FakeLookup:
    def __init__(self) -> None:
        self.books = [KAFKA]
        self.part_of: list[BookInfo] = []
        self.calls = 0

    async def by_isbn(self, isbn: str, *, with_description: bool = True):
        self.calls += 1
        return next((b for b in self.books if isbn in b.isbns), None)

    async def search(self, **kw):
        self.calls += 1
        if kw.get("author"):
            return [b for b in self.books if any(kw["author"].split()[-1] in a for a in b.authors)]
        return list(self.books)

    async def series_volumes(self, series_ids, *, limit=100, strict=False):
        self.calls += 1
        return [b for b in self.part_of if set(b.series_ids) & set(series_ids)]

    async def aclose(self) -> None:
        pass


@pytest.fixture
async def discovery(settings):  # noqa: F811
    fake = FakeClient(Throttle(daily_budget=50, state_file=settings.throttle_state_path))
    service = build_service(settings, client=fake)  # type: ignore[arg-type]
    await service.store.open()
    d = DiscoveryService(settings, service, FakeLookup())  # type: ignore[arg-type]
    d.fake_client = fake  # type: ignore[attr-defined]
    yield d
    await service.store.close()


def test_match_by_isbn_and_by_title_author():
    results = parse_search_results(soup("search.html"))
    matched = match_results(KAFKA, results)
    assert matched[0].isbn == "9783580633257"  # exact ISBN first
    assert len(matched) >= 2  # other editions matched by title + author
    other = BookInfo(title="Der Process", authors=("Franz Kafka",))
    assert match_results(other, results) == []


async def test_find_in_voebb_uses_one_search_and_caches_metadata(discovery):
    found = await discovery.find_in_voebb(isbn="9783580633257")
    assert found.voebb.checked and found.voebb.in_catalogue
    assert found.voebb.available_now is True
    assert discovery.fake_client.calls["search"] == 1
    await discovery.find_in_voebb(isbn="978-3-580-63325-7")
    assert discovery.lookup.calls == 1  # metadata cached
    assert discovery.fake_client.calls["search"] == 1  # VÖBB search cached


async def test_discover_caps_voebb_checks(discovery, settings):  # noqa: F811
    discovery.lookup.books = [
        BookInfo(title=f"Buch {i}", authors=("Autor X",), sources=("dnb",)) for i in range(6)
    ]
    found = await discovery.discover(query="x", limit=6)
    checked = [d for d in found if d.voebb.checked]
    assert len(checked) == settings.discovery_voebb_checks
    assert "budget" in found[-1].voebb.note


async def test_voebb_budget_exhaustion_degrades_gracefully(discovery):
    discovery.fake_client.fail_with = BudgetExhausted("daily budget used up")
    found = await discovery.find_in_voebb(isbn="9783580633257")
    assert found.book.title == "Die Verwandlung"
    assert found.voebb.checked is False and "budget" in found.voebb.note


async def test_follow_author_first_run_seeds_then_reports_new(discovery):
    sent = []

    async def capture(kind, title, message, **data):
        sent.append((kind, message))

    discovery.voebb.notifier.send = capture  # type: ignore[method-assign]
    discovery.settings.ttl_metadata = 0  # fetch new metadata on the next release check
    old = BookInfo(title="Altes Buch", authors=("Juli Zeh",), year=THIS_YEAR, sources=("dnb",))
    discovery.lookup.books = [old]
    await discovery.follow("Juli Zeh")
    assert await discovery.check_new_releases() == []  # first run: seed only
    new = BookInfo(title="Neues Buch", authors=("Juli Zeh",), year=THIS_YEAR, sources=("dnb",))
    discovery.lookup.books = [old, new]
    found = await discovery.check_new_releases()
    assert [d.book.title for d in found] == ["Neues Buch"]
    assert sent and sent[0][0] == "new_releases"
    assert await discovery.check_new_releases() == []  # not reported twice


async def test_metadata_cache_distinguishes_search_depth(discovery):
    async def lookup_search(*, limit, **criteria):
        return [BookInfo(title=f"Book {i}") for i in range(limit)]

    discovery.lookup.search = lookup_search
    assert len(await discovery.search_books(query="series", limit=1)) == 1
    assert len(await discovery.search_books(query="series", limit=25)) == 25


async def test_reading_history_records_loans(discovery):
    await discovery.voebb.account()
    history = await discovery.voebb.reading_history()
    assert len(history) == 5
    assert history[0]["returned_at"] is None


# ------------------------------------------------------------------ series


def test_group_volumes_numbers_filters_spin_offs_and_publisher_lines():
    from gateway.series import group_volumes, volume_number

    def b(title, series="", number="", **kw):
        return BookInfo(title=title, series=series, series_number=number, **kw)

    books = [
        b("Waldläufer (1). Der Anfang", "Waldläufer", "1", isbn="9780000000011"),
        b("Waldläufer (1). Der Anfang [Hörbuch]", "Waldläufer", "1", isbn="9780000000028"),
        b("Waldläufer (2). Die Spur", "Waldläufer"),  # number only in the title
        b("Waldläufer - die Spur", "Beispiel-Taschenbuch", "Band 51307"),  # publisher line
        b("Waldläufer - das offizielle Kochbuch"),  # spin-off
        b("Waldläufer – Die Rückkehr (Staffel 2, Band 6). Zeit", "Waldläufer"),
        b("Andere Reihe (3). Fremd", "Andere Reihe", "3"),
    ]
    assert volume_number(books[3]) is None
    volumes = group_volumes(books, "Waldläufer")
    numbered = [(v.number, v.book.isbn) for v in volumes if v.number]
    assert numbered == [(1, "9780000000011"), (2, ""), (6, "")]  # printed edition preferred
    assert not any("Koch" in v.book.title or "Andere" in v.book.title for v in volumes)


async def test_series_overview_marks_loans_and_checks_the_rest(discovery):
    await discovery.voebb.account()  # series reads account data from cache only
    overview = await discovery.series_overview(
        series="Beispiel",
        volumes=[
            {"number": 1, "title": "Der lange Wintertag"},  # on loan (fixture)
            {"number": 2, "title": "Die Verwandlung", "author": "Franz Kafka"},
            {"number": 3, "title": "Gibt es nicht", "author": "Niemand"},
            {"number": 4, "title": "Auch nicht"},
        ],
        max_checks=2,
    )
    by = {v.number: v for v in overview.volumes}
    assert by[1].status == "on_loan" and by[1].on_loan_by
    assert by[2].status == "at_your_libraries" and by[2].item_id  # Janusz-Korczak is preferred
    assert by[2].branches == ["Pankow: Janusz-Korczak-Bibliothek"]
    assert by[3].status == "not_in_voebb"
    assert by[4].status == "not_checked" and "limit" in by[4].note
    assert overview.checked == 2
    assert discovery.fake_client.calls["search"] == 2 and discovery.fake_client.calls["item"] == 1
    other = await discovery.series_overview(
        volumes=[{"number": 2, "title": "Die Verwandlung", "author": "Franz Kafka"}],
        branches=["Philipp-Schaeffer"],
    )
    assert other.volumes[0].status == "elsewhere"


async def test_wish_by_isbn_keeps_branch_filter(discovery):
    entry = await discovery.voebb.wishlist_add_book(
        title="Die Verwandlung", author="Franz Kafka", branches=["Pankow"]
    )
    assert entry.pending and entry.branches == ["Pankow"]
    after = await discovery.resolve_wishlist(entry)
    assert after.item_id.startswith("AK") and after.branches == ["Pankow"]


async def test_wish_normalizes_isbn_and_bad_legacy_row_does_not_stall_poller(discovery):
    service = discovery.voebb
    bad = await discovery.store.wishlist_add("default", "find:9780000000000")
    entry = await service.wishlist_add_book(isbn="978-3-580-63325-7")
    assert entry.item_id == "find:9783580633257"
    with pytest.raises(ValueError, match="valid ISBN"):
        await service.wishlist_add_book(isbn="9780000000000")
    assert (await discovery.resolve_wishlist(bad)).last_error == "invalid ISBN"
    assert (await discovery.store.wishlist_next_due(86400)).item_id == entry.item_id


def test_group_volumes_gives_a_continuation_its_own_numbers():
    from gateway.series import group_volumes, sort_volumes

    def b(title, series="", number="", **kw):
        return BookInfo(title=title, series=series, series_number=number, **kw)

    books = [
        b("Waldläufer - der Anfang", "Waldläufer", "1", year=2016),
        b("Waldläufer - die Spur", "Waldläufer", "2", year=2016),
        b("Waldläufer - die Rückkehr - Das Erbe", "Waldläufer - die Rückkehr", "1", year=2021),
        b("Das Erbe [Hörbuch]", "Waldläufer - die Rückkehr", "1", year=2021),
        b("Herr der Dinge", "Waldläufer : die Rückkehr", "2", year=2022),
        b("Waldläufer - die Rückkehr - Herr der Dinge", year=2022),  # = volume 2, no number
        b("Waldläufer - die Spur", year=2016),  # = volume 2 of the first series
        b("Waldläufer - das Geheimnis", "Waldläufer", year=2019),  # explicit unnumbered member
    ]
    volumes = group_volumes(books, "Waldläufer")
    assert [(v.series, v.number, v.book.title) for v in volumes] == [
        ("", 1, "Waldläufer - der Anfang"),
        ("", 2, "Waldläufer - die Spur"),
        ("", None, "Waldläufer - das Geheimnis"),
        ("Waldläufer - die Rückkehr", 1, "Waldläufer - die Rückkehr - Das Erbe"),
        ("Waldläufer - die Rückkehr", 2, "Herr der Dinge"),
    ]
    volumes[2].number = 3  # filled in later from the VÖBB title
    assert [(v.series, v.number) for v in sort_volumes(volumes[::-1])] == [
        ("Waldläufer - die Rückkehr", 1),
        ("Waldläufer - die Rückkehr", 2),
        ("", 1),
        ("", 2),
        ("", 3),
    ]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "Waldläufer. - [Band 5]. Feindliche Spuren. - [Band 5]",
            ("Waldläufer", 5, "Feindliche Spuren"),
        ),
        (
            "Waldläufer : die Rückkehr. - 2. Herr der Dinge : Roman",
            ("Waldläufer: die Rückkehr", 2, "Herr der Dinge"),
        ),
        ("Waldläufer. - Band 2. Die Spur / Erika Beispiel", ("Waldläufer", 2, "Die Spur")),
        ("Waldläufer (5). Feindliche Spuren", ("Waldläufer", 5, "Feindliche Spuren")),
        ("Reihe (Staffel 2, Band 6). Zeit", ("Reihe", 6, "Zeit")),
        ("Tag der Rache. - 6", None),  # a volume without its series' name
        ("Der Process. - 3. Aufl.", None),
        ("Der Process", None),
    ],
)
def test_parse_series_title(title, expected):
    from gateway.series import parse_series_title

    part = parse_series_title(title)
    assert (part and (part.series, part.number, part.title)) == expected


def test_first_author_and_sub_series_key():
    from gateway.series import first_author, series_key, sub_series_key

    assert first_author("Erika Beispiel ; Zeichnungen von Max Muster. - Verlag") == "Erika Beispiel"
    assert first_author("Beispiel, Erika") == "Erika Beispiel"
    assert first_author("von Erika Beispiel") == "Erika Beispiel"
    assert first_author("Anna Bell, Carl Dorn") == "Anna Bell"  # a list, not "Last, First"
    for name in (
        "Waldläufer - die Rückkehr",
        "Waldläufer : die Rückkehr",
        "Waldläufer: die Rückkehr",
    ):
        assert sub_series_key(name) == "waldläufer die rückkehr"
        assert series_key(name).startswith("waldläufer")
    assert sub_series_key("Waldläufer / Erika Beispiel") == "waldläufer"


def test_loan_matching_needs_the_volume_not_just_the_series():
    from gateway.series import Volume, loan_matches

    v5 = Volume(5, BookInfo(title="Waldläufer (5). Feindliche Spuren", series="Waldläufer"))
    assert loan_matches(v5, "Waldläufer. - 5. Feindliche Spuren : Roman")
    assert loan_matches(v5, "Feindliche Spuren / Erika Beispiel")
    assert not loan_matches(v5, "Waldläufer. - 2. Die Spur")
    bare = Volume(None, BookInfo(title="Waldläufer - feindliche Spuren"))
    assert not loan_matches(bare, "Waldläufer. - 2. Die Spur")


async def test_series_overview_keeps_title_only_continuation_editions_out_of_main(discovery):
    discovery.lookup.books = [
        BookInfo("Erster", series="Reihe", series_number="1", isbn="111", year=2018),
        BookInfo("Neu Eins", series="Reihe - Die Rückkehr", series_number="1", isbn="333"),
        BookInfo("Reihe - Die Rückkehr (1). Neu Eins", isbn="444", year=2023),
    ]
    overview = await discovery.series_overview(series="Reihe", max_checks=0)
    main, continuation = overview.volumes
    assert [b.isbn for b in main.books] == ["111"]
    assert {b.isbn for b in continuation.books} == {"333", "444"}
    assert continuation.number == main.number == 1


async def test_series_overview_fills_gaps_from_the_dnb_series_record(discovery):
    linked = ("1000000001",)
    discovery.lookup.books = [
        BookInfo(title="Erster Fund", series="Waldläufer", series_number="1", series_ids=linked)
    ]
    discovery.lookup.part_of = [
        BookInfo(title="Zweiter Fund", series="Waldläufer", series_number="2", series_ids=linked),
        BookInfo(
            title="Dritter Fund", series="Waldläufer", series_number="Band 3", series_ids=linked
        ),
        BookInfo(title="Fremd", series="Andere Reihe", series_number="4", series_ids=("9",)),
    ]
    overview = await discovery.series_overview(series="Waldläufer", max_checks=0)
    assert discovery.fake_client.calls == {}
    assert [(v.number, v.book.title) for v in overview.volumes] == [
        (1, "Erster Fund"),
        (2, "Zweiter Fund"),
        (3, "Dritter Fund"),
    ]
    calls = discovery.lookup.calls
    await discovery.series_overview(series="Waldläufer", max_checks=0)
    assert discovery.lookup.calls == calls  # searches and series volumes are cached


async def test_scanned_edition_missing_from_title_search_gets_an_isbn_search(discovery):
    other = BookInfo(title="Die Verwandlung", authors=("Franz Kafka",), isbn="9783000000010")
    discovery.lookup.books = [replace(other, isbns=("9783000000010",))]
    found = await discovery.find_in_voebb(isbn="9783000000010")
    assert found.voebb.checked and found.voebb.matches  # other editions still listed
    assert discovery.fake_client.calls["search"] == 2  # title search + ISBN search
