"""Reconcile a Visit return plan against fresh account reads."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from voebb import Loan, TrafficLimited, VoebbError
from voebb.throttle import BERLIN

from .directory import next_opening_day
from .jobs import Job, JobRunner
from .places import Places, same_site, site_key
from .visit import loan_key, trip_bag, trip_keep

if TYPE_CHECKING:
    from .service import VoebbService

KIND = "return_check"
ACCOUNT_REQUESTS = 9  # login + loans page for a card without a reusable session


@dataclass
class ReturnPlan:
    basis: str
    expected: list[dict[str, Any]]
    excluded: list[dict[str, Any]]
    missing_baseline: list[str]
    unmatched_bag_keys: list[str]


def _row(account: str, loan: Loan) -> dict[str, Any]:
    return {
        "account": account,
        "key": loan_key(loan),
        "barcode": loan.barcode,
        "title": loan.title,
        "author": loan.author,
        "library": loan.library,
        "due_date": loan.due_date.isoformat() if loan.due_date else None,
    }


def _identity(row: dict[str, Any]) -> tuple[str, str]:
    # A loan without a barcode can be renewed without changing its identity.
    return row["account"], row["barcode"] or f"{row['title']}|{row['author']}"


async def _snapshot(service: VoebbService, branch: str) -> ReturnPlan:
    async with service.trip_lock(site_key(branch)):
        bag = set(await trip_bag(service, branch))
        keep = set((await trip_keep(service, branch))["keep"])
    expected, excluded, missing_baseline = [], [], []
    for name in service.settings.account_configs:
        account = await service.cached_account(name)
        if account is None:
            missing_baseline.append(name)
            continue
        for loan in account.loans:
            row = _row(name, loan)
            key = row["key"]
            intended = key in bag if bag else same_site(loan.library, branch)
            (expected if intended and key not in keep else excluded).append(row)

    unmatched = bag - keep - {row["key"] for row in expected}
    history = [
        row
        for row in await service.store.history_for_bag(unmatched)
        if row["account"] in service.settings.account_configs
    ]
    for key in sorted(unmatched):
        found = next((r for r in history if r["key"] == key), None)
        if found is None and "|" in key:
            title = key.rpartition("|")[0]
            matches = [
                r
                for r in history
                if r["title"] == title and r["key"] == f"{r['title']}|{r['author']}"
            ]
            found = matches[0] if len(matches) == 1 else None
        if found:
            expected.append(
                {
                    **{field: found[field] for field in ("account", "title", "author", "library")},
                    "key": key,
                    "barcode": found["key"] if "|" not in found["key"] else "",
                    "due_date": None,
                    "observed_returned_at": found["returned_at"],
                }
            )
            unmatched.remove(key)
    return ReturnPlan(
        "bag" if bag else "branch", expected, excluded, missing_baseline, sorted(unmatched)
    )


async def start_return_check(
    service: VoebbService, jobs: JobRunner, branch: str, *, origin: str
) -> Job:
    site = site_key(branch)
    key = f"{KIND}:{site}"
    if (job := jobs.get(key)) and job.running:
        return job
    plan = await _snapshot(service, branch)

    async def work(job: Job) -> None:
        await _run(service, branch, site, plan, job)

    return await jobs.submit(
        KIND,
        work,
        key=key,
        total=len(service.settings.account_configs),
        args={"branch": branch},
        origin=origin,
    )


async def last_return_check(service: VoebbService, branch: str) -> dict[str, Any] | None:
    saved = await service.store.return_check_get(site_key(branch.strip()))
    return saved["result"] if saved else None


async def queue_due_return_check(service: VoebbService, jobs: JobRunner) -> Job | None:
    site = await service.store.return_check_due(time.time())
    if not site:
        return None
    key = f"{KIND}:{site}"
    if (job := jobs.get(key)) and job.running:
        return job
    saved = await service.store.return_check_get(site)
    if not saved or not saved["pending"]:
        return None
    pending = saved["pending"]
    branch = pending["branch"]

    async def work(job: Job) -> None:
        plan = ReturnPlan("recheck", pending["loans"], [], [], [])
        await _run(service, branch, site, plan, job, initial_job_id=pending["initial_job_id"])

    return await jobs.submit(
        KIND,
        work,
        key=key,
        total=len(service.settings.account_configs),
        args={"branch": branch, "initial_job_id": pending["initial_job_id"]},
        background=True,
    )


async def _read_cards(service: VoebbService, job: Job) -> tuple[dict, dict, dict]:
    from .service import ActionNotAllowed

    names = list(service.settings.account_configs)
    current: dict[str, list[dict[str, Any]]] = {}
    checked: dict[str, float] = {}
    errors: dict[str, str] = {}
    try:
        service.throttle.check(ACCOUNT_REQUESTS * len(names))
    except TrafficLimited as err:
        return current, checked, dict.fromkeys(names, str(err))
    for name in names:
        try:
            fetched = await service.account(name, require_live=True)
            current[name] = [_row(name, loan) for loan in fetched.data.loans]
            checked[name] = fetched.fetched_at.timestamp()
        except (VoebbError, ActionNotAllowed) as err:
            errors[name] = str(err)
        await job.step()
    return current, checked, errors


async def _run(
    service: VoebbService,
    branch: str,
    site: str,
    plan: ReturnPlan,
    job: Job,
    *,
    initial_job_id: str | None = None,
) -> None:
    current, checked, errors = await _read_cards(service, job)
    live = {_identity(row): row for card in current.values() for row in card}
    expected = {_identity(row): row for row in plan.expected}
    excluded = {_identity(row): row for row in plan.excluded}
    if plan.basis != "recheck":
        excluded |= {key: row for key, row in live.items() if key not in expected}
    booked, still, unverified = [], [], []
    for key, row in expected.items():
        account = row["account"]
        if account not in current:
            errors.setdefault(account, "The card is no longer configured for this check")
            unverified.append(row)
        elif key in live:
            still.append(live[key])
        else:
            booked.append(
                {
                    **row,
                    "booked_at": None,
                    "observed_returned_at": row.get("observed_returned_at") or checked[account],
                }
            )
    result = {
        "job_id": job.id,
        "initial_job_id": initial_job_id,
        "branch": branch,
        "basis": plan.basis,
        "checked_at_by_card": checked,
        "refresh_errors": errors,
        "missing_baseline": plan.missing_baseline,
        "unmatched_bag_keys": plan.unmatched_bag_keys,
        "booked": booked,
        "still_on_loan": still,
        "unverified": unverified,
        "not_part_of_check": list(excluded.values()),
        "recheck_at": None,
        "recheck_error": None,
    }
    pending = {}
    if initial_job_id is None:
        pending = await _schedule(service, site, result, job.created_at)
    await service.store.return_check_put(site, result, pending, result["recheck_at"])
    service.changed(f"return_check:{site}")
    job.result = result
    if errors:
        job.error = "Fresh account data unavailable for " + ", ".join(errors)
    elif plan.missing_baseline or plan.unmatched_bag_keys:
        job.error = "Some loans could not be matched to the return plan"
    if initial_job_id is not None:
        await _notify_recheck(service, result)


async def _schedule(
    service: VoebbService, site: str, result: dict[str, Any], requested_at: float
) -> dict:
    saved = await service.store.return_check_get(site)
    previous = saved["pending"] if saved else {}
    returned = {_identity(row) for row in result["booked"]}
    waiting = {
        _identity(row): row for row in previous.get("loans", []) if _identity(row) not in returned
    }
    recheck_at = saved["recheck_at"] if waiting else None
    waiting.update((_identity(row), row) for row in result["still_on_loan"])
    if not waiting:
        return {}
    branch = previous["branch"] if recheck_at is not None else result["branch"]
    initial_job_id = previous["initial_job_id"] if recheck_at is not None else result["job_id"]
    if recheck_at is None:
        places = service.places or Places(service.settings, service.store)
        when = next_opening_day(
            places.branch(branch) or {},
            datetime.fromtimestamp(requested_at, BERLIN),
            timedelta(minutes=service.settings.return_check_delay_minutes),
        )
        if when is None:
            result["recheck_error"] = "No reliable opening hours for this branch"
            return {}
        recheck_at = when.timestamp()
    result["recheck_at"] = recheck_at
    return {
        "branch": branch,
        "loans": list(waiting.values()),
        "initial_job_id": initial_job_id,
    }


async def _notify_recheck(service: VoebbService, result: dict[str, Any]) -> None:
    booked = result["booked"]
    still = result["still_on_loan"]
    unverified = result["unverified"]
    payload = {
        "branch": result["branch"],
        "job_id": result["job_id"],
        "initial_job_id": result["initial_job_id"],
        "booked_late": booked,
        "still_missing": still,
        "unverified": unverified,
        "refresh_errors": result["refresh_errors"],
    }
    await service.store.event("return_check_result", **payload)
    lines = []
    for label, rows in (
        ("Booked", booked),
        ("Still on loan", still),
        ("Could not verify", unverified),
    ):
        if rows:
            lines.append(f"{label}: " + ", ".join(row["title"] for row in rows))
    await service.notifier.send(
        "return_check_result", f"VÖBB returns at {result['branch']}", "\n".join(lines), **payload
    )
