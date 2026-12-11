"""Small JSON REST API, shaped for Home Assistant RESTful sensors / rest_command.

Flat, predictable payloads: HA templates read e.g. ``value_json.next_due`` and
``value_json.loans_count``. OpenAPI docs at /docs (behind the same token).
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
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

from .discovery import Discovered, DiscoveryService
from .service import ActionNotAllowed, Fetched, VoebbService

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


@router.get("/account")
async def account(service: Service, refresh: bool = False) -> dict:
    fetched = await service.account(refresh=refresh)
    acc = fetched.data
    next_due = acc.next_due
    return {
        **_meta(fetched),
        "loans_count": len(acc.loans),
        "next_due": next_due.isoformat() if next_due else None,
        "days_until_next_due": (next_due - date.today()).days if next_due else None,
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
async def renew(body: RenewRequest, service: Service) -> dict:
    barcodes = body.barcodes
    if barcodes is None and body.due_within_days is not None:
        acc = (await service.account()).data
        barcodes = [
            loan.barcode
            for loan in acc.loans
            if loan.due_date
            and (loan.due_date - date.today()).days <= body.due_within_days
            and not loan.renewal_blocked
        ]
        if not barcodes:
            return {"dry_run": body.dry_run, "results": [], "note": "nothing due in that window"}
    results = await service.renew(barcodes, dry_run=body.dry_run)
    return {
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


# ------------------------------------------------------------------- wishlist


class WishlistAdd(BaseModel):
    item_id: str
    title: str = ""
    author: str = ""
    note: str = ""
    branches: list[str] | None = None


@router.get("/wishlist")
async def wishlist(service: Service) -> dict:
    entries = await service.wishlist()
    return {
        "count": len(entries),
        "available_count": sum(bool(e.available) for e in entries),
        "entries": to_jsonable_python(entries),
    }


@router.post("/wishlist", status_code=201)
async def wishlist_add(body: WishlistAdd, service: Service) -> dict:
    return to_jsonable_python(await service.wishlist_add(**body.model_dump()))


@router.delete("/wishlist/{item_id}")
async def wishlist_remove(item_id: str, service: Service) -> dict:
    if not await service.wishlist_remove(item_id):
        raise HTTPException(404, "not on the wishlist")
    return {"removed": item_id}


# ----------------------------------------------------------- pickup & orders


@router.get("/items/{item_id}/pickup")
async def pickup_plan(item_id: str, service: Service, refresh: bool = False) -> dict:
    fetched, options = await service.pickup_plan(item_id, refresh=refresh)
    return {**_meta(fetched), "title": fetched.data.title, "options": to_jsonable_python(options)}


class OrderRequest(BaseModel):
    item_id: str
    pickup_branch: str = ""
    dry_run: bool = True


@router.post("/orders")
async def order(body: OrderRequest, service: Service) -> dict:
    return to_jsonable_python(
        await service.order_item(body.item_id, body.pickup_branch, dry_run=body.dry_run)
    )


@router.get("/reservations")
async def reservations(service: Service, refresh: bool = False) -> dict:
    fetched = await service.reservations(refresh=refresh)
    return {
        **_meta(fetched),
        "count": len(fetched.data),
        "reservations": to_jsonable_python(fetched.data),
    }


@router.get("/history")
async def history(service: Service, limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict:
    return {"history": await service.reading_history(limit)}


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
async def authors(discovery: Discovery) -> dict:
    return {"authors": await discovery.followed()}


@router.post("/authors", status_code=201)
async def follow(body: AuthorBody, discovery: Discovery) -> dict:
    await discovery.follow(body.name)
    return {"following": body.name}


@router.delete("/authors/{name}")
async def unfollow(name: str, discovery: Discovery) -> dict:
    if not await discovery.unfollow(name):
        raise HTTPException(404, "not followed")
    return {"removed": name}


# --------------------------------------------------------------------- errors


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(TrafficLimited)
    async def _limited(_: Request, err: TrafficLimited) -> JSONResponse:
        headers = {}
        if err.retry_at:
            from datetime import datetime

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
    simple(NotSupportedYet, 501, "not_implemented_yet")
    simple(ProviderError, 503, "metadata_unavailable")
    simple(ValueError, 422, "invalid_input")
    simple(ActionNotAllowed, 403, "not_allowed")
    simple(AuthError, 502, "voebb_auth_failed")
    simple(ParseError, 502, "voebb_page_changed")
    simple(VoebbError, 502, "voebb_error")
