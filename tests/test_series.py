from books import BookInfo
from gateway.series import (
    PUBLISHER_SERIES,
    CatalogueEdition,
    Volume,
    catalogue_volume,
    group_volumes,
    series_progress,
)
from voebb import Copy, ItemDetail


def test_order_holds_back_continuations_and_separates_unnumbered_volumes():
    books = [
        BookInfo("First", series="River", series_number="1"),
        BookInfo("Second", series="River", series_number="2"),
        BookInfo("Third", series="River", series_number="3"),
        BookInfo("Loose story", series="River"),
        BookInfo("Afterwards", series="River: North", series_number="1"),
        BookInfo("Further", series="River - North", series_number="2"),
    ]
    volumes = group_volumes(books, "River")
    options = dict(series="River", in_order=True, watch_ahead=1)
    progress = series_progress(volumes, {"river:1"}, **options)
    assert progress.suggest_in_order
    assert progress.next_volume.key == "river:2"
    assert [(v.read, v.next, v.watched, v.after) for v in progress.volumes] == [
        (True, False, False, None),
        (False, True, True, None),
        (False, False, False, 2),
        (False, False, False, 3),
        (False, False, False, 3),
        (False, False, False, None),
    ]
    assert progress.volumes[-1].number is None
    finished_main = series_progress(volumes, {"river:1", "river:2", "river:3"}, **options)
    assert finished_main.next_volume.key == "river north:1"
    skipped = series_progress(volumes, {"river:3"}, **options)
    assert skipped.next_volume.key == "river:1"
    assert [v.after for v in skipped.volumes if v.series] == [2, 2]


def test_numbered_titles_identify_continuations_without_series_fields():
    volumes = group_volumes(
        [
            BookInfo("River (1). First"),
            BookInfo("River - North (2). Second"),
            BookInfo("River - Bonus"),
        ],
        "River",
    )
    assert [(v.series, v.number) for v in volumes] == [("", 1), ("River - North", 2)]
    assert PUBLISHER_SERIES.search("Mentor-Lektüre-Durchblick")
    assert PUBLISHER_SERIES.search("Konsolenspiele für Nintendo Switch")


def test_watch_ahead_all_and_unordered_reading():
    volumes = [Volume(n, BookInfo(f"Story {n}")) for n in (1, 3, 5, None)]
    for in_order, ahead, expected in [
        (True, 2, [1, 3]),
        (True, 0, [1, 3, 5]),
        (False, 1, [1, 3, 5]),
    ]:
        result = series_progress(
            volumes, set(), series="River", in_order=in_order, watch_ahead=ahead
        )
        assert not result.suggest_in_order
        assert result.next_volume.number == 1
        assert [v.number for v in result.volumes if v.watched] == expected
    loose = series_progress(volumes[-1:], set(), series="River", in_order=False, watch_ahead=0)
    assert loose.next_volume is None and not loose.volumes[0].watched


def test_unordered_next_uses_group_order_before_volume_numbers():
    volumes = group_volumes(
        [
            BookInfo("First", series="River", series_number="10"),
            BookInfo("Second", series="River", series_number="11"),
            BookInfo("River - North (1). Third"),
        ],
        "River",
    )
    options = dict(series="River", in_order=False, watch_ahead=1)
    assert series_progress(volumes, {"river:10"}, **options).next_volume.key == "river:11"
    assert (
        series_progress(volumes, {"river:10", "river:11"}, **options).next_volume.key
        == "river north:1"
    )


def test_after_points_to_the_volume_that_opens_each_watch_slot():
    volumes = [Volume(n, BookInfo(f"Story {n}")) for n in (1, 2, 10, 11)]
    result = series_progress(volumes, set(), series="River", in_order=True, watch_ahead=2)
    assert [v.after for v in result.volumes] == [None, None, 1, 2]
    assert not result.suggest_in_order  # two disjoint pairs, no majority run


def test_language_choice_and_pickup_run():
    volumes = group_volumes(
        [
            BookInfo("Erster", series="River", series_number="1", language="ger"),
            BookInfo("First", series="River", series_number="1", language="eng"),
        ],
        "River",
        language="eng",
    )
    [one] = volumes
    assert one.book.title == "First"
    home = ["Home"]
    english = CatalogueEdition(
        ItemDetail("A", "First", copies=(Copy("Home", "A", available=True),)), ("eng",)
    )
    german = CatalogueEdition(
        ItemDetail("B", "Erster", copies=(Copy("Home", "B", available=True),)), ("ger",)
    )
    options = dict(series="River", in_order=True, watch_ahead=0, language="eng")
    first = catalogue_volume(one, [german, english], "eng", home)
    assert first.item_id == "A" and not first.other_language
    two = Volume(2, BookInfo("Zweiter"))
    fallback = catalogue_volume(two, [german], "eng", home)
    assert fallback.item_id == "B" and fallback.other_language
    three = catalogue_volume(Volume(3, BookInfo("Third")), [english], "eng", home)
    result = series_progress([first, fallback, three], set(), **options)
    assert [v.number for v in result.pickup_run] == [1]
    result = series_progress([first, three], set(), **options)
    assert [v.number for v in result.pickup_run] == [1]  # 2 is unknown
    second = catalogue_volume(two, [english], "eng", home)
    result = series_progress([first, second, three], set(), **options)
    assert [v.number for v in result.pickup_run] == [1, 2, 3]
    assert [
        v.number for v in series_progress([first, second], {"river:1"}, **options).pickup_run
    ] == [2]
