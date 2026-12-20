"""SPA API for the app shell and the Loans page (docs/SPA_API.md "Shell and Loans").

* ``GET /shell``: the rail's footer - today's VÖBB requests and the build.
* ``POST /language``: the language switch; the same cookie as ``/web/lang/{code}``, so
  the web app and the app stay in one language.
* ``GET /loans/extras``: what the Loans rows show next to ``GET /loans`` - short branch
  names with the ★ of the card's preferred branches, "read before", the read marks per
  reader, and returned loans waiting for "who read it?". No VÖBB request. The ✓ Read
  toggle and the answers to "who read it?" write through ``/reading/...``
  (spa_api_reading.py), like everywhere else in the app.

Mounted next to ``spa_api.router`` by ``install_spa_api`` (same prefix, auth and CSRF header).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .i18n import LANGUAGES
from .pickup import is_preferred
from .places import short_name
from .readlog import is_game
from .spa_api import CSRF, PREFIX, Service, User, _cover_keys
from .spa_api_reading import PendingOut, pending_returned
from .version import build_info
from .viewmodels import load_people, loan_key, readlog
from .web import LANG_COOKIE, use_language

router = APIRouter(prefix=PREFIX, tags=["spa"], dependencies=[Depends(use_language)])


class TrafficOut(BaseModel):
    used: int
    budget: int
    remaining: int
    circuit_open: bool


class ShellBuildOut(BaseModel):
    version: str
    short: str = Field(description="Short commit id ('' outside git / CI builds)")
    label: str


class ShellOut(BaseModel):
    traffic: TrafficOut
    build: ShellBuildOut


class LanguageIn(BaseModel):
    code: str


class LanguageOut(BaseModel):
    language: str


class LoanExtraOut(BaseModel):
    card: str
    key: str = Field(description="LoanOut.key")
    branch_short: str
    branch_preferred: bool = Field(description="One of the card's preferred branches (★)")
    readable: bool = Field(description="Not a game: it can be marked as read")
    read_before: bool = Field(description="Someone borrowed or marked it before")
    marked: dict[str, str] = Field(description="Reader id -> key of their read mark")
    isbn: str = ""


class LoanExtrasOut(BaseModel):
    loans: list[LoanExtraOut]
    returned: list[PendingOut] = Field(description="Returned loans: who read them? (newest)")


@router.get("/shell", response_model=ShellOut)
async def shell(user: User, service: Service) -> ShellOut:
    """The rail's footer: VÖBB requests today and the running build (no request)."""
    stats = service.throttle.stats()
    build = build_info()
    return ShellOut(
        traffic=TrafficOut(
            used=stats.used,
            budget=stats.budget,
            remaining=stats.remaining,
            circuit_open=stats.circuit_open,
        ),
        build=ShellBuildOut(version=build["version"], short=build["short"], label=build["label"]),
    )


@router.post("/language", response_model=LanguageOut, dependencies=[CSRF])
async def language(
    user: User, service: Service, body: LanguageIn, response: Response
) -> LanguageOut:
    """Choose the language: the web app's cookie (path /web, a year)."""
    if body.code not in LANGUAGES:
        raise HTTPException(422, "unknown language")
    response.set_cookie(
        LANG_COOKIE,
        body.code,
        max_age=365 * 86400,
        path="/web",
        samesite="lax",
        httponly=True,
        secure=service.settings.web_public_url.startswith("https://"),
    )
    return LanguageOut(language=body.code)


@router.get("/loans/extras", response_model=LoanExtrasOut)
async def loans_extras(request: Request, user: User, service: Service) -> LoanExtrasOut:
    """Branch names, read marks and returned loans for the Loans page (no VÖBB request:
    the loans come from the cache, like ``GET /loans``)."""
    people = await load_people(service, swr=True)
    everything = [(p["name"], loan) for p in people for loan in p.get("loans", [])]
    covers = await _cover_keys(request, [loan for _c, loan in everything])
    log = await readlog(service)
    readers = [r.id for r in service.readers]
    out = []
    for card, loan in everything:
        isbn = covers.get(loan.barcode, "") if loan.barcode else ""
        book = {"isbn": isbn, "title": loan.title, "author": loan.author}
        readable = not is_game(loan.media_type)
        marked = {}
        if readable:
            marked = {r: key for r in readers if (key := log.marked(r, **book))}
        out.append(
            LoanExtraOut(
                card=card,
                key=loan_key(loan),
                branch_short=short_name(loan.library) if loan.library else "",
                branch_preferred=bool(loan.library)
                and is_preferred(loan.library, service.settings.branches_for(card)),
                readable=readable,
                read_before=readable and any(h.kind != "now" for h in log.find(**book)),
                marked=marked,
                isbn=isbn,
            )
        )
    return LoanExtrasOut(loans=out, returned=await pending_returned(service))
