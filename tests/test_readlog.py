from __future__ import annotations

import sqlite3

import pytest

from gateway.readlog import BORROWED, MARKED, NOW, ReadLog, borrowed_before, is_game, mark_key
from gateway.store import Store


def history(**row):
    return {"account": "anna", "item_id": "", "isbn": "", "author": "", "returned_at": 100.0, **row}


def test_matches_by_record_isbn_and_title_with_author():
    log = ReadLog(
        [
            history(
                title="¬Die¬ Verwandlung : Erzählung", author="Franz Kafka", isbn="9783580633257"
            ),
            history(
                account="ben",
                title="Gregs Tagebuch. - 3. Jetzt reicht's!",
                author="Jeff Kinney",
                returned_at=None,
                item_id="AK9",
            ),
        ],
        [],
    )
    [hit] = log.find(isbn="978-3-580-63325-7")
    assert (hit.account, hit.kind, hit.exact) == ("anna", BORROWED, True)
    [hit] = log.find(title="Die Verwandlung", author="Kafka, Franz")  # other edition
    assert hit.kind == BORROWED and not hit.exact
    assert log.find(title="Die Verwandlung", author="Ovid") == []  # same title, other author
    [hit] = log.find(item_id="AK9")
    assert (hit.account, hit.kind) == ("ben", NOW)
    [hit] = log.find(title="Jetzt reicht's!", author="Kinney")  # volume title of a series
    assert hit.account == "ben"


def test_one_hit_per_person_strongest_first_and_marks():
    log = ReadLog(
        [history(title="Momo", author="Michael Ende", isbn="9783522202107", returned_at=None)],
        [
            {
                "account": "anna",
                "key": "9783522202107",
                "isbn": "9783522202107",
                "item_id": "",
                "title": "Momo",
                "author": "Ende",
                "marked_at": 5.0,
            },
            {
                "account": "ben",
                "key": "t:momo|ende",
                "isbn": "",
                "item_id": "",
                "title": "Momo",
                "author": "Michael Ende",
                "marked_at": 6.0,
            },
        ],
    )
    hits = log.find(isbn="9783522202107", title="Momo", author="Michael Ende")
    assert [(h.account, h.kind) for h in hits] == [("anna", NOW), ("ben", MARKED)]
    # the ✓ toggle still finds Anna's mark behind her current loan
    assert log.marked("anna", isbn="9783522202107") == "9783522202107"
    assert log.marked("ben", title="Momo", author="Ende") == "t:momo|ende"
    assert log.marked("ben", isbn="9783522202107") == ""


def test_mark_key_prefers_isbn_then_record_then_title():
    assert mark_key(isbn="3-522-20210-4", title="Momo") == "9783522202107"
    assert mark_key(item_id="AK1", title="Momo") == "AK1"
    assert (
        mark_key(title="¬Die¬ Unendliche Geschichte", author="Ende, Michael")
        == "t:unendliche geschichte|ende"
    )


@pytest.mark.asyncio
async def test_store_upgrades_v4_history_and_keeps_marks(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as db:  # a v4 file: loan_history without isbn / item_id
        db.executescript(
            """CREATE TABLE wishlist (account TEXT, item_id TEXT, PRIMARY KEY (account, item_id));
            CREATE TABLE loan_history (account TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL,
              author TEXT NOT NULL DEFAULT '', media_type TEXT NOT NULL DEFAULT '',
              library TEXT NOT NULL DEFAULT '', first_seen REAL NOT NULL, last_seen REAL NOT NULL,
              returned_at REAL, PRIMARY KEY (account, key));
            INSERT INTO loan_history VALUES ('anna', 'B1', 'Momo', 'Ende', '', '', 1, 2, 3);
            PRAGMA user_version=4;"""
        )
    store = Store(path)
    await store.open()
    try:
        await store.history_link("B1", "9783522202107", "")
        [row] = await store.history_all()
        assert row["isbn"] == "9783522202107" and row["item_id"] == ""
        assert await store.read_mark("anna", "k", title="Momo")
        assert not await store.read_mark("anna", "k", title="Momo")  # already marked
        assert [m["title"] for m in await store.read_marks("anna")] == ["Momo"]
        assert await store.read_unmark("anna", "k") and await store.read_marks() == []
    finally:
        await store.close()


def test_borrowed_before_is_per_card_newest_first_one_row_per_book():
    rows = [
        history(title="Momo", author="Michael Ende", isbn="9783522202107", returned_at=10.0),
        history(title="Momo", author="Michael Ende", isbn="9783522202107", returned_at=50.0),
        history(title="Tschick", author="Wolfgang Herrndorf", returned_at=30.0),
        history(title="Still here", returned_at=None),  # on the card now
        history(account="ben", title="Die kleine Hexe", returned_at=40.0),
        history(title="Mario Kart 8", media_type="Konsolenspiel", returned_at=60.0),  # played
    ]
    got = borrowed_before(rows, ["anna"])
    assert [(r["title"], r["returned_at"]) for r in got] == [("Momo", 50.0), ("Tschick", 30.0)]
    assert [r["title"] for r in borrowed_before(rows, ["anna", "ben"], limit=2)] == [
        "Momo",
        "Die kleine Hexe",
    ]
    assert borrowed_before(rows, []) == []


def test_games_are_not_read():
    assert is_game("Konsolenspiel") and is_game("Konventionelles Spiel")
    assert not is_game("Buch") and not is_game("") and not is_game("DVD")
    assert not is_game("CD (Hörspiel)")
