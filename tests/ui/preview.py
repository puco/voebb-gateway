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
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import uvicorn

from books import BookInfo, BookLookup
from gateway.app import build_service, create_app
from gateway.config import Settings
from gateway.covers import CoverService
from gateway.discovery import DiscoveryService
from voebb import Account, Copy, ItemDetail, RenewResult, Throttle

from ..test_accounts import ENV
from ..test_covers import ISBN, FakeDiscovery
from ..test_gateway import TOKEN, FakeClient
from ..test_web import FakeFetcher, FakeProvider


class PreviewClient(FakeClient):
    """The fixture loans, but due around today and spread over a few libraries (Loans, Visit)."""

    SITES = (
        "ZLB: Amerika-Gedenkbibliothek (AGB)",
        "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum",
        "Pankow: Bibliothek am Wasserturm",
    )

    def __init__(self, throttle: Throttle, shift: int = 0) -> None:
        super().__init__(throttle)
        self.shift = shift

    async def get_item(self, item_id: str) -> ItemDetail:
        """Record ids starting with MAG have a free Magazin copy at KiJuBi, SHELF ones an
        open-shelf copy at AGB (the visit page's Find tab and the order sheet)."""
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
        web_public_url=f"http://127.0.0.1:{port}",
        web_session_secret="p" * 40,
    )
    throttle = Throttle(daily_budget=300, state_file=settings.throttle_state_path)
    fakes = {"martin": PreviewClient(throttle), "anna": PreviewClient(throttle, shift=1)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    discovery = FakeDiscovery(
        [BookInfo(title="Der lange Wintertag", authors=("Erika Beispiel",), isbn=ISBN)]
    )
    covers = CoverService(settings, service, discovery, FakeFetcher())  # type: ignore[arg-type]
    discovery_service = DiscoveryService(settings, service, BookLookup([FakeProvider()]))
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
