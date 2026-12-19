import pytest

from books import BookInfo
from gateway.series_follow import UnknownFollowedSeries
from voebb import Copy, ItemDetail, SearchResult, SeriesStatement

from .test_discovery import discovery  # noqa: F401
from .test_gateway import JANUSZ, settings  # noqa: F401


def book(title, number, language="ger", isbn=""):
    return BookInfo(
        title,
        authors=("Sam Writer",),
        series="River",
        series_number=str(number),
        language=language,
        isbn=isbn,
        series_ids=("123",),
    )


async def test_follow_update_is_reader_scoped_and_can_preview(discovery):  # noqa: F811
    service = discovery.series_follow
    await service.store.reader_put("ben", "Ben")
    await service.store.reader_put("lea", "Lea")
    await service.voebb.load_readers()
    preview = await service.follow_series("River", "Ben", language="eng", dry_run=True)
    assert preview.series_key == "river" and preview.language == "eng"
    assert await service.list_followed_series("Ben") == []
    await service.follow_series("River", "Ben", language="eng", in_order=True)
    await service.follow_series("River", "Lea")
    follow = await service.follow_series("River", "Ben", notify_new=False)
    assert follow.language == "eng" and follow.in_order and not follow.notify_new
    assert await service.unfollow_series("Ben", "river", dry_run=True)
    assert await service.unfollow_series("Ben", "river")
    with pytest.raises(UnknownFollowedSeries):
        await service.followed_series_overview("Ben", "river")
    [lea] = await service.list_followed_series("Lea")
    assert lea.follow.reader == "lea"
    assert not lea.follow.in_order and lea.follow.notify_new
    assert discovery.fake_client.calls == {}


async def test_overview_uses_read_marks_exclusive_returned_loans_and_dnb(discovery):  # noqa: F811
    service = discovery.series_follow
    first = book("First", 1, "eng")
    second = book("Second", 2, "eng")
    discovery.lookup.books = [first]
    discovery.lookup.part_of = [second, book("Third", 3, "eng"), book("Fourth", 4, "eng")]
    card = service.voebb.settings.default_account
    await service.store.history_record(card, [{"title": "First", "author": "Sam Writer"}])
    await service.store.history_record(card, [])
    await service.store.read_mark(card, "second", title="Second", author="Sam Writer")
    await service.store.history_record(card, [{"title": "Fourth", "author": "Sam Writer"}])
    await service.follow_series("River", language="eng", in_order=True)
    [overview] = await service.list_followed_series()
    assert overview.follow.dnb_series_ids == ["123"]
    assert [v.read for v in overview.volumes] == [True, True, False, False]
    assert overview.next_volume.number == 3
    assert overview.volumes[3].after is None and not overview.volumes[3].watched
    assert overview.volumes[3].status == "on_loan"
    assert discovery.fake_client.calls == {}


async def test_catalogue_statements_enrich_overview_and_show_other_language(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [
        book("First", 1, "eng"),
        book("Zweiter", 2, "ger", "9783580633257"),
    ]
    catalogue = {
        "AK1": ItemDetail(
            "AK1",
            "Erster",
            languages=("Deutsch",),
            series=(SeriesStatement("River", "1"),),
            copies=(Copy(JANUSZ, "A 1", available=True),),
        ),
        "AK2": ItemDetail(
            "AK2",
            "Second",
            isbn="9783580633257",
            languages=("Englisch",),
            series=(SeriesStatement("River", "2"),),
            copies=(Copy(JANUSZ, "A 2", available=True),),
        ),
        "AK3": ItemDetail(
            "AK3",
            "An extra",
            languages=("Deutsch",),
            series=(SeriesStatement("River"),),
        ),
        "AK4": ItemDetail(
            "AK4",
            "Guide",
            languages=("Deutsch",),
            series=(SeriesStatement("River-Taschenbuch", "325"),),
        ),
    }

    async def search(query, formats=None, limit=20):
        discovery.fake_client._hit("search")
        return (
            [
                SearchResult(n, item.title, item.item_id, available=True, isbn=item.isbn)
                for n, item in enumerate(catalogue.values(), 1)
            ]
            if query == "River"
            else []
        )

    async def item(item_id):
        discovery.fake_client._hit("item")
        return catalogue[item_id]

    monkeypatch.setattr(discovery.fake_client, "search", search)
    monkeypatch.setattr(discovery.fake_client, "get_item", item)
    await service.follow_series("River", language="eng", in_order=True, watch_ahead=2)
    overview = await service.followed_series_overview("", "river")
    assert sum(discovery.fake_client.calls.values()) == overview.checked <= 3
    first, second = overview.volumes
    assert first.other_language and first.item_id == "AK1" and first.status == "at_your_libraries"
    assert second.item_id == "AK2" and second.edition_languages == ("eng",)
    assert overview.pickup_run == []
    overview = await service.followed_series_overview("", "river")
    assert [volume.number for volume in overview.volumes] == [1, 2, None]
    assert overview.volumes[-1].book.title == "An extra"
    assert overview.volumes[-1].watched is False
    assert all(v.book.title != "Guide" for v in overview.volumes)

    # A cached edition may identify reading done in a translation.
    reader = overview.follow.reader
    await service.store.read_mark(reader, "ak1", item_id="AK1")
    [overview] = await service.list_followed_series()
    assert [v.number for v in overview.pickup_run] == [2]


async def test_read_marks_distinguish_titles_with_the_same_series_prefix(discovery):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [book("River - First", 1), book("River - Second", 2)]
    await service.follow_series("River", in_order=True)
    reader = service.voebb.resolve_reader("")
    await service.store.read_mark(reader, "first", title="River - First")
    [overview] = await service.list_followed_series()
    assert [v.read for v in overview.volumes] == [True, False]
    assert overview.next_volume.number == 2
