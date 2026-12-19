"""Reconcile a Visit return plan against fresh account reads."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as wall_time
from typing import TYPE_CHECKING, Any

from voebb import Account, Loan, TrafficLimited, VoebbError
from voebb.throttle import BERLIN

from .directory import next_opening_day
from .jobs import Job, JobRunner
from .places import Places, same_site, site_key
from .visit import loan_key, trip_bag, trip_keep

if TYPE_CHECKING:
    from .service import Fetched, VoebbService

KIND = "return_check"
ACCOUNT_REQUESTS = 9  # login + loans page for a card without a reusable session
MAX_RECHECK_ATTEMPTS = 3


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
        await _recover_claim(service, jobs, site)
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


async def return_check_status(service: VoebbService, jobs: JobRunner, branch: str) -> dict:
    site = site_key(branch)
    saved = await service.store.return_check_get(site)
    result = saved["result"] if saved else None
    manual = jobs.get(f"{KIND}:{site}")
    if manual and manual.running:
        return {"job": manual.row(), "result": result}
    claim = saved["pending"].get("claim") if saved else None
    followup = jobs.get(claim) if claim else None
    if followup is None and result:
        followup = await jobs.find(result["job_id"])
    job = max(
        (j for j in (manual, followup) if j),
        key=lambda j: (j.running, j.finished_at or j.created_at),
        default=None,
    )
    return {"job": job.row() if job else None, "result": result}


async def queue_due_return_check(service: VoebbService, jobs: JobRunner) -> Job | None:
    for site in await service.store.return_checks_claimed():
        await _recover_claim(service, jobs, site)
    if site := await service.store.return_check_due(time.time()):
        return await _queue_recheck(service, jobs, site)
    return None


async def _queue_recheck(service: VoebbService, jobs: JobRunner, site: str) -> Job | None:
    async with service.trip_lock(site):
        saved = await service.store.return_check_get(site)
        if not saved or saved["recheck_at"] is None or saved["recheck_at"] > time.time():
            return None
        pending = saved["pending"]
        if not pending:
            await service.store.return_check_put(site, saved["result"], {}, None)
            return None
        attempt = pending.get("attempts", 0) + 1
        initial = pending["initial_job_id"]
        branch = pending["branch"]
        queued_plan = ReturnPlan("recheck", pending["loans"], [], [], [])
        key = f"{KIND}_followup:{site}:{initial}:{attempt}"
        # Claim before queuing. The job key lets recovery find the outcome after a restart,
        # including a crash between committing this claim and submitting the job.
        await service.store.return_check_put(
            site, saved["result"], {**pending, "attempts": attempt, "claim": key}, None
        )

        async def work(job: Job) -> None:
            async with service.trip_lock(site):
                current = await service.store.return_check_get(site)
                pending = current["pending"] if current else {}
                if pending.get("claim") != key:
                    return
                plan = ReturnPlan("recheck", pending["loans"], [], [], [])
            job.total = len(_card_names(service, plan))
            await _run(service, branch, site, plan, job, followup=pending)

        return await jobs.submit(
            KIND,
            work,
            key=key,
            total=len(_card_names(service, queued_plan)),
            args={"branch": branch, "initial_job_id": initial},
            background=True,
        )


async def _recover_claim(service: VoebbService, jobs: JobRunner, site: str) -> None:
    async with service.trip_lock(site):
        saved = await service.store.return_check_get(site)
        pending = saved["pending"] if saved else {}
        if not (key := pending.get("claim")):
            return
        job = jobs.get(key)
        row = job.row() if job else await service.store.job_by_key(key)
        if row and row["state"] in ("queued", "running"):
            return
        result = {**saved["result"], "recheck_at": None}
        if row and row["state"] == "cancelled":
            result["recheck_error"] = "Scheduled return check was cancelled"
            waiting = {}
        else:
            result["recheck_error"] = (
                row["error"] if row and row["error"] else "Scheduled job was interrupted"
            )
            waiting = _retry(service, result, pending, pending["loans"])
        await service.store.return_check_put(site, result, waiting, result["recheck_at"])
        service.changed(f"return_check:{site}")


def _card_names(service: VoebbService, plan: ReturnPlan) -> list[str]:
    needed = {row["account"] for row in plan.expected}
    return [
        name
        for name in service.settings.account_configs
        if plan.basis != "recheck" or name in needed
    ]


async def _read_cards(
    service: VoebbService, job: Job, names: list[str]
) -> tuple[
    dict[str, list[dict[str, Any]]], dict[str, float], dict[str, str], dict[str, str], set[str]
]:
    from .service import ActionNotAllowed, CacheMiss

    def record(name: str, fetched: Fetched[Account]) -> None:
        loans = fetched.data.loans
        current[name] = [_row(name, loan) for loan in loans]
        checked[name] = fetched.fetched_at.timestamp()
        count = fetched.data.summary.loans
        if count is not None and count != len(loans):
            warnings[name] = (
                f"The account overview reports {count} loans and the loans page lists {len(loans)}"
            )
            if count > len(loans):
                incomplete.add(name)

    current: dict[str, list[dict[str, Any]]] = {}
    checked: dict[str, float] = {}
    errors: dict[str, str] = {}
    warnings: dict[str, str] = {}
    incomplete: set[str] = set()
    remaining = []
    for name in names:
        try:
            record(name, await service.account(name, require_live=True, cache_only=True))
            await job.step()
        except CacheMiss:
            remaining.append(name)
    for i, name in enumerate(remaining):
        try:
            if i == 0:
                service.throttle.check(ACCOUNT_REQUESTS * len(remaining))
            record(name, await service.account(name, require_live=True))
        except TrafficLimited as err:
            errors.update(dict.fromkeys(remaining[i:], str(err)))
            break
        except (VoebbError, ActionNotAllowed) as err:
            errors[name] = str(err)
        await job.step()
    return current, checked, errors, warnings, incomplete


async def _run(
    service: VoebbService,
    branch: str,
    site: str,
    plan: ReturnPlan,
    job: Job,
    *,
    followup: dict[str, Any] | None = None,
) -> None:
    initial_job_id = followup["initial_job_id"] if followup else None
    current, checked, errors, warnings, incomplete = await _read_cards(
        service, job, _card_names(service, plan)
    )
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
        elif account in incomplete:
            unverified.append(row)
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
        "refresh_warnings": warnings,
        "missing_baseline": plan.missing_baseline,
        "unmatched_bag_keys": plan.unmatched_bag_keys,
        "booked": booked,
        "still_on_loan": still,
        "unverified": unverified,
        "not_part_of_check": list(excluded.values()),
        "recheck_at": None,
        "recheck_error": None,
    }
    async with service.trip_lock(site):
        if followup:
            pending = _retry(service, result, followup, unverified) if unverified else {}
        else:
            pending = await _schedule(service, site, result, job.created_at)
        await service.store.return_check_put(
            site, result, pending, None if pending.get("claim") else result["recheck_at"]
        )
    service.changed(f"return_check:{site}")
    job.result = result
    if errors:
        job.error = "Fresh account data unavailable for " + ", ".join(errors)
    elif plan.missing_baseline or plan.unmatched_bag_keys:
        job.error = "Some loans could not be matched to the return plan"
    if followup and (booked or still or not pending):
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
    continued = bool(waiting)
    waiting.update((_identity(row), row) for row in result["still_on_loan"] + result["unverified"])
    if not waiting:
        return {}
    if continued:
        result["recheck_at"] = (
            saved["result"].get("recheck_at") if previous.get("claim") else saved["recheck_at"]
        )
        return {**previous, "loans": list(waiting.values())}
    if not _set_recheck_time(service, result, result["branch"], requested_at):
        return {}
    return {
        "branch": result["branch"],
        "loans": list(waiting.values()),
        "initial_job_id": result["job_id"],
    }


def _set_recheck_time(
    service: VoebbService, result: dict, branch: str, after: float, *, next_day: bool = False
) -> bool:
    places = service.places or Places(service.settings, service.store)
    now = datetime.fromtimestamp(after, BERLIN)
    if next_day:
        now = datetime.combine(now.date(), wall_time.max, BERLIN)
    when = next_opening_day(
        places.branch(branch) or {},
        now,
        timedelta(minutes=service.settings.return_check_delay_minutes),
    )
    if when is None:
        result["recheck_error"] = "No reliable opening hours for this branch"
        return False
    result["recheck_at"] = when.timestamp()
    return True


def _retry(service: VoebbService, result: dict, pending: dict, loans: list[dict]) -> dict:
    if pending["attempts"] >= MAX_RECHECK_ATTEMPTS:
        result["recheck_error"] = "Scheduled return check reached its attempt limit"
        return {}
    if not _set_recheck_time(service, result, pending["branch"], time.time(), next_day=True):
        return {}
    return {**pending, "loans": loans, "claim": None}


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
        "refresh_warnings": result["refresh_warnings"],
        "recheck_at": result["recheck_at"],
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
