import sqlite3

from gateway.store import SCHEMA_VERSION, Store


async def test_cache_purge_keeps_fresh_and_recently_fetched_entries(tmp_path):
    day = 86400
    store = Store(tmp_path / "gateway.sqlite3")
    await store.open()
    try:
        await store.cache_put("long", {}, 30 * day)
        await store.cache_put("recent", {}, 0)
        await store.cache_put("old", {}, day)
        await store.db.execute(
            "UPDATE cache SET fetched_at = fetched_at - ?, expires_at = expires_at - ? "
            "WHERE key != 'recent'",
            (8 * day, 8 * day),
        )
        await store.cache_purge(7 * day)
        assert (await store.cache_get("long")).fresh
        assert await store.cache_get("recent") is not None
        assert await store.cache_get("old") is None
    finally:
        await store.close()


async def test_reader_delete_clears_author_subscriptions(tmp_path):
    store = Store(tmp_path / "gateway.sqlite3")
    await store.open()
    try:
        await store.reader_put("first", "First")
        await store.reader_put("second", "Second")
        await store.author_follow("first", "An Author")
        await store.author_follow("second", "An Author")
        await store.reader_delete("first")
        assert await store.authors("first") == []
        assert len(await store.authors("second")) == 1
    finally:
        await store.close()


async def test_wishlist_keeps_series_and_place_when_updated(tmp_path):
    store = Store(tmp_path / "gateway.sqlite3")
    await store.open()
    try:
        first = await store.wishlist_add(
            "first", "AK1", title="Die Spur", series="Waldläufer", series_number=2
        )
        assert (first.series, first.series_number) == ("Waldläufer", 2)
        again = await store.wishlist_add("first", "AK1", title="Die Spur", note="bald")
        assert (again.series, again.series_number, again.note) == ("Waldläufer", 2, "bald")
        moved = await store.wishlist_add(  # a placeholder resolved to its VÖBB record
            "first", "AK2", title="Die Spur", added_at=first.added_at - 60
        )
        assert moved.added_at == first.added_at - 60
        assert (moved.series, moved.series_number) == ("", None)
    finally:
        await store.close()


async def test_series_migration_and_reader_ownership(tmp_path):
    path = tmp_path / "gateway.sqlite3"
    store = Store(path)
    await store.open()
    await store.reader_put("first", "First")
    await store.author_follow("first", "An Author")
    await store.close()
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE followed_series")
        db.execute("PRAGMA user_version=9")
    await store.open()
    try:
        async with store.db.execute("PRAGMA user_version") as cur:
            assert (await cur.fetchone())[0] == SCHEMA_VERSION
        assert len(await store.authors("first")) == 1
        assert await store.series_follows() == []
        await store.series_follow("first", "story", "Story", dnb_series_ids=["123"], language="eng")
        await store.series_follow("second", "story", "Story")
        [original] = await store.series_follows("first", key="story")
        await store.series_follow("first", "story", "Story", in_order=True, watch_ahead=2)
        [updated] = await store.series_follows("first")
        assert updated["dnb_series_ids"] == ["123"]
        assert updated["language"] == "eng"
        assert updated["in_order"] is True
        assert updated["watch_ahead"] == 2
        assert updated["created_at"] == original["created_at"]
        assert updated["updated_at"] >= original["updated_at"]
        await store.reader_delete("first")
        assert [row["reader"] for row in await store.series_follows()] == ["second"]
        assert await store.series_unfollow("second", "story")
        assert not await store.series_unfollow("second", "story")
    finally:
        await store.close()
