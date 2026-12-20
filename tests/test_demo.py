"""scripts/demo.py: the fake client covers what the web app asks of it (offline)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from gateway.games import GamesService

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import demo

    saved = dict(os.environ)  # the demo settings clear VOEBB_* variables
    yield demo
    os.environ.clear()
    os.environ.update(saved)


async def test_games_rescan_runs_on_the_demo_client(demo, tmp_path):
    settings = demo.demo_settings(tmp_path, 8097)
    await demo.seed(settings)
    service, _discovery, _covers = demo.build(settings)
    await service.store.open()
    try:
        games = GamesService(service)
        result = await games.refresh("")  # the stalest branch: one never scanned
        assert result["branch"] == demo.WASSERTURM and result["games"] == 0
        kijubi = await games.scan("ZLB Kinder- und Jugendbibliothek")
        assert kijubi["games"] == 2  # Kosmo-Kart and Robo-Rallye, both only at KiJuBi
    finally:
        await service.store.close()
