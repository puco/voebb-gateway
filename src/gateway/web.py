"""Household web app at /web: OIDC login (Pocket ID), then server-rendered pages.

Thin like the MCP and REST layers - every read and write goes through VoebbService, so
caching, the traffic budget and the safety switches apply unchanged.

Security model (docs/WEB.md):
* Login: OIDC authorization code flow with PKCE (Authlib). The ``groups`` claim must
  contain ``VOEBB_OIDC_ALLOWED_GROUP``; members see and manage every configured card.
* Session: signed cookie (Starlette SessionMiddleware), path /web, HttpOnly, SameSite=Lax,
  Secure when the public URL is https. It holds the user's name/email/groups and a CSRF
  token - no VÖBB data, no OIDC tokens.
* Every POST carries the session's CSRF token (on top of SameSite=Lax).
* Writes keep their dry-run-first flow: "check renewals" asks VÖBB, then the person
  confirms which loans to renew.
"""

from __future__ import annotations

import functools
import hmac
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from books import ProviderError
from voebb import Format, TrafficLimited, VoebbError

from .config import Settings
from .covers import CoverService
from .discovery import DiscoveryService
from .service import ActionNotAllowed, VoebbService

log = logging.getLogger(__name__)

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
TEMPLATES.env.filters["when"] = lambda ts: datetime.fromtimestamp(ts).strftime("%d.%m. %H:%M")
CARD_WARN_DAYS = 30  # warn when a library card expires within this many days


class LoginRequired(Exception):
    def __init__(self, next_url: str) -> None:
        self.next_url = next_url


def _service(request: Request) -> VoebbService:
    return request.app.state.service


def _discovery(request: Request) -> DiscoveryService:
    return request.app.state.discovery


def _covers(request: Request) -> CoverService | None:
    return getattr(request.app.state, "covers", None)


COVER_CACHE = {"Cache-Control": "private, max-age=2592000, immutable"}
NO_COVER_CACHE = {"Cache-Control": "private, max-age=3600"}
PLACEHOLDER = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 60">'
    b'<rect width="40" height="60" rx="3" fill="#98a2b3" opacity=".25"/>'
    b'<path d="M12 18h16M12 24h16M12 30h10" stroke="#98a2b3" stroke-width="2"/></svg>'
)


def current_user(request: Request) -> dict[str, Any]:
    """The logged-in household member, or LoginRequired (-> redirect to /web/login)."""
    user = request.session.get("user")
    settings: Settings = request.app.state.service.settings
    if not user or user.get("exp", 0) < time.time():
        request.session.pop("user", None)
        raise LoginRequired(
            request.url.path + (f"?{request.url.query}" if request.url.query else "")
        )
    if settings.oidc_allowed_group and settings.oidc_allowed_group not in user.get("groups", []):
        raise HTTPException(403, "not in the allowed group")
    return user


User = Annotated[dict[str, Any], Depends(current_user)]
Service = Annotated[VoebbService, Depends(_service)]


def _csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = request.session["csrf"] = secrets.token_urlsafe(32)
    return token


def check_csrf(request: Request, csrf: Annotated[str, Form()] = "") -> None:
    expected = request.session.get("csrf", "")
    if not expected or not hmac.compare_digest(csrf, expected):
        raise HTTPException(403, "invalid form token - reload the page and try again")


CSRF = Depends(check_csrf)


def _safe_next(url: str | None) -> str:
    """Only local /web paths - never an open redirect."""
    if not url or not url.startswith("/web") or url.startswith("//") or urlsplit(url).netloc:
        return "/web/"
    return url


def render(request: Request, template: str, status: int = 200, **context: Any) -> HTMLResponse:
    service = _service(request)
    return TEMPLATES.TemplateResponse(
        request,
        template,
        {
            "user": request.session.get("user"),
            "csrf": _csrf_token(request),
            "people": [(n, service.display_name(n)) for n in service.settings.account_configs],
            "flash": request.session.pop("flash", None),
            "today": date.today(),
            **context,
        },
        status_code=status,
    )


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session["flash"] = {"message": message, "kind": kind}


def friendly(fn: Callable[..., Awaitable[Response]]) -> Callable[..., Awaitable[Response]]:
    """Library errors become an error page with a plain message (not the API's JSON)."""

    @functools.wraps(fn)
    async def wrapper(request: Request, *args: Any, **kwargs: Any) -> Response:
        try:
            return await fn(request, *args, **kwargs)
        except TrafficLimited as err:
            when = f" Live lookups resume around {err.retry_at:%H:%M}." if err.retry_at else ""
            message = f"VÖBB is not being asked right now: {err}.{when}"
        except ActionNotAllowed as err:
            message = str(err)
        except ProviderError as err:
            message = f"Book metadata services are unreachable right now ({err})."
        except VoebbError as err:
            message = f"VÖBB request failed: {type(err).__name__}: {err}"
        except ValueError as err:
            message = str(err)
        return render(request, "error.html", status=502, message=message)

    return wrapper


# ------------------------------------------------------------------- router


def make_oauth(settings: Settings) -> OAuth:
    oauth = OAuth()
    oauth.register(
        "pocketid",
        client_id=settings.oidc_client_id,
        client_secret=settings.oidc_client_secret.get_secret_value() or None,
        server_metadata_url=settings.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_kwargs={"scope": "openid profile email groups", "code_challenge_method": "S256"},
    )
    return oauth


def build_router(settings: Settings, oauth: OAuth) -> APIRouter:
    callback_url = settings.web_public_url.rstrip("/") + "/web/auth/callback"
    router = APIRouter(prefix="/web", include_in_schema=False)

    # ------------------------------------------------------------- login flow

    @router.get("/login")
    async def login(request: Request, next: str = "/web/") -> Response:
        request.session["next"] = _safe_next(next)
        return await oauth.pocketid.authorize_redirect(request, callback_url)

    @router.get("/auth/callback", name="auth_callback")
    async def auth_callback(request: Request) -> Response:
        try:
            token = await oauth.pocketid.authorize_access_token(request)
            claims = dict(token.get("userinfo") or {})
            if "groups" not in claims:  # some providers only put groups in userinfo
                claims.update(await oauth.pocketid.userinfo(token=token))
        except (OAuthError, ValueError) as err:
            log.warning("OIDC login failed: %s", err)
            return render(request, "error.html", status=400, message=f"Login failed: {err}")
        groups = claims.get("groups") or []
        if settings.oidc_allowed_group and settings.oidc_allowed_group not in groups:
            log.warning("OIDC login refused for %s: not in group", claims.get("sub"))
            return render(
                request,
                "error.html",
                status=403,
                message=f"Your account is not in the '{settings.oidc_allowed_group}' group. "
                "Ask the Pocket ID admin to add you.",
            )
        next_url = _safe_next(request.session.get("next"))
        request.session.clear()  # new session after login (no fixation)
        request.session["user"] = {
            "sub": claims.get("sub"),
            "name": claims.get("name") or claims.get("preferred_username") or claims.get("email"),
            "email": claims.get("email"),
            "groups": list(groups),
            "exp": time.time() + settings.web_session_hours * 3600,
        }
        log.info("web login: %s", claims.get("preferred_username") or claims.get("sub"))
        return RedirectResponse(next_url, 303)

    @router.post("/logout", dependencies=[CSRF])
    async def logout(request: Request) -> Response:
        request.session.clear()
        return render(request, "logged_out.html")

    # ----------------------------------------------------------------- pages

    @router.get("/", response_class=HTMLResponse)
    @friendly
    async def dashboard(request: Request, user: User, service: Service) -> Response:
        people = []
        for name, fetched in (await service.all_accounts()).items():
            entry: dict[str, Any] = {"name": name, "display_name": service.display_name(name)}
            if isinstance(fetched, VoebbError):
                entry["error"] = f"{type(fetched).__name__}: {fetched}"
            else:
                account = fetched.data
                valid = account.summary.card_valid_until
                entry.update(
                    as_of=fetched.describe(),
                    stale=fetched.source == "stale",
                    summary=account.summary,
                    loans=account.loans,
                    card_expired=bool(valid and valid < date.today()),
                    card_expires_soon=bool(
                        valid and 0 <= (valid - date.today()).days <= CARD_WARN_DAYS
                    ),
                )
            people.append(entry)
        covers: dict[str, str] = {}
        if service.settings.covers_enabled and (cover_service := _covers(request)):
            loans = [loan for p in people for loan in p.get("loans", [])]
            covers = await cover_service.isbns_for(loans)
            if len(covers) < len([loan for loan in loans if loan.barcode]):
                cover_service.kick(loans)  # metadata only, never VÖBB; shows on next load
        return render(request, "dashboard.html", people=people, covers=covers)

    @router.get("/cover/{isbn}")
    async def cover(request: Request, user: User, isbn: str) -> Response:
        found = await cover_service.image(isbn) if (cover_service := _covers(request)) else None
        if found is None:
            return Response(PLACEHOLDER, media_type="image/svg+xml", headers=NO_COVER_CACHE)
        data, content_type = found
        return Response(data, media_type=content_type, headers=COVER_CACHE)

    @router.post("/refresh", dependencies=[CSRF])
    @friendly
    async def refresh(
        request: Request, user: User, service: Service, account: Annotated[str, Form()]
    ) -> Response:
        fetched = await service.account(account, refresh=True)
        flash(request, f"{service.display_name(service.resolve(account))}: {fetched.describe()}")
        return RedirectResponse("/web/", 303)

    @router.post("/renew/check", dependencies=[CSRF])
    @friendly
    async def renew_check(
        request: Request, user: User, service: Service, account: Annotated[str, Form()]
    ) -> Response:
        name = service.resolve(account)
        results = await service.renew(None, name, dry_run=True)
        return render(
            request,
            "renew.html",
            account=name,
            display_name=service.display_name(name),
            results=results,
            allowed=service.settings.allow_renew_for(name),
        )

    @router.post("/renew", dependencies=[CSRF])
    @friendly
    async def renew(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        barcodes: Annotated[list[str], Form()] = [],  # noqa: B006
    ) -> Response:
        name = service.resolve(account)
        if not barcodes:
            flash(request, "Nothing selected - no loans were renewed.", "warn")
            return RedirectResponse("/web/", 303)
        results = await service.renew(barcodes, name, dry_run=False)
        ok = sum(r.success for r in results)
        log.info("web renew by %s for %s: %d/%d", user.get("sub"), name, ok, len(results))
        flash(
            request,
            f"{service.display_name(name)}: {ok} of {len(results)} renewed.",
            "ok" if ok == len(results) else "warn",
        )
        return RedirectResponse("/web/", 303)

    @router.get("/search", response_class=HTMLResponse)
    @friendly
    async def search(
        request: Request,
        user: User,
        service: Service,
        q: str = "",
        format: str = "",
    ) -> Response:
        results = None
        as_of = None
        if len(q.strip()) >= 2:
            fmts = (
                [Format[format.upper()]] if format and format.upper() in Format.__members__ else []
            )
            fetched = await service.search(q, fmts, limit=30)
            results, as_of = fetched.data, fetched.describe()
        return render(
            request,
            "search.html",
            q=q,
            format=format,
            formats=[f.name.lower() for f in Format],
            results=results,
            as_of=as_of,
        )

    @router.get("/item/{item_id}", response_class=HTMLResponse)
    @friendly
    async def item(
        request: Request,
        user: User,
        service: Service,
        item_id: str,
        account: Annotated[str, Query()] = "",
    ) -> Response:
        name = service.resolve(account)
        fetched, options = await service.pickup_plan(item_id, name)
        return render(
            request,
            "item.html",
            item=fetched.data,
            as_of=fetched.describe(),
            account=name,
            options=options,
            branches=service.settings.branches_for(name),
        )

    # ------------------------------------------------------ discover (metadata)

    @router.get("/discover", response_class=HTMLResponse)
    @friendly
    async def discover(
        request: Request,
        user: User,
        service: Service,
        q: str = "",
        author: str = "",
        subject: str = "",
        similar: str = "",
    ) -> Response:
        """Book search in DNB / Open Library - costs no VÖBB requests."""
        q, author, subject, similar = (
            " ".join(v.split())[:200] for v in (q, author, subject, similar)
        )
        discovery = _discovery(request)
        results = None
        if similar:
            results = [
                d.book
                for d in await discovery.discover(
                    similar_to_isbn=similar, limit=12, check_voebb=False
                )
            ]
        elif q or author or subject:
            results = await discovery.search_books(
                query=q, author=author, subject=subject, limit=20
            )
        followed = [
            (n, service.display_name(n), await discovery.followed(n)) for n in service.account_names
        ]
        return render(
            request,
            "discover.html",
            q=q,
            author=author,
            subject=subject,
            similar=similar,
            results=results,
            followed=followed,
        )

    @router.get("/book", response_class=HTMLResponse)
    @friendly
    async def book(
        request: Request,
        user: User,
        isbn: str = "",
        title: str = "",
        author: str = "",
        refresh: bool = False,
    ) -> Response:
        """One book: metadata + whether VÖBB has it (one catalogue search, cached)."""
        if not (isbn or title):
            raise ValueError("Give an ISBN or a title.")
        found = await _discovery(request).find_in_voebb(
            isbn=isbn, title=title[:200], author=author[:200], refresh=refresh
        )
        if found is None:
            raise ValueError("No such book found.")
        return render(request, "book.html", book=found.book, voebb=found.voebb)

    @router.post("/authors", dependencies=[CSRF])
    @friendly
    async def author_follow(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        name: Annotated[str, Form()],
    ) -> Response:
        name = " ".join(name.split())[:120]
        if not name:
            raise ValueError("Give an author's name.")
        account = service.resolve(account)
        await _discovery(request).follow(name, account)
        flash(
            request,
            f"{service.display_name(account)} now follows {name}: new titles are announced weekly.",
            "ok",
        )
        return RedirectResponse("/web/discover", 303)

    @router.post("/authors/remove", dependencies=[CSRF])
    @friendly
    async def author_unfollow(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        name: Annotated[str, Form()],
    ) -> Response:
        account = service.resolve(account)
        await _discovery(request).unfollow(name, account)
        flash(request, f"{service.display_name(account)} no longer follows {name}.")
        return RedirectResponse("/web/discover", 303)

    @router.get("/wishlist", response_class=HTMLResponse)
    @friendly
    async def wishlist(request: Request, user: User, service: Service) -> Response:
        entries = await service.wishlist("all")
        by_person = [
            (n, service.display_name(n), [e for e in entries if e.account == n])
            for n in service.account_names
        ]
        return render(request, "wishlist.html", by_person=by_person)

    @router.post("/wishlist", dependencies=[CSRF])
    @friendly
    async def wishlist_add(
        request: Request,
        user: User,
        service: Service,
        item_id: Annotated[str, Form()],
        account: Annotated[str, Form()],
        title: Annotated[str, Form()] = "",
        author: Annotated[str, Form()] = "",
    ) -> Response:
        name = service.resolve(account)
        await service.wishlist_add(item_id, name, title=title, author=author)
        flash(request, f"Watching '{title or item_id}' for {service.display_name(name)}.", "ok")
        return RedirectResponse(f"/web/item/{quote(item_id)}?account={quote(name)}", 303)

    @router.post("/wishlist/remove", dependencies=[CSRF])
    @friendly
    async def wishlist_remove(
        request: Request,
        user: User,
        service: Service,
        item_id: Annotated[str, Form()],
        account: Annotated[str, Form()],
    ) -> Response:
        await service.wishlist_remove(item_id, account)
        return RedirectResponse("/web/wishlist", 303)

    @router.get("/status", response_class=HTMLResponse)
    @friendly
    async def status(request: Request, user: User, service: Service) -> Response:
        return render(request, "status.html", status=await service.status())

    return router


def install_web(app: FastAPI, settings: Settings, oauth: OAuth | None = None) -> None:
    """Mount the web app (only called when OIDC is configured). Tests pass ``oauth``."""
    oauth = oauth or make_oauth(settings)
    app.state.oauth = oauth
    app.include_router(build_router(settings, oauth))

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, err: LoginRequired) -> Response:
        return RedirectResponse(f"/web/login?next={quote(_safe_next(err.next_url))}", 303)

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.web_session_secret.get_secret_value(),
        session_cookie="voebb_web",
        max_age=settings.web_session_hours * 3600,
        path="/web",
        same_site="lax",
        https_only=settings.web_public_url.startswith("https://"),
    )
