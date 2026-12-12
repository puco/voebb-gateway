"""The web app on fake data, served over HTTP - for screenshots and the Playwright checks.

    uv run python -m tests.ui.preview [--port 8099]

No voebb.de traffic: every card is a FakeClient reading the anonymised fixtures in
tests/fixtures/adis, metadata comes from fake providers. No login (LAN mode). Data lives in
a temporary directory and is gone when the server stops. tests/ui/test_screens.py uses
``serve()`` the same way.
"""

from __future__ import annotations

import argparse
import contextlib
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
        web_public_url=f"http://127.0.0.1:{port}",
        web_session_secret="p" * 40,
    )
    throttle = Throttle(daily_budget=300, state_file=settings.throttle_state_path)
    fakes = {"martin": FindClient(throttle), "anna": FindClient(throttle)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    discovery = FakeDiscovery(
        [BookInfo(title="Der lange Wintertag", authors=("Erika Beispiel",), isbn=ISBN)]
    )
    covers = CoverService(settings, service, discovery, FakeFetcher())  # type: ignore[arg-type]
    discovery_service = DiscoveryService(settings, service, BookLookup([FindProvider()]))
    return create_app(settings, service=service, covers=covers, discovery=discovery_service)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def serve(port: int = 0) -> Iterator[str]:
    """Run the preview app in a thread; yields its base URL."""
    port = port or free_port()
    with tempfile.TemporaryDirectory() as tmp:
        config = uvicorn.Config(
            build_app(Path(tmp), port), host="127.0.0.1", port=port, log_level="warning"
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.05)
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
