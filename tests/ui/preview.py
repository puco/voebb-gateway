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
import zlib
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import uvicorn
from starlette.responses import Response

from books import BookInfo, BookLookup
from gateway.app import build_service, create_app
from gateway.config import Settings
from gateway.covers import CoverService
from gateway.discovery import DiscoveryService
from voebb import Account, Copy, ItemDetail, RenewResult, Throttle
from voebb.models import SearchResult
from voebb.parsers import parse_scope_options

from ..conftest import soup
from ..test_accounts import ENV
from ..test_covers import ISBN, FakeDiscovery
from ..test_gateway import TOKEN, FakeClient
from ..test_web import FakeFetcher, FakeProvider


class FindClient(FakeClient):
    """Richer catalogue data for the Find screens: shelf marks, sections, a Magazin copy,
    a lent copy, and a console game and an audiobook among the hits."""

    SCOPES = parse_scope_options(soup("start.html"))
    LONG = 40  # "Roman": a long result list (22 a page, like VÖBB) for "Show more"

    def _long(self, scope: str, number: int) -> list[SearchResult]:
        kinds = ("Buch", "Buch", "CD", "DVD", "Buch", "Onleihe E-Book")
        out = []
        for n in range((number - 1) * 22 + 1, min(number * 22, self.LONG) + 1):
            media = kinds[n % len(kinds)]
            on = None if "Onleihe" in media else (n % (2 if not scope else 3)) == 0
            label = "siehe Vollanzeige" if on is None else "Verfügbar" if on else "Entliehen"
            out.append(
                SearchResult(
                    n, f"Ein Roman in {n} Kapiteln", item_id=f"AK8{n:03d}",
                    author="Erika Beispiel", year=str(1990 + n), media_type=media,
                    availability=label, available=on,
                )
            )  # fmt: skip
        return out

    async def search(self, query, formats=None, limit=20, *, scope="", max_pages=1):
        if "roman" in query.casefold():
            self._hit("search")
            return self._long(scope, 1)[:limit]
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

    async def search_page(self, query, formats=None, number=2, *, scope=""):
        self._hit("page")
        return self._long(scope, number) if "roman" in query.casefold() else []

    def search_page_cost(self, query, formats=None, number=2, *, scope=""):
        return 2

    async def search_scopes(self):
        return self.SCOPES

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


class PreviewClient(FindClient):
    """The fixture loans, but due around today and spread over a few libraries (Loans, Visit)."""

    SITES = (
        "ZLB: Amerika-Gedenkbibliothek (AGB)",
        "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum",
        "Pankow: Bibliothek am Wasserturm",
    )

    def __init__(self, throttle: Throttle, shift: int = 0) -> None:
        super().__init__(throttle)
        self.shift = shift

    ITEM_DELAY = 0.6  # seconds per seeded wish's item page, so "Check now" shows its progress

    async def get_item(self, item_id: str) -> ItemDetail:
        """Record ids starting with MAG have a free Magazin copy at KiJuBi, SHELF ones an
        open-shelf copy at AGB (the visit page's Find tab and the order sheet). The seeded
        wishes (PW…) answer as seeded, slowly; the never-checked one is on a shelf now."""
        if item_id.startswith("PW"):
            self._hit("item")
            await asyncio.sleep(self.ITEM_DELAY)
            for _account, wid, title, author, media, copies, _checked in preview_wishes():
                if wid == item_id:
                    copies = copies or [Copy(WASSERTURM, "Herr", "verfügbar", True)]
                    return ItemDetail(item_id=item_id, title=title, author=author,
                                      media_type=media, copies=tuple(copies))  # fmt: skip
        if not item_id.startswith(("MAG", "SHELF")):
            return await super().get_item(item_id)
        self._hit("item")
        magazin = item_id.startswith("MAG")
        copy = Copy(
            branch=self.SITES[1] if magazin else self.SITES[0],
            shelf_mark="Ki 520 Hoh" if magazin else "Kafk 12",
            location="Magazin" if magazin else "Freihand",
            available=True,
        )
        return ItemDetail(
            item_id=item_id,
            title=f"Beispieltitel {item_id}",
            author="Erika Beispiel",
            copies=(copy,),
        )

    async def account(self) -> Account:
        acc = await super().account()
        loans = tuple(
            replace(
                loan,
                due_date=date.today() + timedelta(days=(-1, 2, 5, 9, 16)[i % 5] + self.shift),
                library=self.SITES[(i + self.shift) % 3],
                barcode=f"{loan.barcode}{self.shift}",
                **(
                    {"title": "Kosmo-Kart : [Nintendo Switch]", "media_type": "Konsolenspiel"}
                    if i == 1 and self.shift
                    else {}
                ),
            )
            for i, loan in enumerate(acc.loans)
        )
        summary = replace(acc.summary, ready_for_pickup=0 if self.shift else 2, reservations=1)
        return Account(summary=summary, loans=loans)

    async def renew(self, barcodes=None, *, check_only=False):
        self._hit("renew")
        loans = (await self.account()).loans
        return [
            RenewResult(
                loan.barcode,
                loan.title,
                loan.due_date if check_only else loan.due_date + timedelta(days=28),
                not loan.renewal_blocked,
                "Vorgemerkt" if loan.renewal_blocked else "",
                check_only,
            )
            for loan in loans
            if loan.due_date and (barcodes is None or loan.barcode in barcodes)
        ]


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
    for n in range(120):  # made-up voebb.de response times for the Status page
        throttle.record_latency(0.25 + (n * 37 % 100) / 250 + (1.4 if n % 25 == 0 else 0))
    fakes = {"martin": PreviewClient(throttle), "anna": PreviewClient(throttle, shift=1)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    discovery = FakeDiscovery(
        [BookInfo(title="Der lange Wintertag", authors=("Erika Beispiel",), isbn=ISBN)]
    )
    covers = CoverService(settings, service, discovery, FakeFetcher())  # type: ignore[arg-type]
    discovery_service = DiscoveryService(settings, service, BookLookup([FindProvider()]))
    app = create_app(settings, service=service, covers=covers, discovery=discovery_service)

    @app.middleware("http")
    async def made_up_covers(request, call_next):
        """Covers in the preview are drawn here (no artwork from anywhere): a coloured
        jacket with a few title bars, stable per cover key - so screenshots show covers."""
        if request.query_params.get("slow"):  # UI tests: a page that takes a while
            await asyncio.sleep(1.5)
        if not request.url.path.startswith("/web/cover/"):
            return await call_next(request)
        return Response(fake_cover(request.url.path), media_type="image/svg+xml")

    return app


JACKETS = ["#0a7d6f", "#b5530f", "#3d5a80", "#7a4b94", "#a23b3b", "#c9a227", "#2f6b3b", "#5b544a"]


def fake_cover(key: str) -> bytes:
    n = zlib.crc32(key.encode())
    bg, fg = JACKETS[n % len(JACKETS)], "#fffcf5"
    w1, w2, y = 60 + n % 40, 40 + (n >> 8) % 50, 40 + (n >> 4) % 60
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 300">'
        f'<rect width="200" height="300" fill="{bg}"/>'
        f'<rect x="0" y="0" width="10" height="300" fill="#0002"/>'
        f'<rect x="28" y="{y}" width="{w1 + 60}" height="14" rx="3" fill="{fg}"/>'
        f'<rect x="28" y="{y + 24}" width="{w2 + 40}" height="14" rx="3" fill="{fg}" opacity=".85"/>'
        f'<rect x="28" y="250" width="{w2}" height="9" rx="3" fill="{fg}" opacity=".6"/>'
        f'<circle cx="{100 + n % 50}" cy="{170 + n % 40}" r="{28 + n % 20}" fill="{fg}" opacity=".18"/>'
        "</svg>"
    ).encode()


WASSERTURM = "Pankow: Bibliothek am Wasserturm"
AGB = "ZLB: Amerika-Gedenkbibliothek (AGB)"
KIJUBI = "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum"


def preview_wishes() -> list[tuple]:
    """The seeded wishes: (account, item id, title, author, media, copies, checked)."""
    shelf = lambda b, m, loc="Freihand": Copy(branch=b, shelf_mark=m, location=loc, available=True)  # noqa: E731
    lent = lambda b, m, d: Copy(  # noqa: E731
        branch=b, shelf_mark=m, available=False, due_date=date.today() + timedelta(days=d)
    )
    return [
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


async def seed(db_path: Path) -> None:
    """Made-up wishes (with cached item pages), returned loans, read marks and a games index,
    so the Wishlist, Games and Reading pages have something to show."""
    from gateway.store import Store

    store = Store(db_path)
    await store.open()
    day = 86400
    now = time.time()
    for account, item_id, title, author, media, copies, checked in preview_wishes():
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
                          author="Astrid Lindgren", marked_by="Martin", read_on="2025-11")  # fmt: skip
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
    for item_id, title, branch, mark in [  # lent games whose item page is cached: due dates
        ("PG2", "Mario Kart 8 Deluxe [Nintendo Switch]", WASSERTURM, "Spi 220 Mar"),
        ("PG4", "Hogwarts Legacy [PlayStation 5]", AGB, "Spi 230 Hog"),
    ]:
        item = ItemDetail(item_id=item_id, title=title, media_type="Konsolenspiel",
                          copies=(Copy(branch=branch, shelf_mark=mark, available=False,
                                       due_date=date.today() + timedelta(days=5 + len(mark) % 7)),))  # fmt: skip
        await store.cache_put(f"item:{item_id}", item, 30 * day)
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
