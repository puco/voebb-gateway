"""The web app on fake data, served over HTTP - for screenshots and the Playwright checks.

    uv run python -m tests.ui.preview [--port 8099]

No voebb.de traffic: every card is a FakeClient reading the anonymised fixtures in
tests/fixtures/adis, metadata comes from fake providers. No login (LAN mode). Data lives in
a temporary directory and is gone when the server stops. tests/ui/test_screens.py uses
``serve()`` the same way.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import socket
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import uvicorn

from books import BookInfo, BookLookup
from gateway.app import build_service, create_app
from gateway.config import Settings
from gateway.covers import CoverService
from gateway.discovery import DiscoveryService
from voebb import Throttle
from voebb.models import Copy, ItemDetail, SearchResult

from ..test_accounts import ENV
from ..test_covers import ISBN, FakeDiscovery
from ..test_gateway import TOKEN, FakeClient
from ..test_web import FakeFetcher, FakeProvider


class FindClient(FakeClient):
    """Richer catalogue data for the Find screens: shelf marks, sections, a Magazin copy,
    a lent copy, and a console game and an audiobook among the hits."""

    async def search(self, query, formats=None, limit=20):
        hits = await super().search(query, formats, limit)
        return [
            *hits,
            SearchResult(
                len(hits) + 1, "Pikmin 4 : [Nintendo Switch]", item_id="AK9001",
                year="2023", media_type="Konsolenspiel", availability="Verfügbar", available=True,
            ),
            SearchResult(
                len(hits) + 2, "Die Verwandlung (Hörbuch)", item_id="AK9002", author="Franz Kafka",
                year="2015", media_type="CD", availability="Entliehen", available=False,
            ),
        ][:limit]  # fmt: skip

    async def get_item(self, item_id: str) -> ItemDetail:
        self._hit("item")
        soon = date.today() + timedelta(days=9)
        return ItemDetail(
            item_id=item_id,
            title="Die Verwandlung",
            author="Franz Kafka",
            year="2002",
            media_type="Buch",
            isbn=ISBN,
            copies=(
                Copy("Pankow: Janusz-Korczak-Bibliothek", "Kaf 2", "verfügbar", True, location="Freihand · Romane"),
                Copy("Pankow: Bibliothek am Wasserturm", "Kaf 2", "entliehen", False, soon, "Freihand"),
                Copy("Mitte: Philipp-Schaeffer-Bibliothek", "D Kaf", "verfügbar", True, location="Erwachsene"),
                Copy("ZLB: Amerika-Gedenkbibliothek (AGB)", "Ki 520 Kaf", "verfügbar", True, location="Magazin"),
            ),
        )  # fmt: skip


class FindProvider(FakeProvider):
    """Metadata with a small series ('Beispielreihe', five volumes) for the Series screen."""

    async def search(self, **criteria):
        if "beispielreihe" not in str(criteria).casefold():
            return await super().search(**criteria)
        titles = ["Der Anfang", "Die Reise", "Im Wald", "Das Geheimnis", "Das Ende"]
        return [
            BookInfo(
                title=f"Beispielreihe {n} : {t}", authors=("Erika Beispiel",), year=2018 + n,
                series="Beispielreihe", series_number=str(n), language="ger",
            )
            for n, t in enumerate(titles, 1)
        ]  # fmt: skip


def build_app(data_dir: Path, port: int):
    settings = Settings(
        _env_file=None,
        api_token=TOKEN,
        accounts="martin,anna",
        account_env=ENV,
        data_dir=data_dir,
        poller_enabled=False,
        web_no_login=True,
        home_coords="52.52186,13.41322",  # a public square, no address lookup
        preferred_branches="Pankow: Bibliothek am Wasserturm,ZLB: Amerika-Gedenkbibliothek",
        web_public_url=f"http://127.0.0.1:{port}",
        web_session_secret="p" * 40,
    )
    seed_traffic(settings.throttle_state_path)
    throttle = Throttle(daily_budget=300, state_file=settings.throttle_state_path)
    fakes = {"martin": FindClient(throttle), "anna": FindClient(throttle)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    discovery = FakeDiscovery(
        [BookInfo(title="Der lange Wintertag", authors=("Erika Beispiel",), isbn=ISBN)]
    )
    covers = CoverService(settings, service, discovery, FakeFetcher())  # type: ignore[arg-type]
    discovery_service = DiscoveryService(settings, service, BookLookup([FindProvider()]))
    return create_app(settings, service=service, covers=covers, discovery=discovery_service)


WASSERTURM = "Pankow: Bibliothek am Wasserturm"
AGB = "ZLB: Amerika-Gedenkbibliothek (AGB)"
KIJUBI = "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum"


async def seed(db_path: Path) -> None:
    """Made-up wishes (with cached item pages), returned loans, read marks and a games index,
    so the Wishlist, Games and Reading pages have something to show."""
    from datetime import date, timedelta

    from gateway.store import Store
    from voebb.models import Copy, ItemDetail

    store = Store(db_path)
    await store.open()
    day = 86400
    now = time.time()
    shelf = lambda b, m, loc="Freihand": Copy(branch=b, shelf_mark=m, location=loc, available=True)  # noqa: E731
    lent = lambda b, m, d: Copy(  # noqa: E731
        branch=b, shelf_mark=m, available=False, due_date=date.today() + timedelta(days=d)
    )
    wishes = [  # account, item id, title, author, media, copies, checked
        ("anna", "PW1", "Woodwalkers 1 : Carags Verwandlung", "Katja Brandis", "Buch",
         [shelf(WASSERTURM, "Ju 3 Eule"), shelf(AGB, "Ju 3 Eule")], True),
        ("anna", "PW2", "Woodwalkers 2 : Gefährliche Freundschaft", "Katja Brandis", "CD",
         [lent(WASSERTURM, "Ju 3 Eule", 10)], True),
        ("anna", "PW3", "Die Wilden Hühner", "Cornelia Funke", "Buch",
         [shelf(KIJUBI, "Ki 520 Hoh", "Magazin")], True),
        ("martin", "PW4", "Der Proceß", "Franz Kafka", "Buch", [shelf(AGB, "Kafk 12")], True),
        ("martin", "PW5", "Zelda : Tears of the Kingdom [Nintendo Switch]", "", "Konsolenspiel",
         [shelf(AGB, "Spi 220 Zel")], True),
        ("martin", "PW6", "Momo", "Michael Ende", "Buch", [lent(AGB, "Ende", 6)], True),
        ("martin", "PW7", "Tschick", "Wolfgang Herrndorf", "Buch", [], False),
    ]  # fmt: skip
    for account, item_id, title, author, media, copies, checked in wishes:
        branches = [WASSERTURM] if account == "anna" else []
        await store.wishlist_add(account, item_id, title=title, author=author, branches=branches)
        if not checked:
            continue
        item = ItemDetail(item_id=item_id, title=title, author=author, media_type=media,
                          copies=tuple(copies))  # fmt: skip
        await store.cache_put(f"item:{item_id}", item, 30 * day)
        here = [c.branch for c in copies if c.available and (not branches or c.branch in branches)]
        await store.wishlist_record_check(account, item_id, available=bool(here), branches=here)
    loans = [  # account, title, author, media, returned days ago, isbn
        ("anna", "Momo", "Michael Ende", "Buch", 50, "9783522202107"),
        ("anna", "Das doppelte Lottchen", "Erich Kästner", "Buch", 7, ""),
        ("anna", "Die kleine Hexe", "Otfried Preußler", "Buch", 4, ""),
        ("anna", "Mario Kart 8 Deluxe", "", "Konsolenspiel", 3, ""),
        ("martin", "Der Vorleser", "Bernhard Schlink", "Buch", 70, ""),
    ]
    for account, title, author, media, _ago, _isbn in loans:
        loan = {"title": title, "author": author, "media_type": media, "barcode": f"P-{title}"}
        await store.history_record(account, [loan])
    await store.history_record("anna", [])
    await store.history_record("martin", [])
    for _account, title, _author, _media, ago, isbn in loans:
        await store.db.execute(
            "UPDATE loan_history SET returned_at = ?, isbn = ?, review = ? WHERE key = ?",
            (now - ago * day, isbn, "pending" if ago < 10 else "skip", f"P-{title}"),
        )
    await store.db.commit()
    await store.read_mark("anna", "t:pippi", title="Guck mal, Pippi Langstrumpf",
                          author="Astrid Lindgren", marked_by="Martin")  # fmt: skip
    await store.read_mark("anna", "t:huehner", title="Die Wilden Hühner", author="Cornelia Funke",
                          marked_by="Anna")  # fmt: skip
    games = [  # branch, item id, title, platform, available
        (AGB, "PG1", "Mario Kart 8 Deluxe", "switch", True),
        (WASSERTURM, "PG2", "Mario Kart 8 Deluxe", "switch", False),
        (AGB, "PG3", "Super Mario Bros. Wonder", "switch", True),
        (AGB, "PG4", "Hogwarts Legacy", "ps5", False),
        (WASSERTURM, "PG5", "Animal Crossing: New Horizons", "switch", True),
        (AGB, "PG6", "EA Sports FC 25", "ps5", True),
    ]
    for branch in (AGB, WASSERTURM):
        rows = [
            {"item_id": i, "title": t, "platform": p, "available": a,
             "availability": "Verfügbar" if a else "Entliehen"}
            for b, i, t, p, a in games if b == branch
        ]  # fmt: skip
        await store.games_upsert(branch, rows, now)
        await store.game_scan_started(branch, now)
        await store.game_scan_finished(branch, hits=len(rows), complete=True)
    await store.wishlist_add("martin", "PG1", title="Mario Kart 8 Deluxe")
    await store.close()


def seed_traffic(path: Path) -> None:
    """A fortnight of made-up request counts, so the Status chart has something to show."""
    today = date.today()
    history = [
        [(today - timedelta(days=back)).isoformat(), used, bg]
        for back, used, bg in [(13, 60, 12), (12, 52, 10), (11, 84, 16), (10, 40, 9), (9, 101, 14),
                               (8, 70, 12), (7, 44, 11), (6, 61, 13), (5, 128, 15), (4, 76, 12),
                               (3, 49, 10), (2, 68, 13), (1, 58, 12)]
    ]  # fmt: skip
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"day": today.isoformat(), "used": 0, "history": history}))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def serve(port: int = 0) -> Iterator[str]:
    """Run the preview app in a thread; yields its base URL."""
    port = port or free_port()
    with tempfile.TemporaryDirectory() as tmp:
        app = build_app(Path(tmp), port)
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.05)
        # own thread: the caller may already run an event loop (Playwright's sync API does)
        seeder = threading.Thread(
            target=asyncio.run, args=(seed(app.state.service.settings.db_path),)
        )
        seeder.start()
        seeder.join()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    with serve(args.port) as url:
        print(f"preview on {url}/web/ (fake data, Ctrl+C to stop)")
        with contextlib.suppress(KeyboardInterrupt):
            threading.Event().wait()
