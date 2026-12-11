"""DiscoveryService with a fake metadata lookup and the FakeClient from test_gateway."""

from __future__ import annotations

from datetime import datetime

import pytest

from books import BookInfo
from gateway.app import build_service
from gateway.discovery import DiscoveryService, match_results
from voebb import BudgetExhausted, Throttle
from voebb.parsers import parse_search_results

from .conftest import soup
from .test_gateway import FakeClient, settings  # noqa: F401  (fixture re-use)

KAFKA = BookInfo(
    title="Die Verwandlung",
    authors=("Franz Kafka",),
    isbn="9783580633257",
    isbns=("9783580633257",),
    subjects=("Erzählung",),
    sources=("dnb",),
)
THIS_YEAR = datetime.now().year


class FakeLookup:
    def __init__(self) -> None:
        self.books = [KAFKA]
        self.calls = 0

    async def by_isbn(self, isbn: str, *, with_description: bool = True):
        self.calls += 1
        return next((b for b in self.books if isbn in b.isbns), None)

    async def search(self, **kw):
        self.calls += 1
        if kw.get("author"):
            return [b for b in self.books if any(kw["author"].split()[-1] in a for a in b.authors)]
        return list(self.books)

    async def aclose(self) -> None:
        pass


@pytest.fixture
async def discovery(settings):  # noqa: F811
    fake = FakeClient(Throttle(daily_budget=50, state_file=settings.throttle_state_path))
    service = build_service(settings, client=fake)  # type: ignore[arg-type]
    await service.store.open()
    d = DiscoveryService(settings, service, FakeLookup())  # type: ignore[arg-type]
    d.fake_client = fake  # type: ignore[attr-defined]
    yield d
    await service.store.close()


def test_match_by_isbn_and_by_title_author():
    results = parse_search_results(soup("search.html"))
    matched = match_results(KAFKA, results)
    assert matched[0].isbn == "9783580633257"  # exact ISBN first
    assert len(matched) >= 2  # other editions matched by title + author
    other = BookInfo(title="Der Process", authors=("Franz Kafka",))
    assert match_results(other, results) == []


async def test_find_in_voebb_uses_one_search_and_caches_metadata(discovery):
    found = await discovery.find_in_voebb(isbn="9783580633257")
    assert found.voebb.checked and found.voebb.in_catalogue
    assert found.voebb.available_now is True
    assert discovery.fake_client.calls["search"] == 1
    await discovery.find_in_voebb(isbn="978-3-580-63325-7")
    assert discovery.lookup.calls == 1  # metadata cached
    assert discovery.fake_client.calls["search"] == 1  # VÖBB search cached


async def test_discover_caps_voebb_checks(discovery, settings):  # noqa: F811
    discovery.lookup.books = [
        BookInfo(title=f"Buch {i}", authors=("Autor X",), sources=("dnb",)) for i in range(6)
    ]
    found = await discovery.discover(query="x", limit=6)
    checked = [d for d in found if d.voebb.checked]
    assert len(checked) == settings.discovery_voebb_checks
    assert "budget" in found[-1].voebb.note


async def test_voebb_budget_exhaustion_degrades_gracefully(discovery):
    discovery.fake_client.fail_with = BudgetExhausted("daily budget used up")
    found = await discovery.find_in_voebb(isbn="9783580633257")
    assert found.book.title == "Die Verwandlung"
    assert found.voebb.checked is False and "budget" in found.voebb.note


async def test_follow_author_first_run_seeds_then_reports_new(discovery):
    sent = []

    async def capture(kind, title, message, **data):
        sent.append((kind, message))

    discovery.voebb.notifier.send = capture  # type: ignore[method-assign]
    old = BookInfo(title="Altes Buch", authors=("Juli Zeh",), year=THIS_YEAR, sources=("dnb",))
    discovery.lookup.books = [old]
    await discovery.follow("Juli Zeh")
    assert await discovery.check_new_releases() == []  # first run: seed only
    new = BookInfo(title="Neues Buch", authors=("Juli Zeh",), year=THIS_YEAR, sources=("dnb",))
    discovery.lookup.books = [old, new]
    await discovery.store.cache_purge(0)  # drop the cached metadata search
    found = await discovery.check_new_releases()
    assert [d.book.title for d in found] == ["Neues Buch"]
    assert sent and sent[0][0] == "new_releases"
    assert await discovery.check_new_releases() == []  # not reported twice


async def test_reading_history_records_loans(discovery):
    await discovery.voebb.account()
    history = await discovery.voebb.reading_history()
    assert len(history) == 5
    assert history[0]["returned_at"] is None
