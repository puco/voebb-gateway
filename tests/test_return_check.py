"""Fixture-backed checks of both Visit return jobs."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from gateway.app import build_service, create_app
from gateway.directory import next_opening_day
from gateway.jobs import JobRunner
from gateway.places import site_key
from gateway.service import MIN_REFRESH_SECONDS
from gateway.visit import TRIP_TTL, trip_cache_key
from voebb import BACKGROUND, Account, AccountSummary, NetworkError, Throttle
from voebb.parsers import parse_loans
from voebb.throttle import BERLIN

from .conftest import soup
from .test_accounts import family_settings
from .test_gateway import AUTH, JANUSZ, WASSERTURM, FakeClient
from .test_jobs import _finished


@pytest.fixture
def cards(tmp_path, monkeypatch):
    settings = family_settings(tmp_path)
    throttle = Throttle(daily_budget=50)
    clients = {name: FakeClient(throttle) for name in settings.account_configs}
    service = build_service(settings, clients=clients)
    loans = parse_loans(soup("loans.html"))
    current = {
        "martin": (replace(loans[0], library=JANUSZ), replace(loans[1], library=WASSERTURM)),
        "anna": (replace(loans[2], library=JANUSZ), replace(loans[3], library=WASSERTURM)),
    }
    calls = []

    def account(name):
        async def read():
            calls.append((name, BACKGROUND.get()))
            clients[name]._hit("account")
            return Account(AccountSummary(loans=len(current[name])), current[name])

        return read

    for name, client in clients.items():
        monkeypatch.setattr(client, "account", account(name))
    return settings, service, clients, current, calls


async def _age_accounts(service):
    await service.store.db.execute(
        "UPDATE cache SET fetched_at = fetched_at - ?, expires_at = 0 WHERE key LIKE 'account:%'",
        (MIN_REFRESH_SECONDS + 1,),
    )
    await service.store.db.commit()


async def _make_due(service):
    await service.store.db.execute(
        "UPDATE return_checks SET recheck_at = 0 WHERE site = ?", (site_key(JANUSZ),)
    )
    await service.store.db.commit()


async def test_return_check_and_one_persistent_recheck(cards, monkeypatch):
    _, service, _, current, calls = cards
    notices = []

    async def send(kind, title, message, **data):
        notices.append((kind, data))

    monkeypatch.setattr(service.notifier, "send", send)
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        already_booked, late = current["martin"]
        missing, excluded = current["anna"]
        await service.store.cache_put(
            trip_cache_key(JANUSZ),
            [already_booked.barcode, late.barcode, missing.barcode],
            TRIP_TTL,
        )
        current["martin"] = (late,)
        await _age_accounts(service)
        await service.account("martin")  # a poll first saw the booked item leave the card
        calls.clear()
        await _age_accounts(service)

        job = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, job)
        assert job.state == "done" and job.done == job.total == 2
        assert calls == [("martin", False), ("anna", False)]
        result = job.result
        assert result["basis"] == "bag"
        assert [row["barcode"] for row in result["booked"]] == [already_booked.barcode]
        assert result["booked"][0]["booked_at"] is None
        assert result["booked"][0]["observed_returned_at"] < result["checked_at_by_card"]["martin"]
        assert {row["barcode"] for row in result["still_on_loan"]} == {
            late.barcode,
            missing.barcode,
        }
        assert [row["barcode"] for row in result["not_part_of_check"]] == [excluded.barcode]
        assert result["recheck_at"] > result["checked_at_by_card"]["anna"]
        assert await service.queue_due_return_check(jobs) is None

        await jobs.aclose()
        await service.store.close()
        await service.store.open()
        jobs = JobRunner(service.store)
        await jobs.start()
        assert (await service.last_return_check(JANUSZ))["job_id"] == job.id
        await _make_due(service)
        await _age_accounts(service)
        current["martin"] = ()
        calls.clear()

        recheck = await service.queue_due_return_check(jobs)
        assert recheck is not None and recheck.background
        await _finished(jobs, recheck)
        assert recheck.state == "done" and recheck.done == recheck.total == 2
        assert calls == [("martin", True), ("anna", True)]
        assert await service.queue_due_return_check(jobs) is None
        latest = await service.last_return_check(JANUSZ)
        assert latest["initial_job_id"] == job.id and latest["job_id"] == recheck.id
        assert latest["recheck_at"] is None
        (event,) = [data for kind, data in notices if kind == "return_check_result"]
        assert [row["barcode"] for row in event["booked_late"]] == [late.barcode]
        assert [row["barcode"] for row in event["still_missing"]] == [missing.barcode]
        assert (
            len(
                [
                    e
                    for e in await service.store.recent_events()
                    if e["kind"] == "return_check_result"
                ]
            )
            == 1
        )
    finally:
        await jobs.aclose()
        await service.store.close()


async def test_return_check_explains_refresh_guard_budget_and_network_error(cards):
    _, service, clients, _, calls = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        calls.clear()
        service.throttle.daily_budget = 1
        job = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, job)
        assert job.state == "done" and job.done == 2 and not calls
        assert len(job.result["still_on_loan"]) == 2 and not job.result["refresh_errors"]

        service.throttle.daily_budget = 50
        # Even an explicitly expired loan entry was still read within the refresh guard.
        await service.expire("account:martin")
        job = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, job)
        assert job.state == "failed" and job.done == 2 and not calls
        assert "too recently" in job.result["refresh_errors"]["martin"]
        assert [r["account"] for r in job.result["unverified"]] == ["martin"]
        assert not job.result["booked"]

        await _age_accounts(service)
        service.throttle.daily_budget = 17
        job = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, job)
        assert job.state == "failed" and not calls and not job.result["booked"]
        assert len(job.result["refresh_errors"]) == 2

        service.throttle.daily_budget = 50
        clients["anna"].fail_with = NetworkError("fixture connection unavailable")
        job = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, job)
        assert job.state == "failed" and calls == [("martin", False), ("anna", False)]
        assert list(job.result["checked_at_by_card"]) == ["martin"]
        assert job.result["refresh_errors"]["anna"] == "fixture connection unavailable"
        assert [r["account"] for r in job.result["unverified"]] == ["anna"]
    finally:
        await jobs.aclose()
        await service.store.close()


def test_return_check_rest_starts_job_and_reads_result(cards):
    settings, service, _, _, _ = cards
    with TestClient(create_app(settings, service=service)) as client:
        assert client.get(
            "/api/v1/visit/return-check", headers=AUTH, params={"branch": JANUSZ}
        ).json() == {"job": None, "result": None}
        client.portal.call(service.all_accounts)
        response = client.post("/api/v1/visit/return-check", headers=AUTH, json={"branch": JANUSZ})
        assert response.status_code == 202
        runner = client.app.state.jobs
        job = client.portal.call(runner.find, response.json()["id"])
        client.portal.call(_finished, runner, job)
        payload = client.get(
            "/api/v1/visit/return-check", headers=AUTH, params={"branch": JANUSZ}
        ).json()
        assert payload["job"]["id"] == payload["result"]["job_id"] == job.id
        assert payload["job"]["state"] == "done" and not payload["result"]["refresh_errors"]


def test_next_opening_day_uses_special_hours_and_holidays():
    place = {
        "hours": "Mo-Su 10:00-17:00; PH off",
        "special": [
            {"starts": "2026-12-27", "ends": "2026-12-27", "hours": "Su off", "staffed": ""}
        ],
    }
    after_close = datetime(2026, 12, 24, 18, tzinfo=BERLIN)
    assert next_opening_day(place, after_close, timedelta(minutes=15)) == datetime(
        2026, 12, 28, 10, 15, tzinfo=BERLIN
    )
    before_opening = datetime(2026, 12, 24, 8, tzinfo=BERLIN)
    assert next_opening_day(place, before_opening, timedelta(minutes=15)) == datetime(
        2026, 12, 24, 10, 15, tzinfo=BERLIN
    )


async def test_unverified_loans_wait_for_next_opening_day_and_retry_only_their_card(cards):
    _, service, clients, current, calls = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        await _age_accounts(service)
        clients["anna"].fail_with = NetworkError("fixture outage")
        initial = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, initial)
        saved = await service.store.return_check_get(site_key(JANUSZ))
        assert {r["account"] for r in saved["pending"]["loans"]} == {"martin", "anna"}

        current["martin"] = ()
        await _age_accounts(service)
        await _make_due(service)
        followup = await service.queue_due_return_check(jobs)
        await _finished(jobs, followup)
        assert [row["account"] for row in followup.result["booked"]] == ["martin"]
        assert [row["account"] for row in followup.result["unverified"]] == ["anna"]
        retry = datetime.fromtimestamp(followup.result["recheck_at"], BERLIN)
        assert retry.date() > datetime.now(BERLIN).date()
        assert await service.queue_due_return_check(jobs) is None

        clients["anna"].fail_with = None
        current["anna"] = ()
        calls.clear()
        await _make_due(service)
        followup = await service.queue_due_return_check(jobs)
        await _finished(jobs, followup)
        assert followup.state == "done" and calls == [("anna", True)]
        assert followup.result["initial_job_id"] == initial.id
        assert [row["account"] for row in followup.result["booked"]] == ["anna"]
        assert followup.result["recheck_at"] is None
    finally:
        await jobs.aclose()
        await service.store.close()


async def test_unverified_followups_stop_after_three_attempts(cards):
    _, service, _, _, calls = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        initial = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, initial)
        await _age_accounts(service)
        service.throttle.daily_budget = 1
        calls.clear()
        for attempt in range(1, 4):
            await _make_due(service)
            followup = await service.queue_due_return_check(jobs)
            await _finished(jobs, followup)
            assert followup.state == "failed" and len(followup.result["unverified"]) == 2
            assert bool(followup.result["recheck_at"]) == (attempt < 3)
            assert await service.queue_due_return_check(jobs) is None
        assert "attempt limit" in followup.result["recheck_error"]
        assert not calls
        events = await service.store.recent_events()
        assert len([e for e in events if e["kind"] == "return_check_result"]) == 1
    finally:
        await jobs.aclose()
        await service.store.close()


async def test_followup_job_crash_does_not_resubmit_the_same_due_row(cards):
    _, service, clients, _, calls = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        initial = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, initial)
        await _age_accounts(service)
        await _make_due(service)
        clients["martin"].fail_with = RuntimeError("fixture crashed")
        calls.clear()
        followup = await service.queue_due_return_check(jobs)
        await _finished(jobs, followup)
        assert followup.state == "failed" and not followup.result
        assert await service.queue_due_return_check(jobs) is None
        assert await service.queue_due_return_check(jobs) is None
        saved = await service.store.return_check_get(site_key(JANUSZ))
        assert saved["pending"]["attempts"] == 1
        assert (
            datetime.fromtimestamp(saved["recheck_at"], BERLIN).date() > datetime.now(BERLIN).date()
        )
        assert calls == [("martin", True)]
    finally:
        await jobs.aclose()
        await service.store.close()


async def test_queued_followup_cancellation_sticks_across_restart(cards):
    _, service, _, _, calls = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        initial = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, initial)
        await _make_due(service)
        gate = asyncio.Event()
        await jobs.submit("blocker", lambda _: gate.wait())
        calls.clear()
        queued = await service.queue_due_return_check(jobs)
        assert queued.state == "queued"
        assert await service.store.return_check_due(float("inf")) is None
        await jobs.cancel(queued.id)
        gate.set()
        await jobs.aclose()
        jobs = JobRunner(service.store)
        await jobs.start()
        assert await service.queue_due_return_check(jobs) is None
        saved = await service.store.return_check_get(site_key(JANUSZ))
        assert saved["pending"] == {} and saved["recheck_at"] is None
        assert "cancelled" in saved["result"]["recheck_error"]
        assert not calls
    finally:
        await jobs.aclose()
        await service.store.close()


async def test_manual_check_snapshots_current_bag_while_followup_is_queued(cards):
    _, service, _, current, _ = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    gate = asyncio.Event()
    try:
        await service.all_accounts()
        original = current["martin"][0].barcode
        later = current["martin"][1].barcode
        await service.store.cache_put(trip_cache_key(JANUSZ), [original], TRIP_TTL)
        initial = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, initial)
        blocker = await jobs.submit("blocker", lambda _: gate.wait())
        await _make_due(service)
        followup = await service.queue_due_return_check(jobs)
        assert followup.state == "queued"
        await service.store.cache_put(trip_cache_key(JANUSZ), [later], TRIP_TTL)
        manual = await service.return_check(JANUSZ, jobs)
        assert manual.id != followup.id and not manual.background
        await jobs.cancel(followup.id)
        gate.set()
        await _finished(jobs, manual, blocker)
        assert manual.result["basis"] == "bag"
        assert [row["barcode"] for row in manual.result["still_on_loan"]] == [later]
        saved = await service.store.return_check_get(site_key(JANUSZ))
        assert saved["pending"]["initial_job_id"] == manual.id
    finally:
        gate.set()
        await jobs.aclose()
        await service.store.close()


async def test_loan_count_mismatch_warns_without_failing_the_card(cards, monkeypatch):
    _, service, clients, current, _ = cards
    await service.store.open()
    jobs = JobRunner(service.store)
    await jobs.start()
    try:
        await service.all_accounts()
        await _age_accounts(service)

        async def fewer_loans():
            return Account(AccountSummary(loans=2), current["martin"][1:])

        monkeypatch.setattr(clients["martin"], "account", fewer_loans)
        job = await service.return_check(JANUSZ, jobs)
        await _finished(jobs, job)
        assert job.state == "done" and not job.result["refresh_errors"]
        assert list(job.result["refresh_warnings"]) == ["martin"]
        assert [row["account"] for row in job.result["unverified"]] == ["martin"]
        assert not job.result["booked"]
        assert not [e for e in await service.store.recent_events() if e["kind"] == "parse_error"]
    finally:
        await jobs.aclose()
        await service.store.close()
