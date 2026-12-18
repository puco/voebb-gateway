"""Small JSON REST API, shaped for Home Assistant RESTful sensors / rest_command.

Flat, predictable payloads: HA templates read e.g. ``value_json.next_due`` and
``value_json.loans_count``. OpenAPI docs at /docs (behind the same token).

Per-person routes live under ``/api/v1/accounts/{account}/...``; the un-prefixed routes
(``/api/v1/account`` etc.) are aliases for the default account and also accept
``?account=name``.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from books import ProviderError
from voebb import (
    AuthError,
    Format,
    NotSupportedYet,
    ParseError,
    TrafficLimited,
    UnknownItem,
    VoebbError,
)
from voebb.throttle import today_berlin

from .discovery import Discovered, DiscoveryService
from .games import GamesService
from .places import site_key
from .series_follow import UnknownFollowedSeries
from .service import ActionNotAllowed, Fetched, UnknownAccount, VoebbService

router = APIRouter(prefix="/api/v1")


def get_service(request: Request) -> VoebbService:
    return request.app.state.service


Service = Annotated[VoebbService, Depends(get_service)]


def get_discovery(request: Request) -> DiscoveryService:
    return request.app.state.discovery


Discovery = Annotated[DiscoveryService, Depends(get_discovery)]


def _discovered(d: Discovered) -> dict[str, Any]:
    return {
        "book": to_jsonable_python(d.book),
        "voebb": {
            "checked": d.voebb.checked,
            "in_catalogue": d.voebb.in_catalogue,
            "available_now": d.voebb.available_now,
            "matches": to_jsonable_python(d.voebb.matches),
            "note": d.voebb.note,
        },
    }


def _meta(fetched: Fetched) -> dict[str, Any]:
    return {
        "fetched_at": fetched.fetched_at.isoformat(),
        "source": fetched.source,
        "age_minutes": fetched.age_minutes,
        "warning": fetched.warning,
    }


def _loan_json(loan) -> dict[str, Any]:
    data = {k: v for k, v in asdict(loan).items() if k != "checkbox"}
    return {**to_jsonable_python(data), "days_left": loan.days_left}


# --------------------------------------------------------------------- status


@router.get("/status")
async def status(service: Service) -> dict:
    return to_jsonable_python(await service.status())


# -------------------------------------------------------------------- account


@router.get("/accounts")
async def accounts(service: Service) -> dict:
    """Configured people and what the cache knows about them (no live request)."""
    return {"accounts": to_jsonable_python(await service.accounts_info())}


@router.get("/family/due")
async def family_due(
    service: Service, days: Annotated[int, Query(ge=0, le=60)] = 7, refresh: bool = False
) -> dict:
    """All loans due within ``days`` across every card, soonest first."""
    loans: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for name, fetched in (await service.all_accounts(refresh=refresh)).items():
        if isinstance(fetched, VoebbError):
            errors[name] = f"{type(fetched).__name__}: {fetched}"
            continue
        for loan in fetched.data.loans:
            if loan.due_date and (loan.due_date - today_berlin()).days <= days:
                loans.append(
                    {
                        "account": name,
                        "display_name": service.display_name(name),
                        **_loan_json(loan),
                    }
                )
    loans.sort(key=lambda loan: loan["due_date"])
    return {"days": days, "count": len(loans), "loans": loans, "errors": errors}


@router.get("/account")
@router.get("/accounts/{account}/account")
async def account(service: Service, account: str = "", refresh: bool = False) -> dict:
    fetched = await service.account(account, refresh=refresh)
    acc = fetched.data
    next_due = acc.next_due
    return {
        **_meta(fetched),
        "account": service.resolve(account),
        "loans_count": len(acc.loans),
        "next_due": next_due.isoformat() if next_due else None,
        "days_until_next_due": (next_due - today_berlin()).days if next_due else None,
        "renewal_blocked_count": sum(loan.renewal_blocked for loan in acc.loans),
        "summary": to_jsonable_python(acc.summary),
        "loans": [_loan_json(loan) for loan in acc.loans],
    }


class RenewRequest(BaseModel):
    barcodes: list[str] | None = Field(
        None, description="Omit to select by due_within_days, or all"
    )
    due_within_days: int | None = Field(None, ge=0, description="Only loans due within N days")
    dry_run: bool = True


@router.post("/renew")
@router.post("/accounts/{account}/renew")
async def renew(body: RenewRequest, service: Service, account: str = "") -> dict:
    barcodes = body.barcodes
    if barcodes is None and body.due_within_days is not None:
        acc = (await service.account(account)).data
        barcodes = [
            loan.barcode
            for loan in acc.loans
            if loan.due_date
            and (loan.due_date - today_berlin()).days <= body.due_within_days
            and not loan.renewal_blocked
        ]
        if not barcodes:
            return {"dry_run": body.dry_run, "results": [], "note": "nothing due in that window"}
    results = await service.renew(barcodes, account, dry_run=body.dry_run)
    return {
        "account": service.resolve(account),
        "dry_run": body.dry_run,
        "renewed": sum(r.success for r in results) if not body.dry_run else 0,
        "results": to_jsonable_python(results),
    }


# ------------------------------------------------------------------ catalogue


@router.get("/search")
async def search(
    service: Service,
    q: Annotated[str, Query(min_length=2)],
    formats: Annotated[str, Query(description="comma separated, e.g. book,dvd")] = "",
    limit: Annotated[int, Query(ge=1, le=30)] = 10,
    refresh: bool = False,
) -> dict:
    try:
        fmts = [Format[f.strip().upper()] for f in formats.split(",") if f.strip()]
    except KeyError as err:
        raise HTTPException(
            422, f"unknown format {err}; one of {[f.name.lower() for f in Format]}"
        ) from err
    fetched = await service.search(q, fmts, limit, refresh=refresh)
    return {**_meta(fetched), "results": to_jsonable_python(fetched.data)}


@router.get("/items/{item_id}")
async def item(item_id: str, service: Service, refresh: bool = False) -> dict:
    fetched = await service.item(item_id, refresh=refresh)
    return {
        **_meta(fetched),
        "item": to_jsonable_python(fetched.data),
        "available_branches": fetched.data.available_branches,
    }


# ---------------------------------------------------------------------- games


def get_games(request: Request) -> GamesService:
    return request.app.state.games


Games = Annotated[GamesService, Depends(get_games)]


@router.get("/games")
async def games(
    games: Games,
    platform: Annotated[str, Query(description="switch, switch2, …; empty = configured")] = "",
    available: bool = True,
    branch: str = "",
) -> dict:
    """Games index of the household's branches (docs/GAMES.md). No VÖBB request -
    HA sensor: state = count, attribute games = titles."""
    index = await games.list_games(platform, available_only=available, branch=branch)
    return {"count": len(index["games"]), **index}


class GamesRefresh(BaseModel):
    branch: str = ""


@router.post("/games/refresh")
async def games_refresh(body: GamesRefresh, games: Games) -> dict:
    """Rescan one branch live (at most once a day per branch)."""
    return await games.refresh(body.branch)


class GameWatch(BaseModel):
    record_id: str
    reader: str = ""
    notify: bool = True
    dry_run: bool = True


@router.get("/games/watch")
async def list_watched_games(service: Service, reader: str = "", refresh: bool = False) -> dict:
    return to_jsonable_python(await service.list_watched_games(reader, refresh=refresh))


@router.post("/games/watch")
async def watch_game(body: GameWatch, service: Service) -> dict:
    return to_jsonable_python(await service.watch_game(**body.model_dump()))


@router.delete("/games/watch/{record_id}")
async def unwatch_game(
    record_id: str, service: Service, reader: str = "", dry_run: bool = True
) -> dict:
    return await service.unwatch_game(record_id, reader, dry_run=dry_run)


# ------------------------------------------------------------------- wishlist


class WishlistAdd(BaseModel):
    item_id: str
    title: str = ""
    author: str = ""
    note: str = ""
    # only alert for these branches (substring match); omitted = the reader's preferred
    # branches, like the web app; [] = any branch
    branches: list[str] | None = None


@router.get("/wishlist")
@router.get("/accounts/{account}/wishlist")
async def wishlist(service: Service, account: str = "") -> dict:
    entries = await service.wishlist(account)
    return {
        "count": len(entries),
        "available_count": sum(bool(e.available) for e in entries),
        "entries": to_jsonable_python(entries),
    }


@router.post("/wishlist", status_code=201)
@router.post("/accounts/{account}/wishlist", status_code=201)
async def wishlist_add(body: WishlistAdd, service: Service, account: str = "") -> dict:
    data = body.model_dump()
    return to_jsonable_python(await service.wishlist_add(data.pop("item_id"), account, **data))


@router.delete("/wishlist/{item_id}")
@router.delete("/accounts/{account}/wishlist/{item_id}")
async def wishlist_remove(item_id: str, service: Service, account: str = "") -> dict:
    if not await service.wishlist_remove(item_id, account):
        raise HTTPException(404, "not on the wishlist")
    return {"removed": item_id}


# --------------------------------------------------------------------- visit


@router.get("/visit/wishes")
async def visit_wishes(service: Service, branch: str, reader: str = "") -> dict:
    return to_jsonable_python(await service.wishes_at(branch, reader=reader))


class ShelfMiss(BaseModel):
    record_id: str
    branch: str
    reader: str = ""


@router.post("/visit/not-on-shelf")
async def not_on_shelf(body: ShelfMiss, service: Service) -> dict:
    return to_jsonable_python(await service.not_on_shelf(**body.model_dump()))


class ReturnCheck(BaseModel):
    branch: str


@router.post("/visit/return-check", status_code=202)
async def start_return_check(body: ReturnCheck, service: Service, request: Request) -> dict:
    job = await service.return_check(
        body.branch, request.app.state.jobs, origin=request.headers.get("x-origin", "")
    )
    return job.row()


@router.get("/visit/return-check")
async def last_return_check(service: Service, request: Request, branch: str) -> dict:
    branch = branch.strip()
    if not branch:
        raise ValueError("give the branch where you returned the loans")
    jobs = request.app.state.jobs
    result = await service.last_return_check(branch)
    job = jobs.get(f"return_check:{site_key(branch)}")
    if job is None and result:
        job = await jobs.find(result["job_id"])
    return {"job": job.row() if job else None, "result": result}


# ----------------------------------------------------------- pickup & orders


@router.get("/items/{item_id}/pickup")
@router.get("/accounts/{account}/items/{item_id}/pickup")
async def pickup_plan(
    item_id: str, service: Service, account: str = "", refresh: bool = False
) -> dict:
    fetched, options = await service.pickup_plan(item_id, account, refresh=refresh)
    return {**_meta(fetched), "title": fetched.data.title, "options": to_jsonable_python(options)}


class OrderRequest(BaseModel):
    item_id: str
    pickup_branch: str = ""
    dry_run: bool = True


@router.post("/orders")
@router.post("/accounts/{account}/orders")
async def order(body: OrderRequest, service: Service, account: str = "") -> dict:
    return to_jsonable_python(
        await service.order_item(body.item_id, body.pickup_branch, account, dry_run=body.dry_run)
    )


@router.get("/reservations")
@router.get("/accounts/{account}/reservations")
async def reservations(service: Service, account: str = "", refresh: bool = False) -> dict:
    fetched = await service.reservations(account, refresh=refresh)
    return {
        **_meta(fetched),
        "count": len(fetched.data),
        "reservations": to_jsonable_python(fetched.data),
    }


@router.get("/history")
@router.get("/accounts/{account}/history")
async def history(
    service: Service, account: str = "", limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> dict:
    return {"history": await service.reading_history(limit, account)}


# ------------------------------------------------------------------ discovery


@router.get("/books/{isbn}")
async def book(isbn: str, discovery: Discovery) -> dict:
    found = await discovery.book_info(isbn=isbn)
    if found is None:
        raise HTTPException(404, "no metadata found for this ISBN")
    return to_jsonable_python(found)


@router.get("/lookup")
async def lookup(
    discovery: Discovery, isbn: str = "", title: str = "", author: str = "", refresh: bool = False
) -> dict:
    """ISBN scan / title -> is it in VÖBB? (e.g. from an HA barcode-scanner automation)"""
    if not (isbn or title):
        raise HTTPException(422, "isbn or title required")
    found = await discovery.find_in_voebb(isbn=isbn, title=title, author=author, refresh=refresh)
    if found is None:
        raise HTTPException(404, "nothing found")
    return _discovered(found)


@router.get("/discover")
async def discover(
    discovery: Discovery,
    q: str = "",
    author: str = "",
    subject: str = "",
    similar_to_isbn: str = "",
    limit: Annotated[int, Query(ge=1, le=20)] = 8,
) -> dict:
    if not (q or author or subject or similar_to_isbn):
        raise HTTPException(422, "give q, author, subject or similar_to_isbn")
    found = await discovery.discover(
        query=q, author=author, subject=subject, similar_to_isbn=similar_to_isbn, limit=limit
    )
    return {"results": [_discovered(d) for d in found]}


class AuthorBody(BaseModel):
    name: str


@router.get("/authors")
@router.get("/accounts/{account}/authors")
async def authors(discovery: Discovery, account: str = "") -> dict:
    return {"authors": await discovery.followed(account)}


@router.post("/authors", status_code=201)
@router.post("/accounts/{account}/authors", status_code=201)
async def follow(body: AuthorBody, discovery: Discovery, account: str = "") -> dict:
    await discovery.follow(body.name, account)
    return {"following": body.name}


@router.delete("/authors/{name}")
@router.delete("/accounts/{account}/authors/{name}")
async def unfollow(name: str, discovery: Discovery, account: str = "") -> dict:
    if not await discovery.unfollow(name, account):
        raise HTTPException(404, "not followed")
    return {"removed": name}


class FollowSeriesBody(BaseModel):
    series: str
    author: str | None = None
    dnb_series_ids: list[str] | None = None
    language: str | None = None
    in_order: bool | None = None
    watch_ahead: int | None = Field(None, ge=0)
    notify_shelf: bool | None = None
    notify_new: bool | None = None


@router.get("/followed-series")
@router.get("/readers/{reader}/followed-series")
async def followed_series(discovery: Discovery, reader: str = "", refresh: bool = False) -> dict:
    reader = discovery.voebb.resolve_reader(reader)
    overviews = await discovery.series_follow.list_followed_series(reader, refresh=refresh)
    return to_jsonable_python(
        {
            "reader": reader,
            "as_of": datetime.now(UTC).isoformat(),
            "count": len(overviews),
            "series": [overview.as_dict() for overview in overviews],
        }
    )


@router.get("/followed-series/{key}")
@router.get("/readers/{reader}/followed-series/{key}")
async def series_overview(
    key: str, discovery: Discovery, reader: str = "", refresh: bool = False
) -> dict:
    overview = await discovery.series_follow.followed_series_overview(reader, key, refresh=refresh)
    return to_jsonable_python(overview.as_dict(detail=True))


@router.post("/followed-series")
@router.post("/readers/{reader}/followed-series")
async def follow_series(body: FollowSeriesBody, discovery: Discovery, reader: str = "") -> dict:
    follow = await discovery.series_follow.follow_series(reader=reader, **body.model_dump())
    return {"follow": to_jsonable_python(follow)}


@router.delete("/followed-series/{key}")
@router.delete("/readers/{reader}/followed-series/{key}")
async def unfollow_series(key: str, discovery: Discovery, reader: str = "") -> dict:
    if not await discovery.series_follow.unfollow_series(reader, key):
        raise HTTPException(404, "series not followed")
    return {"removed": True}


# --------------------------------------------------------------------- errors


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(TrafficLimited)
    async def _limited(_: Request, err: TrafficLimited) -> JSONResponse:
        headers = {}
        if err.retry_at:
            seconds = max(
                1, int((err.retry_at - datetime.now(err.retry_at.tzinfo)).total_seconds())
            )
            headers["Retry-After"] = str(seconds)
        return JSONResponse({"error": "traffic_limited", "detail": str(err)}, 503, headers=headers)

    def simple(exc: type[Exception], status: int, code: str) -> None:
        async def handler(_: Request, err: Exception) -> JSONResponse:
            return JSONResponse({"error": code, "detail": str(err)}, status)

        app.add_exception_handler(exc, handler)

    # most specific first
    simple(UnknownItem, 404, "unknown_item")
    simple(UnknownAccount, 404, "unknown_account")
    simple(UnknownFollowedSeries, 404, "unknown_followed_series")
    simple(NotSupportedYet, 501, "not_implemented_yet")
    simple(ProviderError, 503, "metadata_unavailable")
    simple(ValueError, 422, "invalid_input")
    simple(ActionNotAllowed, 403, "not_allowed")
    simple(AuthError, 502, "voebb_auth_failed")
    simple(ParseError, 502, "voebb_page_changed")
    simple(VoebbError, 502, "voebb_error")
