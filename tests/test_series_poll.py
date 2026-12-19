from dataclasses import replace
from unittest.mock import AsyncMock

from books import ProviderError
from gateway.poller import Poller
from gateway.series_follow import WEEK
from voebb import BACKGROUND, Copy, ItemDetail, SearchResult

from .test_discovery import discovery  # noqa: F401
from .test_gateway import JANUSZ, WASSERTURM, settings  # noqa: F401
from .test_series_follow import book


async def test_shelf_poll_only_checks_watched_and_dedupes_by_branch(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [book("First", 1, "eng"), book("Second", 2, "eng")]
    await service.follow_series("River", language="eng", in_order=True, notify_new=False)
    hits = []
    copies = (
        Copy(JANUSZ, "A 1", available=True),
        Copy(f"{JANUSZ} 2", "A 2", available=True),
        Copy(WASSERTURM, "Elsewhere", available=True),
    )

    async def search(query, formats=None, limit=20):
        assert BACKGROUND.get()
        hits.append(query)
        return [SearchResult(1, "First", "AK1", author="Sam Writer")]

    async def item(item_id):
        assert BACKGROUND.get()
        hits.append(item_id)
        return ItemDetail(item_id, "First", languages=("Englisch",), copies=copies)

    received = AsyncMock()
    monkeypatch.setattr(service.voebb.notifier, "send", received)
    monkeypatch.setattr(discovery.fake_client, "search", search)
    monkeypatch.setattr(discovery.fake_client, "get_item", item)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series()
    assert not BACKGROUND.get()
    assert hits == ["First writer", "AK1"]
    assert received.await_count == 2
    events = await service.store.recent_events()
    assert {e["kind"] for e in events} == {"series_next_available"}
    assert {e["branch"] for e in events} == {JANUSZ, f"{JANUSZ} 2"}
    assert {e["shelf_mark"] for e in events} == {"A 1", "A 2"}
    assert {e["volume"] for e in events} == {1}
    await poller.poll_followed_series()
    assert received.await_count == 2 and hits == ["First writer", "AK1"]

    async def expire_check():
        [row] = await service.store.series_follows()
        state = dict(row["shelf_state"])
        state["river:1"] = {**state["river:1"], "checked_at": 0}
        await service.store.series_poll_update(row, shelf_state=state)
        await service.store.cache_expire("item:AK1")

    await expire_check()
    await poller.poll_followed_series()
    assert received.await_count == 2
    copies = (replace(copies[0], available=False), copies[1], copies[2])
    await expire_check()
    await poller.poll_followed_series()
    copies = (replace(copies[0], available=True), copies[1], copies[2])
    await expire_check()
    await poller.poll_followed_series()
    assert received.await_count == 3
    assert (await service.store.recent_events(1))[0]["branch"] == JANUSZ


async def test_weekly_dnb_baseline_dedup_and_in_order_new_volume(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [book("First", 1)]
    discovery.lookup.part_of = [book("First", 1), book("Second", 2)]
    await service.follow_series("River", in_order=True, notify_shelf=False)
    received = AsyncMock()
    monkeypatch.setattr(service.voebb.notifier, "send", received)
    poller = Poller(service.voebb, service.settings, discovery)

    await poller.poll_followed_series(shelf=False)
    assert await service.store.recent_events() == []
    [row] = await service.store.series_follows()
    assert row["known_volume_keys"] == ["river:1", "river:2"]
    assert row["dnb_series_ids"] == ["123"]

    # An additional edition of volume 2 is not a new work.
    discovery.lookup.part_of += [book("Second, English edition", 2, "eng"), book("Third", 3)]
    before = discovery.lookup.calls
    await poller.poll_followed_series(shelf=False)
    assert discovery.lookup.calls == before
    await service.store.series_poll_update(row, last_new_check=row["last_new_check"] - WEEK)
    await service.store.cache_expire("meta:series-partof:123")
    await poller.poll_followed_series(shelf=False)
    [row] = await service.store.series_follows()
    assert row["pending_volume_keys"] == ["river:3"]
    assert await service.store.recent_events() == []

    await service.store.read_mark(row["reader"], "first", title="First")
    await service.store.read_mark(row["reader"], "second", title="Second")
    await poller.poll_followed_series(shelf=False)
    [event] = await service.store.recent_events()
    assert event["kind"] == "series_new_volume"
    assert event["title"] == "Third"
    assert event["volume_key"] == "river:3"
    await poller.poll_followed_series(shelf=False)
    assert received.await_count == 1
    assert discovery.fake_client.calls == {}


async def test_failed_weekly_baseline_does_not_seed_or_immediately_retry(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    await service.follow_series("River", dnb_series_ids=["123"], notify_shelf=False)
    lookup = AsyncMock(side_effect=ProviderError("offline fixture outage"))
    monkeypatch.setattr(discovery.lookup, "series_volumes", lookup)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series(shelf=False)
    await poller.poll_followed_series(shelf=False)
    assert lookup.await_count == 1
    [row] = await service.store.series_follows()
    assert row["known_volume_keys"] is None
    assert row["last_new_check"] is not None
    assert await service.store.recent_events() == []


async def test_poll_with_one_check_reuses_the_record_across_rounds(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    service.settings.series_poll_voebb_checks = 1
    discovery.lookup.books = [book("First", 1, "eng")]
    await service.follow_series("River", language="eng", in_order=True, notify_new=False)
    search = AsyncMock(return_value=[SearchResult(1, "First", "AK1", author="Sam Writer")])
    item = AsyncMock(
        return_value=ItemDetail(
            "AK1",
            "First",
            languages=("Englisch",),
            copies=(Copy(JANUSZ, "A 1", available=True),),
        )
    )
    monkeypatch.setattr(discovery.fake_client, "search", search)
    monkeypatch.setattr(discovery.fake_client, "get_item", item)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series()
    assert search.await_count == 1 and item.await_count == 0
    await service.store.cache_expire(service.voebb._search_key("First writer", None, ""))
    await poller.poll_followed_series()
    assert search.await_count == 1 and item.await_count == 1
    [event] = await service.store.recent_events()
    assert event["kind"] == "series_next_available"


async def test_poll_skips_loose_title_matches_and_caps_explicit_unnumbered_volumes(
    discovery,  # noqa: F811
    monkeypatch,
):
    from books import BookInfo

    service = discovery.series_follow
    discovery.lookup.books = [
        book("First", 1),
        book("Second", 2),
        *[BookInfo(f"Down the River {i}x") for i in range(17)],
        *[BookInfo(f"Bonus story {i}", series="River") for i in range(15)],
    ]
    await service.follow_series("River", notify_new=False)
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(discovery.fake_client, "search", search)
    [overview] = await service.list_followed_series()
    assert [v.key for v in overview.volumes if v.watched] == ["river:1", "river:2"]
    assert len(overview.volumes) == 12
    assert all("Down the River" not in v.book.title for v in overview.volumes)
    await Poller(service.voebb, service.settings, discovery).poll_followed_series()
    assert [call.args[0] for call in search.await_args_list] == ["First writer", "Second writer"]


async def test_poll_skips_household_loan_and_opens_next_watch_slot(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [book("First", 1, "eng"), book("Second", 2, "eng")]
    await service.store.history_record(
        service.settings.default_account, [{"title": "First", "author": "Sam Writer"}]
    )
    await service.follow_series("River", language="eng", in_order=True, notify_new=False)

    async def search(query, formats=None, **kwargs):
        title = query.split()[0]
        return [SearchResult(1, title, title, author="Sam Writer")]

    search_mock = AsyncMock(side_effect=search)
    monkeypatch.setattr(discovery.fake_client, "search", search_mock)
    monkeypatch.setattr(
        discovery.fake_client,
        "get_item",
        AsyncMock(
            side_effect=lambda item_id: ItemDetail(
                item_id,
                item_id,
                languages=("Englisch",),
                copies=(Copy(JANUSZ, "A 2", available=True),),
            )
        ),
    )
    await Poller(service.voebb, service.settings, discovery).poll_followed_series()
    assert [call.args[0] for call in search_mock.await_args_list] == ["Second writer"]
    [event] = await service.store.recent_events()
    assert event["kind"] == "series_next_available" and event["volume"] == 2
    [overview] = await service.list_followed_series()
    assert overview.next_volume.number == 2
    assert overview.volumes[0].status == "on_loan" and not overview.volumes[0].watched


async def test_poll_persists_daily_http_cap_across_rounds_and_restarts(discovery, monkeypatch):  # noqa: F811
    from voebb import Throttle

    service = discovery.series_follow
    discovery.lookup.books = [book("First", 1), book("Second", 2), book("Third", 3)]
    await service.follow_series("River", notify_new=False)
    hits = []

    async def search(query, formats=None, **kwargs):
        service.voebb.throttle.check(3)
        for _ in range(3):
            async with service.voebb.throttle.slot():
                hits.append(query)
        return []

    monkeypatch.setattr(discovery.fake_client, "search", search)
    poll_settings = service.settings.model_copy(update={"series_poll_daily_requests": 3})
    poller = Poller(service.voebb, poll_settings, discovery)
    throttle_options = dict(
        min_interval=0, jitter=0, state_file=service.settings.throttle_state_path
    )
    monkeypatch.setattr(service.voebb, "throttle", Throttle(**throttle_options))
    await poller.poll_followed_series()
    monkeypatch.setattr(service.voebb, "throttle", Throttle(**throttle_options))
    await poller.poll_followed_series()
    assert hits == ["First writer"] * 3
    async with service.voebb.throttle.slot():
        assert service.voebb.throttle.stats().used == 4


async def test_no_catalogue_match_outlives_the_search_cache(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [book("First", 1)]
    await service.follow_series("River", notify_new=False)
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(discovery.fake_client, "search", search)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series()
    await service.store.cache_expire(service.voebb._search_key("First writer", None, ""))
    [row] = await service.store.series_follows()
    await service.store.series_poll_update(row, shelf_state={})
    await poller.poll_followed_series()
    assert search.await_count == 1
    [overview] = await service.list_followed_series()
    assert overview.next_volume.status == "not_in_voebb"
    key = service._no_match_key(overview.follow, overview.next_volume)
    entry = await service.store.cache_get(key)
    assert entry.expires_at - entry.fetched_at == 7 * 86400
    await service.store.cache_expire(key)
    await poller.poll_followed_series()
    assert search.await_count == 2


async def test_metadata_search_outage_backs_off_even_without_dnb_ids(discovery, monkeypatch):  # noqa: F811
    service = discovery.series_follow
    await service.follow_series("River")
    await service.follow_series("Unused", notify_shelf=False, notify_new=False)
    lookup = AsyncMock(side_effect=ProviderError("all metadata providers failed"))
    monkeypatch.setattr(discovery.lookup, "search", lookup)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series()
    await poller.poll_followed_series()
    assert lookup.await_count == 1
    river, unused = await service.store.series_follows()
    assert river["last_new_check"] is not None
    assert unused["last_new_check"] is None


async def test_dnb_id_order_keeps_the_baseline(discovery):  # noqa: F811
    service = discovery.series_follow
    first = replace(book("First", 1), series_ids=("999", "123"))
    discovery.lookup.books = [first]
    discovery.lookup.part_of = [first]
    await service.follow_series("River", notify_shelf=False)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series(shelf=False)
    await service.follow_series("River", dnb_series_ids=["999", "123"])
    [row] = await service.store.series_follows()
    assert row["dnb_series_ids"] == ["123", "999"]
    assert row["known_volume_keys"] == ["river:1"]


async def test_poll_prunes_pending_keys_missing_from_the_overview(discovery):  # noqa: F811
    service = discovery.series_follow
    discovery.lookup.books = [book("First", 1)]
    follow = await service.follow_series("River", notify_shelf=False)
    poller = Poller(service.voebb, service.settings, discovery)
    await poller.poll_followed_series(shelf=False)
    [row] = await service.store.series_follows(follow.reader)
    await service.store.series_poll_update(row, pending_volume_keys=["river:2"])
    await poller.poll_followed_series(shelf=False)
    [row] = await service.store.series_follows(follow.reader)
    assert row["pending_volume_keys"] == []
