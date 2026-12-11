"""Smoke tests against the REAL voebb.de. Excluded by default.

    uv run pytest -m live                     # catalogue only
    VOEBB_CARD_NUMBER=... VOEBB_PASSWORD=... uv run pytest -m live

Run these by hand after a parser change or when the site looks different -
never in CI, never in a loop. The whole file costs about 15 requests. Run with
``-s`` to see each flow's real cost, and keep the table in voebb/client.py in step.
"""

from __future__ import annotations

import os

import pytest

from voebb import Credentials, Throttle, VoebbClient

pytestmark = pytest.mark.live


@pytest.fixture
async def client(request):
    throttle = Throttle(min_interval=3, jitter=1, daily_budget=25)
    card, password = os.environ.get("VOEBB_CARD_NUMBER"), os.environ.get("VOEBB_PASSWORD")
    creds = Credentials(card, password) if card and password else None
    contact = os.environ.get("VOEBB_CONTACT", "")
    user_agent = f"voebb-gateway-smoke/0.1 (personal use{f'; {contact}' if contact else ''})"
    async with VoebbClient(throttle, creds, user_agent=user_agent) as c:
        yield c
        print(f"\n{request.node.name}: {throttle.stats().used} requests (before logout)")


async def test_search_live(client):
    results = await client.search("Kafka Verwandlung", limit=5)
    assert results, "no hits - did the result list markup change?"
    assert all(r.item_id for r in results)


async def test_item_live(client):
    item = await client.get_item("AK03318824")
    assert item.title and item.copies, "no title/copies - did the 'Vollanzeige' markup change?"


async def test_account_live(client):
    if client.credentials is None:
        pytest.skip("no credentials in env")
    account = await client.account()
    assert account.summary.card_valid_until is not None
