from __future__ import annotations

from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from voebb import Throttle

FIXTURES = Path(__file__).parent / "fixtures" / "adis"
BASE = "https://www.voebb.de"
APP_URL = f"{BASE}/aDISWeb/_testsessiontoken0000000000000000/app"


def html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def soup(name: str) -> BeautifulSoup:
    return BeautifulSoup(html(name), "lxml")


async def _no_sleep(_: float) -> None:
    return None


@pytest.fixture
def throttle(tmp_path: Path) -> Throttle:
    """A throttle that never actually sleeps (gap logic is tested separately)."""
    return Throttle(
        min_interval=0, jitter=0, daily_budget=100, sleep=_no_sleep, state_file=tmp_path / "t.json"
    )
