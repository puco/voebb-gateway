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

from ..test_accounts import ENV
from ..test_covers import ISBN, FakeDiscovery
from ..test_gateway import TOKEN, FakeClient
from ..test_web import FakeFetcher, FakeProvider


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
    fakes = {"martin": FakeClient(throttle), "anna": FakeClient(throttle)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    discovery = FakeDiscovery(
        [BookInfo(title="Der lange Wintertag", authors=("Erika Beispiel",), isbn=ISBN)]
    )
    covers = CoverService(settings, service, discovery, FakeFetcher())  # type: ignore[arg-type]
    discovery_service = DiscoveryService(settings, service, BookLookup([FakeProvider()]))
    return create_app(settings, service=service, covers=covers, discovery=discovery_service)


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
