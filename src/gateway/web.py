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
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import zlib
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode, urlsplit

from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import pass_context
from jinja2_fragments.fastapi import Jinja2Blocks
from markupsafe import Markup
from starlette.middleware.sessions import SessionMiddleware

from books import ProviderError
from books.models import nfc
from voebb import (
    BACKGROUND,
    BudgetExhausted,
    CircuitOpen,
    Format,
    NetworkError,
    TrafficLimited,
    VoebbError,
)
from voebb.client import PAGE_SIZE
from voebb.parsers import split_platform
from voebb.throttle import today_berlin

from . import hours
from .config import Settings, is_lan_ip
from .covers import ISBN13, CoverService
from .covers import _sniff as sniff_image
from .directory import branch_status, week_on
from .discovery import DiscoveryService, is_print
from .games import GamesService, copy_view, group_titles, in_scope, match_scopes, platform_label
from .i18n import CURRENT, LANGUAGES, negotiate, ngettext, translate_generated
from .i18n import gettext as _
from .jobs import Job, JobRunner
from .pickup import BranchSplit, is_magazin, is_preferred, split_available
from .places import (
    Places,
    is_site,
    needs_service,
    same_site,
    short_name,
    site_key,
    site_of,
)
from .readlog import ReadLog, borrowed_before, check_read_on, mark_key
from .series import SERIES_MEDIA, first_author, parse_series_title, sub_series_key
from .service import ACCOUNT, ITEM, ActionNotAllowed, VoebbService
from .store import WishlistEntry, pending_key
from .version import build_info

log = logging.getLogger(__name__)


def stamp_tilt(seed: object) -> str:
    """A rubber stamp's rotation, -4.5..+4.5 degrees, stable per item (docs/DESIGN.pen style guide)."""
    n = zlib.crc32(str(seed).encode())
    return f"{(n % 91) / 10 - 4.5:.1f}deg"


TEMPLATES = Jinja2Blocks(directory=Path(__file__).parent / "templates")


def _berlin_time(value: float | datetime | None, fmt: str) -> str:
    """A timestamp or a datetime as Berlin time ('' when unknown). Never the server's own
    zone: the container runs on UTC. The throttle reports datetimes, the store timestamps."""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        when = value if value.tzinfo else value.replace(tzinfo=hours.BERLIN)
        return when.astimezone(hours.BERLIN).strftime(fmt)
    return datetime.fromtimestamp(value, hours.BERLIN).strftime(fmt)


TEMPLATES.env.filters["when"] = lambda value: _berlin_time(value, "%d.%m. %H:%M")
TEMPLATES.env.filters["when_full"] = lambda value: _berlin_time(value, "%d.%m.%Y %H:%M")
TEMPLATES.env.filters["branch_short"] = short_name
STATIC = Path(__file__).parent / "static"
TEMPLATES.env.filters["datestamp"] = lambda ts: _berlin_time(ts or None, "%d.%m.%Y")
TEMPLATES.env.filters["ddmm"] = lambda d: d.strftime("%d.%m.") if d else ""
TEMPLATES.env.filters["ddts"] = lambda ts: _berlin_time(ts or None, "%d.%m.")
TEMPLATES.env.filters["tx"] = translate_generated  # English text from service/pickup planner
TEMPLATES.env.globals.update(
    _=_,
    ngettext=ngettext,
    languages=LANGUAGES,
    span_text=hours.span_text,
    service_differs=hours.service_differs,
    # a game's console from its title ('Pikmin 4 : [Nintendo Switch]' -> 'Nintendo Switch')
    platform_of=lambda title: (
        platform_label(code) if (code := split_platform(title or "")[1]) else ""
    ),
)


def km_text(km: float | None) -> str:
    """'850 m' / '3.4 km' / '12 km', decimal comma in German and Slovak."""
    if km is None:
        return ""
    text = f"{km * 1000:.0f} m" if km < 1 else f"{km:.1f} km" if km < 10 else f"{km:.0f} km"
    return text.replace(".", ",") if CURRENT.get() in ("de", "sk") else text


@pass_context
def _branch(context: Any, name: str, account: str | None = None) -> Markup:
    """Branch as shown everywhere: ★ if it is one of the person's preferred branches, short
    name, distance; full name on hover. ``account`` defaults to the "Wishlist for" person."""
    if not name:
        return Markup("")
    preferred = context["preferred_for"](account or context.get("who", ""))
    km = context.get("km")
    favourite = is_preferred(name, preferred)
    distance = km(name) if km and not favourite else None  # ★ says enough for your own
    return Markup('<span class="bname" title="{full}">{star}{short}{dist}</span>').format(
        full=name,
        star=Markup('<span class="fav" aria-label="favourite">★</span> ') if favourite else "",
        short=short_name(name),
        dist=Markup(' <span class="km">· {}</span>').format(km_text(distance))
        if distance is not None
        else "",
    )


def money(euros: float) -> str:
    """'1.00 €' / '1,00 €'."""
    text = f"{euros:.2f} €"
    return text.replace(".", ",") if CURRENT.get() in ("de", "sk") else text


def _month_names() -> list[str]:
    return [
        _("Jan"), _("Feb"), _("Mar"), _("Apr"), _("May"), _("Jun"),
        _("Jul"), _("Aug"), _("Sep"), _("Oct"), _("Nov"), _("Dec"),
    ]  # fmt: skip


def read_on_text(value: str) -> str:
    """A read mark's date by its precision: '12 Mar 2026' / 'Mar 2026' / '2026' (localised)."""
    parts = (value or "").split("-")
    try:
        if len(parts) == 3:
            return _(
                "{day} {month} {year}",
                day=int(parts[2]),
                month=_month_names()[int(parts[1]) - 1],
                year=parts[0],
            )
        if len(parts) == 2:
            return _("{month} {year}", month=_month_names()[int(parts[1]) - 1], year=parts[0])
    except (ValueError, IndexError):
        return value
    return parts[0]


DE_DATE = re.compile(r"(?:(\d{1,2})\.\s*)?(\d{1,2})\.\s*(\d{4})")


def parse_read_on(text: str) -> str:
    """What people type into the read date field -> YYYY-MM-DD / YYYY-MM / YYYY.
    ISO as is; '12.3.2026' and '3.2026' (German order) too. Validated like the MCP tools
    (no future dates); ValueError with a translated message."""
    text = text.strip()
    if match := DE_DATE.fullmatch(text):
        day, month, year = match.groups()
        text = f"{year}-{int(month):02d}" + (f"-{int(day):02d}" if day else "")
    try:
        return check_read_on(text)
    except ValueError as err:
        if "future" in str(err):
            raise ValueError(_("{date} is in the future.", date=text)) from err
        raise ValueError(
            _("'{date}' is not a date: use YYYY-MM-DD, YYYY-MM or YYYY.", date=text)
        ) from err


def _read_sort(marks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Newest read first (a month or year counts as its start, so it follows the days in
    it), then the undated ones, last marked first."""
    marks = sorted(marks, key=lambda m: m.get("marked_at") or 0, reverse=True)
    return sorted(marks, key=lambda m: m.get("read_on") or "", reverse=True)


TEMPLATES.env.filters["read_on"] = read_on_text
TEMPLATES.env.filters["km"] = km_text
TEMPLATES.env.filters["tilt"] = stamp_tilt
# cloth colours for books without a cover (.jacket in css/app.css): the same title, the same colour
JACKETS = ("#3d5a80", "#7a4b94", "#2f6f5e", "#9a4a2f", "#5b544a", "#2e5e8c", "#8a3b55")
TEMPLATES.env.filters["jacket"] = lambda text: JACKETS[
    zlib.crc32(nfc(text or "").casefold().encode()) % len(JACKETS)
]


def _asset_version() -> str:
    """Cache key for /web/static, which the service worker serves cache-first."""
    digest = hashlib.sha256()
    for path in sorted(STATIC.rglob("*")):
        if path.is_file():
            info = path.stat()
            digest.update(f"{path.relative_to(STATIC)}:{info.st_size}:{info.st_mtime_ns}".encode())
    return digest.hexdigest()[:10]


TEMPLATES.env.globals["asset_v"] = _asset_version()
TEMPLATES.env.filters["money"] = money
# a game's console ("Nintendo Switch") from its title, "" for anything else (cover badges)
TEMPLATES.env.globals["platform_of"] = lambda title: platform_label(split_platform(title or "")[1])
TEMPLATES.env.filters["branch"] = _branch
# series: "Woodwalkers. - [Band 5]. Feindliche Spuren" -> series, number, own title (or None)
TEMPLATES.env.globals["series_part"] = parse_series_title
TEMPLATES.env.globals["is_series_record"] = lambda media: bool(SERIES_MEDIA.search(media or ""))
TEMPLATES.env.filters["first_author"] = first_author
LANG_COOKIE = "voebb_lang"
CARD_WARN_DAYS = 30
LOAN_VIEWS = ("list", "cards")
LOAN_DUE = ("overdue", "week", "bag")
RENEW_RESULT_TTL = 3600  # the renew result page stays this long  # Loans quick filters
WEEK_DAYS = 7  # "due this week": within this many days


def _due_group(loan: Any) -> str:
    """Loans list sections: overdue / week (due within WEEK_DAYS) / later."""
    d = loan.days_left
    return "later" if d is None or d > WEEK_DAYS else "overdue" if d < 0 else "week"


def _text_key(text: str) -> tuple[bool, str]:
    folded = nfc(text).casefold().strip()
    return (not folded or len(folded) < 2, folded)  # empty / placeholder ("X") last


def _shelf_key(mark: str) -> tuple:
    """Natural order of shelf marks: "1.2 LANG" < "1.10 ABC" < "Mus 400 VIOL"; empty last."""
    parts = re.findall(r"\d+|[^\d\s.]+", nfc(mark or "").casefold())
    return (not parts, [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts])


LOAN_SORTS: dict[str, Callable[[tuple[dict, Any]], Any]] = {
    "due": lambda r: (r[1].due_date or date.max, _text_key(r[1].title)),
    "title": lambda r: (_text_key(r[1].title), r[1].due_date or date.max),
    "author": lambda r: (_text_key(r[1].author), _text_key(r[1].title)),
}

PICKUP_CHECKS = 15  # titles per "Check now" (~2 VÖBB requests each)


def _ago(ts: float) -> str:
    minutes = max(0, int((time.time() - ts) // 60))
    if minutes < 60:
        return ngettext("{n} minute ago", "{n} minutes ago", minutes)
    if minutes < 48 * 60:
        return ngettext("{n} hour ago", "{n} hours ago", minutes // 60)
    return ngettext("{n} day ago", "{n} days ago", minutes // 1440)


TRIP_SORTS: dict[str, Callable[[tuple[dict, Any]], Any]] = {
    "shelf": lambda r: (_shelf_key(r[1].shelf_mark), _text_key(r[1].title)),
    "title": LOAN_SORTS["title"],
    "author": LOAN_SORTS["author"],
    "due": LOAN_SORTS["due"],
    "card": lambda r: (r[0].get("display_name", ""), _shelf_key(r[1].shelf_mark)),
}
BOOK_ITEM_CHECKS = 2
TRIP_TTL = (
    3 * 86400
)  # a packed bag is remembered this long  # book page: item pages opened to see which branches have it
# Discover's language filter: ISO 639-2 code -> name in that language (no translation needed)
BOOK_LANGUAGES = {
    "ger": "Deutsch", "eng": "English", "slo": "Slovenčina", "cze": "Čeština",
    "pol": "Polski", "fre": "Français", "spa": "Español", "ita": "Italiano",
    "tur": "Türkçe", "ukr": "Українська", "rus": "Русский", "ara": "العربية",
}  # fmt: skip  # warn when a library card expires within this many days


class LoginRequired(Exception):
    def __init__(self, next_url: str) -> None:
        self.next_url = next_url


def _service(request: Request) -> VoebbService:
    return request.app.state.service


def _discovery(request: Request) -> DiscoveryService:
    return request.app.state.discovery


def _places(request: Request) -> Places:
    places = getattr(request.app.state, "places", None)
    if places is None:  # apps built without one (tests): no home, no distances
        places = request.app.state.places = Places(
            _service(request).settings, _service(request).store, branches={}
        )
    return places


def _games(request: Request) -> GamesService:
    games = getattr(request.app.state, "games", None)
    if games is None:  # apps built without create_app's wiring (tests)
        games = request.app.state.games = GamesService(_service(request))
    return games


def _covers(request: Request) -> CoverService | None:
    return getattr(request.app.state, "covers", None)


async def _game_covers(request: Request, rows: list[dict[str, Any]]) -> None:
    """Fill ``cover`` (``igdb-<id>``) of rows whose ``game`` (title, platform code) has a
    known IGDB cover. No network: unknown games are looked up in the background, capped
    per page view (docs/COVERS.md)."""
    cover_service = _covers(request)
    if not (cover_service and cover_service.games_enabled):
        return
    # a game record's "ISBN" is usually its EAN, which no book cover source knows
    wanted = [r for r in rows if r.get("game") and not ISBN13.match(r.get("cover") or "")]
    if not wanted:
        return
    keys = await cover_service.game_keys(r["game"] for r in wanted)
    for row in wanted:
        if row["game"] in keys:
            row["cover"] = keys[row["game"]]


COVER_CACHE = {"Cache-Control": "private, max-age=2592000, immutable"}
NO_COVER_CACHE = {"Cache-Control": "private, max-age=3600"}
PLACEHOLDER = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 60">'
    b'<rect width="40" height="60" rx="3" fill="#98a2b3" opacity=".25"/>'
    b'<path d="M12 18h16M12 24h16M12 30h10" stroke="#98a2b3" stroke-width="2"/></svg>'
)


PROXY_MARKERS = ("cf-connecting-ip", "cf-ray", "true-client-ip", "forwarded")


def lan_request(request: Request, settings: Settings) -> bool:
    """May this request skip the login (VOEBB_WEB_NO_LOGIN)? Only if it is addressed to the
    LAN URL (or localhost), comes from a private/loopback address and did not pass a public
    proxy - the same container also answers on the Cloudflare tunnel hostname."""
    if not settings.web_no_login:
        return False
    host = (request.url.hostname or "").lower()
    lan_host = (urlsplit(settings.web_public_url).hostname or "").lower()
    if host not in {lan_host, "localhost", "127.0.0.1", "::1"}:
        return False
    if host in {h.lower() for h in settings.public_hosts}:
        return False
    if any(marker in request.headers for marker in PROXY_MARKERS):
        return False
    addresses = [request.client.host if request.client else ""]
    for header in ("x-forwarded-for", "x-real-ip"):
        addresses += [a.strip() for a in request.headers.get(header, "").split(",") if a.strip()]
    return all(is_lan_ip(address) for address in addresses)


def viewer(request: Request) -> dict[str, Any] | None:
    """The person using the page: logged in via OIDC, or the anonymous LAN household."""
    user = request.session.get("user")
    if user and user.get("exp", 0) >= time.time():
        return user
    settings: Settings = request.app.state.service.settings
    if lan_request(request, settings):
        return {"sub": "", "name": _("Home network"), "anonymous": True, "groups": []}
    return None


def current_user(request: Request) -> dict[str, Any]:
    """The logged-in household member, the LAN household (no-login mode), or
    LoginRequired (-> redirect to /web/login)."""
    settings: Settings = request.app.state.service.settings
    user = viewer(request)
    if user and user.get("anonymous"):
        return user
    if not user:
        request.session.pop("user", None)
        if not settings.oidc_enabled:
            raise HTTPException(403, _("This page is only available on the home network."))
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
        raise HTTPException(403, _("invalid form token - reload the page and try again"))


CSRF = Depends(check_csrf)


def _safe_next(url: str | None) -> str:
    """Only local /web paths - never an open redirect."""
    if not url or not url.startswith("/web") or url.startswith("//") or urlsplit(url).netloc:
        return "/web/"
    return url


def request_language(request: Request) -> str:
    """Language switcher cookie first, else the browser's Accept-Language."""
    chosen = request.cookies.get(LANG_COOKIE, "")
    if chosen in LANGUAGES:
        return chosen
    return negotiate(request.headers.get("accept-language", ""))


async def use_language(request: Request) -> None:
    """Router dependency: flash messages and errors are translated at creation time."""
    CURRENT.set(request_language(request))


def render(
    request: Request, template: str, status: int = 200, *, block: str | None = None, **context: Any
) -> HTMLResponse:
    """Render a page; ``block`` renders only that {% block %} (htmx partial updates)."""
    service = _service(request)
    lang = request_language(request)
    CURRENT.set(lang)
    csrf = context.pop("csrf") if "csrf" in context else _csrf_token(request)
    flash_message = (
        context.pop("flash") if "flash" in context else request.session.pop("flash", None)
    )
    # Uvicorn's dev reloader watches Python files, so CSS edits can outlive the startup key.
    if request.url.hostname in {"localhost", "127.0.0.1", "::1"}:
        context["asset_v"] = _asset_version()
    return TEMPLATES.TemplateResponse(
        request,
        template,
        {
            "user": viewer(request),
            "csrf": csrf,
            "people": [(r.id, r.name) for r in service.readers],
            # Loans / Trip: a card's ✓ Read is for its only reader, else the "For" person
            "card_reader": lambda card: (
                readers[0]
                if len(readers := service.card_readers(card)) == 1
                else _who(request, service)
            ),
            # a card's branches (loans), else the reader's (the "For" person)
            "preferred_for": lambda name: (
                service.settings.branches_for(name)
                if name in service.settings.account_configs
                else service.reader_branches(name)
            ),
            "flash": flash_message,
            "build": build_info(),
            "today": today_berlin(),
            "lang": lang,
            "who": _who(request, service),
            "km": _places(request).km,
            "display_name": service.display_name,
            "is_fav": lambda name: is_preferred(
                name, service.reader_branches(_who(request, service))
            ),
            "short": short_name,
            "split": lambda branches, preferred: split_available(
                branches, preferred, _places(request).km
            ),
            "here": request.url.path + (f"?{request.url.query}" if request.url.query else ""),
            "traffic": service.throttle.stats(),
            **context,
        },
        status_code=status,
        **({"block_name": block} if block else {}),
    )


async def _readlog(service: VoebbService) -> ReadLog:
    """Loan history + read marks of everyone (no VÖBB request)."""
    return ReadLog(await _history(service), await service.store.read_marks())


async def _history(service: VoebbService) -> list[dict[str, Any]]:
    """Everyone's loan history (no VÖBB request). Rows from before v5 get their ISBN /
    record id from the cover cache once."""
    store = service.store
    history = await store.history_all()
    for row in history:
        if not (row.get("isbn") or row.get("item_id")) and (
            cached := await store.cache_get(f"cover:{row['key']}")
        ):
            isbn, item_id = cached.value.get("isbn", ""), cached.value.get("item_id", "")
            if isbn or item_id:
                await store.history_link(row["key"], isbn, item_id)
                row["isbn"], row["item_id"] = isbn, item_id
    return history


async def _mark_read(service: VoebbService, reader: str, marked_by: str = "", **book: str) -> int:
    book = {k: v.strip()[:300] for k, v in book.items()}
    key = mark_key(**book)
    return int(await service.store.read_mark(reader, key, marked_by=marked_by, **book))


BULK_DISCOVER_MAX = 20  # each placeholder costs one background catalogue search


def _volume_no(text: str) -> int | None:
    """A volume number from a form ("5"); None when empty or not a plausible number."""
    text = (text or "").strip()
    return int(text) if text.isdigit() and 0 < int(text) < 1000 else None


async def _resolve_in_turn(discovery: DiscoveryService, entries: list[Any]) -> None:
    """Bulk add from Discover: look the placeholders up one after the other, not at once."""
    for entry in entries:
        await _resolve_soon(discovery, entry)


async def _resolve_soon(discovery: DiscoveryService, entry: Any) -> None:
    BACKGROUND.set(True)  # counts against the background share like the poller
    try:
        await discovery.resolve_wishlist(entry)
    except TrafficLimited as err:
        log.info("wishlist lookup postponed: %s", err)
    except Exception:
        log.exception("wishlist lookup failed")


def _who(request: Request, service: VoebbService) -> str:
    """The reader the ♡ / ✓ buttons act for: picked in the "For" picker, else the logged-in
    person's own reader, else the default one (docs/READERS.md). Everyone may act for
    everyone."""
    chosen = request.session.get("who", "")
    if chosen in service.readers_by_id:
        return chosen
    user = request.session.get("user") or {}
    return service.reader_for_sub(user.get("sub")) or service.resolve_reader("")


def _me(request: Request) -> str:
    """Who did it, for 'marked by' (the login's name; the LAN household has none)."""
    user = viewer(request) or {}
    return "" if user.get("anonymous") else str(user.get("name") or "")


async def _cached_splits(
    service: VoebbService, results: list[Any], who: str, km: Any = None
) -> dict[str, Any]:
    """item_id -> BranchSplit for results whose item page is cached (no VÖBB request)."""
    preferred = service.reader_branches(who)
    splits = {}
    for result in results:
        if (
            result.item_id
            and result.available
            and (item := await service.peek_item(result.item_id))
        ):
            splits[result.item_id] = split_available(item.available_branches, preferred, km)
    return splits


def _page_of(position: int) -> int:
    """Result page (22 hits each) a hit's list position falls on."""
    return (max(position, 1) - 1) // PAGE_SIZE + 1


async def _shelf_search(
    request: Request,
    service: VoebbService,
    who: str,
    query: str,
    formats: list[Format],
    pages: int,
) -> dict[str, Any]:
    """Search: "On the shelf at my libraries". The unscoped result list only says
    "available somewhere", so the same search runs scoped to each preferred branch (at most
    ``search_shelf_branches``): a scoped list's availability refers to that branch
    (docs/GAMES.md), so no item page is needed. Hits without availability in the list
    (eMedia: "siehe Vollanzeige") count only if a cached item page shows a copy there.

    Returns hits (in page order, then list position), item_id -> BranchSplit (the
    libraries it is on the shelf at), the scopes checked/skipped, the number of hits left
    unchecked and whether any scope has more pages."""
    preferred = service.reader_branches(who)
    wanted = match_scopes(preferred, await _games(request).scopes())  # 0-1 requests, 30 days
    cap = max(1, service.settings.search_shelf_branches)
    checked, skipped = wanted[:cap], wanted[cap:]
    if not checked:
        raise ValueError(
            _(
                "None of your libraries matches a VÖBB library to search in: {branches}",
                branches=", ".join(preferred),
            )
        )
    lists = await service.search_in(query, formats, checked, pages=pages)
    found: dict[str, dict[str, Any]] = {}
    unknown: set[str] = set()
    for scope, fetched in lists.items():
        for hit in fetched.data:
            key = hit.item_id or f"{scope}#{hit.position}"
            on_shelf = hit.available
            if on_shelf is None and hit.item_id and (item := await service.peek_item(hit.item_id)):
                on_shelf = any(in_scope(b, scope) for b in item.available_branches)
            if not on_shelf:
                if on_shelf is None:
                    unknown.add(key)
                continue
            entry = found.setdefault(key, {"hit": hit, "page": _page_of(hit.position), "at": []})
            entry["page"] = min(entry["page"], _page_of(hit.position))
            entry["at"].append(scope)
    hits = sorted(found.values(), key=lambda e: (e["page"], e["hit"].position))
    full = PAGE_SIZE * service._search_pages(pages)
    return {
        "results": [e["hit"] for e in hits],
        "pages_of": [e["page"] for e in hits],
        "splits": {
            e["hit"].item_id: BranchSplit(tuple(e["at"]), (), True)
            for e in hits
            if e["hit"].item_id
        },
        "checked": checked,
        "skipped": skipped,
        "unknown": len(unknown - found.keys()),
        "scanned": sum(len(f.data) for f in lists.values()),
        "more": any(len(f.data) >= full for f in lists.values()),
        "as_of": min(lists.values(), key=lambda f: f.fetched_at).describe() if lists else None,
    }


async def _more_cost(
    service: VoebbService, query: str, formats: list[Format], pages: int, scopes: list[str]
) -> int:
    """Worst-case VÖBB requests of "Show more" (``pages`` + 1), as the service will check."""
    if not scopes:
        return await service.search_cost(query, formats, pages=pages + 1)
    near = [await service.search_cost(query, formats, scope=s, pages=pages + 1) for s in scopes]
    walk = [
        await service.search_cost(query, formats, scope=s, pages=pages + 1, walk=True)
        for s in scopes
    ]
    best = min(range(len(scopes)), key=lambda i: near[i] - walk[i])
    return sum(near[i] if i == best else walk[i] for i in range(len(scopes)))


MAIN_FORMATS = ("book", "e_book", "e_audio", "cd", "dvd", "console_game", "tabletop_game")


def _format_chips() -> list[tuple[str, str, str]]:
    """Search: the common formats as chips (Format name, label, icon); the rest in a menu."""
    labels = {
        "book": (_("Book"), "book"),
        "e_book": (_("eBook"), "ebook"),
        "e_audio": (_("eAudio"), "audio"),
        "cd": (_("CD"), "audio"),
        "dvd": (_("DVD"), "film"),
        "console_game": (_("Console game"), "console"),
        "tabletop_game": (_("Board game"), "game"),
    }
    return [(key, *labels[key]) for key in MAIN_FORMATS]


def _copy_rows(
    item: Any, preferred: list[str], places: Places, show_all: bool
) -> list[dict[str, Any]]:
    """Item page: one row per copy - the person's libraries first, then nearest first.
    Without ``show_all`` (and with preferred branches) only their libraries' copies."""
    now = datetime.now(hours.BERLIN)
    rows = []
    for copy in item.copies:
        mine = bool(preferred) and is_preferred(copy.branch, preferred)
        if preferred and not show_all and not mine:
            continue
        place = places.branch(copy.branch) or {}
        week, _staffed = _weeks(place, now)
        if copy.available and is_magazin(copy):
            kind, text = "magazin", _("in the Magazin")
        elif copy.available:
            kind, text = "ok", _("available")
        elif copy.due_date:
            kind, text = "lent", _("lent until {date}", date=copy.due_date.strftime("%d.%m."))
        else:
            kind, text = "off", copy.status or _("not available")
        rows.append(
            {
                "c": copy,
                "mine": mine,
                "km": places.km(copy.branch),
                "hours": _hours_status(branch_status(place, week, now), now.weekday())
                if week
                else "",
                "kind": kind,
                "text": text,
            }
        )
    rows.sort(key=lambda r: (not r["mine"], r["km"] is None, r["km"] or 0.0, r["c"].branch))
    return rows


def _series_marks(overview: Any, who: str, readlog: ReadLog, wished: list[Any]) -> dict:
    """Series page: per volume (by index) whether the reader read it / wished it, and the
    next volume for them (the first one neither read nor on loan)."""
    wished_ids = {e.item_id for e in wished}
    wished_titles = {e.title.casefold() for e in wished if e.title}
    read, wish = set(), set()
    nxt = None
    for i, volume in enumerate(overview.volumes if overview else []):
        book = volume.book
        hits = readlog.find(
            item_id=volume.item_id or "",
            isbn=book.isbn or "",
            title=book.title,
            author=book.authors[0] if book.authors else "",
        )
        if any(h.account == who and h.kind != "now" for h in hits):
            read.add(i)
        if (volume.item_id and volume.item_id in wished_ids) or book.title.casefold() in (
            wished_titles
        ):
            wish.add(i)
        if nxt is None and i not in read and volume.status != "on_loan":
            nxt = i
    return {"read": read, "wished": wish, "next": nxt}


def _wish_all(overview: Any, marks: dict) -> dict[str, Any]:
    """Series page, "Wish all unread": every volume the reader has not read, is not on loan
    and not wished yet, in reading order. Volumes without a VÖBB record are looked up in the
    background (one catalogue search each), so at most BULK_DISCOVER_MAX of those per click;
    the next click adds the next ones."""
    picks: list[str] = []
    left = 0
    lookups = 0
    for i, v in enumerate(overview.volumes if overview else []):
        if i in marks["read"] or i in marks["wished"] or v.status == "on_loan":
            continue
        if not v.item_id and lookups >= BULK_DISCOVER_MAX:
            left += 1
            continue
        lookups += not v.item_id
        pick = {
            "id": v.item_id,
            "isbn": v.book.isbn,
            "title": v.book.title,
            "author": v.book.authors[0] if v.book.authors else "",
            "series": v.series or overview.series,
            "no": v.number,
        }
        picks.append(json.dumps(pick, ensure_ascii=False))
    return {"picks": picks, "left": left}


async def _people(service: VoebbService) -> list[dict[str, Any]]:
    """Each card: loans + summary, or the error (Loans and Cards pages)."""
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
                as_of_short=_as_of(fetched.fetched_at.timestamp()).split(" (")[0],
                fetched_ts=fetched.fetched_at.timestamp(),
                stale=fetched.source == "stale",
                summary=account.summary,
                loans=account.loans,
                card_expired=bool(valid and valid < today_berlin()),
                card_expires_soon=bool(
                    valid and 0 <= (valid - today_berlin()).days <= CARD_WARN_DAYS
                ),
            )
        people.append(entry)
    return people


def _day_names() -> list[str]:
    return [_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")]


def _day_date(d: date) -> str:
    """'Sat 13.12.'"""
    return f"{_day_names()[d.weekday()]} {d:%d.%m.}"


def _hours_status(state: hours.Status | None, weekday: int) -> str:
    """'Open until 19:00' / 'Closed, opens Tue 10:00' (plain text, for the map)."""
    if state is None:
        return _("hours unknown")
    if state.open_now and state.until:
        return _("Open") + " " + _("until {time}", time=f"{state.until:%H:%M}")
    if state.next_time is not None and state.next_day is not None:
        when = f"{state.next_time:%H:%M}"
        if state.next_day != weekday:
            when = f"{_day_names()[state.next_day]} {when}"
        return _("Closed") + ", " + _("opens {when}", when=when)
    return _("Closed")


def _status_view(settings: Settings, service: VoebbService, gateway: dict) -> dict[str, Any]:
    """The Status page's numbers, all from the real throttle and settings: headline stamp,
    14 days of requests (gaps = 0), circuit breaker, and the background jobs that exist."""
    throttle = service.throttle
    stats = throttle.stats()
    canary = gateway.get("canary")
    if stats.circuit_open:
        headline = (_("Paused"), "bad")
    elif stats.remaining <= 0:
        headline = (_("Budget used up"), "bad")
    elif stats.remaining < stats.budget * 0.15:
        headline = (_("Budget low"), "warn")
    elif canary and not canary.get("ok") and not canary.get("skipped"):
        headline = (_("Check failed"), "warn")
    else:
        headline = (_("All good"), "ok")
    past = {d: (u, b) for d, u, b in stats.history}
    today = date.fromisoformat(stats.day) if stats.day else today_berlin()
    days = []
    for back in range(13, -1, -1):
        day = date.fromordinal(today.toordinal() - back)
        used, bg = (
            (stats.used, stats.background_used) if back == 0 else past.get(day.isoformat(), (0, 0))
        )
        days.append(
            {
                "label": _("today") if back == 0 else f"{day.day}.",
                "date": day.strftime("%d.%m."),
                "requests": used,
                "background": bg,
                "fg_pct": round(100 * (used - bg) / stats.budget, 1) if stats.budget else 0,
                "bg_pct": round(100 * bg / stats.budget, 1) if stats.budget else 0,
            }
        )
    bg_tone = "warn" if stats.background_used >= stats.background_limit else "ok"
    if stats.circuit_open:
        bg_tone = "warn"
    jobs: list[dict[str, str]] = []
    if settings.poller_enabled:
        if settings.has_credentials:
            ages = [a for a in gateway.get("accounts", {}).values() if a is not None]
            jobs.append(
                {
                    "name": _("Loans & account"),
                    "when": _(
                        "daily at {times}",
                        times=", ".join(f"{t:%H:%M}" for t in settings.account_poll_times),
                    ),
                    "last": _("{n} min ago", n=min(ages)) if ages else "",
                    "tone": bg_tone,
                }
            )
        jobs.append(
            {
                "name": _("Wishlist check"),
                "when": _(
                    "one title every {n} min, in opening hours",
                    n=settings.wishlist_interval_minutes,
                ),
                "last": "",
                "tone": bg_tone,
            }
        )
        if settings.new_releases_enabled:
            jobs.append(
                {
                    "name": _("Followed authors"),
                    "when": _(
                        "weekly · {day} {time}",
                        day=_day_names()[settings.new_releases_weekday % 7],
                        time=f"{settings.new_releases_time:%H:%M}",
                    ),
                    "last": "",
                    "tone": bg_tone,
                }
            )
        if settings.games_enabled:
            jobs.append(
                {
                    "name": _("Games index"),
                    "when": _(
                        "one library every {n} min, each weekly",
                        n=settings.game_scan_interval_minutes,
                    ),
                    "last": "",
                    "tone": bg_tone,
                }
            )
        jobs.append(
            {
                "name": _("Library directory"),
                "when": _("weekly · opening hours and notices"),
                "last": "",
                "tone": bg_tone,
            }
        )
        if settings.canary_enabled:
            tone = "muted" if not canary else "ok" if canary.get("ok") else "warn"
            if canary and not canary.get("ok") and not canary.get("skipped"):
                tone = "bad"
            jobs.append(
                {
                    "name": _("Daily page check"),
                    "when": _("daily · {time}", time=f"{settings.canary_time:%H:%M}"),
                    "last": "",
                    "tone": tone,
                }
            )
    return {
        "headline": headline,
        "stats": stats,
        "interactive": stats.used - stats.background_used,
        "days": days,
        "jobs": jobs,
        "breaker": {
            "failures": stats.consecutive_failures,
            "threshold": throttle.failure_threshold,
            "pause_min": round(throttle.cooldown / 60),
            "max_h": round(throttle.max_cooldown / 3600),
        },
        "uptime": _duration(gateway.get("uptime_seconds") or 0),
        "latency": {
            "median": _millis(stats.latency_median),
            "p95": _millis(stats.latency_p95),
            "samples": stats.latency_samples,
        },
    }


def _duration(seconds: int) -> str:
    """'3 d 4 h' / '2 h 15 min' / '7 min' (gateway uptime)."""
    minutes = seconds // 60
    days, hours_, mins = minutes // 1440, minutes // 60 % 24, minutes % 60
    if days:
        return _("{d} d {h} h", d=days, h=hours_)
    if hours_:
        return _("{h} h {m} min", h=hours_, m=mins)
    return _("{n} min", n=mins)


def _millis(seconds: float | None) -> str:
    """'420 ms' / '1.3 s' (decimal comma in German and Slovak); '' when unknown."""
    if seconds is None:
        return ""
    if seconds < 1:
        return _("{n} ms", n=round(seconds * 1000))
    text = f"{seconds:.1f}"
    return _("{n} s", n=text.replace(".", ",") if CURRENT.get() in ("de", "sk") else text)


def _weeks(place: dict, now: datetime) -> tuple[hours.Week | None, hours.Week | None]:
    """Opening and service-desk weeks in force on ``now``'s date (announced special hours
    from VÖBB's directory win over the regular week)."""
    opening, staffed = week_on(place, now.date())
    return hours.parse(opening), hours.parse(staffed)


FEATURE_ICONS = {  # VÖBB directory filter names -> compact marks (full name as tooltip)
    "24-Stunden-Rückgabe": "↩24h",
    "Barrierefreier Zugang": "♿",
    "Barrierefreies WC": "🚻",
    "Eigenes Café": "☕",
    "EC-Kartenzahlung": "💳",
    "WLAN": "📶",
}


def _upcoming(place: dict, now: datetime) -> list[dict]:
    """Announced special hours that start later (VÖBB's directory), with their weeks."""
    today = now.date().isoformat()
    out = []
    for block in place.get("special") or []:
        if block.get("starts", "") > today:
            out.append(
                {
                    "starts": date.fromisoformat(block["starts"]),
                    "regular": "regulär" in block.get("heading", ""),
                    "week": hours.parse(block.get("hours", "")),
                    "staffed": hours.parse(block.get("staffed", "")),
                }
            )
    return out


def _service_text(state: hours.Status, weekday: int) -> str:
    """'Service until 18:00' / 'No service now - next Mon 13:00'."""
    if state.open_now and state.until:
        return _("Service until {time}", time=f"{state.until:%H:%M}")
    if state.next_time is not None and state.next_day is not None:
        when = f"{state.next_time:%H:%M}"
        if state.next_day != weekday:
            when = f"{_day_names()[state.next_day]} {when}"
        return _("No service now - next {when}", when=when)
    return _("No service")


def _loan_key(loan: Any) -> str:
    """Identifies a loan in the trip bag (barcode; title + due date as a fallback)."""
    return loan.barcode or f"{loan.title}|{loan.due_date}"


async def _bag_state(service: VoebbService, branch: str, bag: list[str], key: str) -> dict:
    """Totals for the trip header after a toggle (same numbers as the page)."""
    loans = [loan for p in await _people(service) for loan in p.get("loans", [])]
    keep = set((await _trip_keep(service, branch))["keep"])
    here = [
        loan for loan in loans if same_site(loan.library, branch) and _loan_key(loan) not in keep
    ]
    extra = [
        loan for loan in loans if not same_site(loan.library, branch) and _loan_key(loan) in bag
    ]
    packed = sum(1 for loan in here if _loan_key(loan) in bag) + len(extra)
    total = len(here) + len(extra)
    fees = len(extra) * service.settings.fee_return_transport
    return {
        "in_bag": key in bag,
        "count_text": _("{packed} of {total} in the bag", packed=packed, total=total),
        "fees_text": _("+ {fees} return fees", fees=money(fees)) if fees else "",
        "percent": round(100 * packed / total) if total else 0,
        "packed": packed,
        "total": total,
    }


def _trip_cache_key(branch: str) -> str:
    """Per site: AGB and KiJuBi share one bag (one building, the same return machines)."""
    return "trip:" + hashlib.sha256(site_key(branch).encode()).hexdigest()[:16]


async def _trip_bag(service: VoebbService, branch: str) -> list[str]:
    entry = await service.store.cache_get(_trip_cache_key(branch))
    return list(entry.value) if entry and entry.fresh and isinstance(entry.value, list) else []


async def _trip_keep(service: VoebbService, branch: str) -> dict[str, Any]:
    """Loans that stay home on this trip (to be renewed) and how their renewal went:
    ``{"keep": [key, ...], "results": {key: {"ok": bool, "message": str}}}``."""
    entry = await service.store.cache_get("keep" + _trip_cache_key(branch))
    value = entry.value if entry and entry.fresh and isinstance(entry.value, dict) else {}
    return {"keep": list(value.get("keep", [])), "results": dict(value.get("results", {}))}


async def _trip_keep_put(service: VoebbService, branch: str, state: dict[str, Any]) -> None:
    state = {"keep": state["keep"][:300], "results": state["results"]}
    await service.store.cache_put("keep" + _trip_cache_key(branch), state, TRIP_TTL)


async def _packing(service: VoebbService, loans: list[Any]) -> tuple[dict[str, str], set[str]]:
    """For the Loans page: which loans are in a trip bag (key -> branch) or stay home."""
    in_bag: dict[str, str] = {}
    staying: set[str] = set()
    for branch in sorted({loan.library for loan in loans if loan.library}):
        in_bag |= dict.fromkeys(await _trip_bag(service, branch), branch)
        staying |= set((await _trip_keep(service, branch))["keep"])
    return in_bag, staying


def _jobs(request: Request) -> JobRunner:
    return request.app.state.jobs


def _origin(request: Request) -> str:
    """Where a job was started (shown nowhere yet; the SPA sends its route)."""
    return request.headers.get("x-origin", "") or request.headers.get("referer", "")


VISIT_CHECKS = 40  # titles per wishlist check of one site (~2 VÖBB requests each)


async def _wishes_at(service: VoebbService, branch: str) -> dict[str, Any]:
    """Everyone's wishlist at one site, from the cached item pages (no VÖBB request):
    on the shelf (Freihand, sorted by shelf mark), in the Magazin (order ahead), lent, and
    titles never checked. Wishes for the same record are merged (who: several readers)."""
    merged: dict[str, dict[str, Any]] = {}
    for e in await service.wishlist("all"):
        if e.pending:
            continue
        series, number, own = _wish_series(e)
        w = merged.setdefault(
            e.item_id,
            {
                "item_id": e.item_id,
                "title": own,
                "author": e.author,
                "who": [],
                "isbn": "",
                "series": series,
                "number": number,
            },
        )
        w["who"].append(e.account)
    out: dict[str, Any] = {"shelf": [], "magazin": [], "lent": [], "unknown": [], "elsewhere": 0}
    checked: list[float] = []
    for w in merged.values():
        entry = await service.store.cache_get(f"item:{w['item_id']}")
        try:
            detail = ITEM.validate_python(entry.value) if entry else None
        except ValueError:
            detail = None
        if entry is None or detail is None:
            out["unknown"].append(w)
            continue
        checked.append(entry.fetched_at)
        if not w["title"] and (part := parse_series_title(detail.title)):
            w.update(title=part.title, series=w["series"] or part.series, number=part.number)
        w.update(
            title=w["title"] or detail.title,
            author=w["author"] or detail.author,
            isbn=detail.isbn or "",
            media=detail.media_type,
            url=detail.url,
            checked_at=entry.fetched_at,
        )
        copies = [c for c in detail.copies if same_site(c.branch, branch)]
        if not copies:
            out["elsewhere"] += 1
            continue
        free = [c for c in copies if c.available]
        shelf = [c for c in free if not is_magazin(c)]
        if shelf:
            out["shelf"].append({**w, "copies": shelf})
        elif free:
            out["magazin"].append({**w, "copies": free})
        else:
            dues = [c.due_date for c in copies if c.due_date]
            out["lent"].append({**w, "copies": copies, "due": min(dues) if dues else None})
    by_shelf = lambda w: (_shelf_key(w["copies"][0].shelf_mark), _text_key(w["title"]))  # noqa: E731
    out["shelf"].sort(key=by_shelf)
    out["magazin"].sort(key=by_shelf)
    out["lent"].sort(key=lambda w: (w["due"] or date.max, _text_key(w["title"])))
    out["oldest"] = min(checked) if checked else None
    out["to_check"] = [
        w["item_id"] for k in ("shelf", "magazin", "lent", "unknown") for w in out[k]
    ]
    return out


ORDER_SHOW_DAYS = 10  # Pick up tab: orders placed through the gateway, this many days back


async def _recent_orders(service: VoebbService, branch: str) -> list[dict[str, Any]]:
    """Recent order attempts for this site, newest first, without contacting VÖBB."""
    since = time.time() - ORDER_SHOW_DAYS * 86400
    out = []
    for e in await service.store.recent_events(200):
        if e["ts"] < since:
            break
        if e["kind"] not in ("ordered", "order_unknown") or not same_site(
            e.get("pickup", ""), branch
        ):
            continue
        detail = await service.peek_item(e.get("item_id", ""))
        out.append(
            {
                **e,
                "title": e.get("title") or (detail.title if detail else e.get("item_id", "")),
                "media": e.get("media") or (detail.media_type if detail else ""),
                "isbn": e.get("isbn") or (detail.isbn if detail else ""),
                "verified": e["kind"] == "ordered" and e.get("verified", False),
                "when": datetime.fromtimestamp(e["ts"], hours.BERLIN),
            }
        )
    return out


def _as_of(ts: float) -> str:
    """'14:02 (12 minutes ago)' - when data was read from VÖBB (the oldest card)."""
    if not ts:
        return ""
    when = datetime.fromtimestamp(ts, hours.BERLIN)
    day = "" if when.date() == datetime.now(hours.BERLIN).date() else when.strftime("%d.%m. ")
    return f"{day}{when:%H:%M} ({_ago(ts)})"


def _job_view(job: Job | None) -> dict[str, Any] | None:
    if job is None:
        return None
    return {**job.as_dict(), "ago": _ago(job.finished_at) if job.finished_at else ""}


async def _wish(service: VoebbService, account: str, item_id: str) -> WishlistEntry:
    name = service.resolve_reader(account)
    entry = next((e for e in await service.wishlist(name) if e.item_id == item_id), None)
    if entry is None:
        raise ValueError(_("Not on the wishlist."))
    return entry


async def _wish_formats(
    discovery: DiscoveryService, entries: list[WishlistEntry]
) -> dict[str, dict[str, Any]]:
    """item_id -> {media, print, others}: the wish's format (from a cached item page) and
    the work's other versions (cached when the wish was resolved). 0 requests."""
    out: dict[str, dict[str, Any]] = {}
    for e in entries:
        if e.pending:
            continue
        known = await discovery.editions(e.item_id)
        found = await discovery.record_media(e.item_id)
        if found is None and known is None:
            continue
        mine = next((o for o in known or [] if o["item_id"] == e.item_id), None)
        media, printed = (
            found if found else (mine["media_type"], mine["print"]) if mine else ("", True)
        )
        others = None if known is None else [o for o in known if o["item_id"] != e.item_id]
        if printed and not others:
            continue  # a book with no other versions known: nothing to say
        out[e.item_id] = {"media": media, "print": printed, "others": others}
    return out


# wishlist status filters (chips) -> the row statuses they show
WISH_FILTERS = {"shelf": ("shelf",), "magazin": ("magazin",), "lent": ("lent", "nothere")}
WISH_PLACES = 2  # shelf marks shown per wish; the rest is "+N"


def _wish_series(e: WishlistEntry, title: str = "") -> tuple[str, int | None, str]:
    """(series, number, own title) of a wish: as stored (Series page), else read from its
    VÖBB title ("Woodwalkers. - [Band 5]. Feindliche Spuren")."""
    title = title or e.title
    part = parse_series_title(title)
    own = part.title if part else title
    if e.series:
        return e.series, e.series_number, own
    return (part.series, part.number, own) if part else ("", None, title)


def _series_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Wishes in the order they were added, except that one reader's wishes of a series stay
    together in volume order, where the first of them was added: in a series that is read
    in order, the next volume comes first."""
    first: dict[tuple[str, str], float] = {}
    for row in rows:
        e = row["entry"]
        if row["series"]:
            key = (e.account, sub_series_key(row["series"]))
            first[key] = min(first.get(key, e.added_at), e.added_at)

    def rank(row: dict[str, Any]) -> tuple:
        e = row["entry"]
        key = (e.account, sub_series_key(row["series"])) if row["series"] else None
        number = row["number"]
        return (
            first[key] if key else e.added_at,
            key[1] if key else "",
            number is None,
            number or 0,
            e.added_at,
        )

    return sorted(rows, key=rank)


def _wish_row(
    service: VoebbService, e: WishlistEntry, item: Any, preferred: list[str]
) -> dict[str, Any]:
    """One wish for the list / cards: status stamp, where it stands (shelf mark + library,
    preferred libraries first), when it comes back, the Magazin copy to order, the cover.
    From the wish and a cached item page only - no request."""
    places: list[dict[str, str]] = []  # {mark, branch}
    back = None
    magazin = service.magazin_copy(item) if item else None
    if e.pending:
        status = "pending"
    elif e.available is None:
        status = "unchecked"
    elif e.available:
        status = "shelf"
        if item:
            here = [c for c in item.copies if c.available and c.branch in e.available_branches]
            open_ = [c for c in here if not is_magazin(c)]
            if not open_ and here:
                status = "magazin"
            order = split_available([c.branch for c in open_ or here], preferred)
            rank = {b: i for i, b in enumerate(order.mine + order.other)}
            for c in sorted(open_ or here, key=lambda c: rank.get(c.branch, 99)):
                places.append({"mark": c.shelf_mark, "branch": c.branch})
        else:
            split = split_available(e.available_branches, preferred)
            places = [{"mark": "", "branch": b} for b in split.mine + split.other]
    else:
        # on a shelf, but not at the wish's libraries / lent everywhere
        status = "nothere" if item and any(c.available for c in item.copies) else "lent"
        if item and status == "lent":
            dates = [c.due_date for c in item.copies if c.due_date]
            back = min(dates) if dates else None
    cover = e.pending_isbn or (item.isbn if item and item.isbn else "")
    title, code = split_platform(e.title or (item.title if item else ""))
    code = code or (split_platform(item.title)[1] if item else "")
    series, number, title = _wish_series(e, title)
    return {
        "title": title or e.pending_isbn or e.item_id,
        "series": series,
        "number": number,
        # console games: the system badge (the record's title says "[Nintendo Switch]")
        "platform": platform_label(code) if code else "",
        "game": (title, code) if code and title else None,  # IGDB cover lookup
        "entry": e,
        "status": status,
        "places": places[:WISH_PLACES],
        "more": max(0, len(places) - WISH_PLACES),
        "back": back,
        "magazin": magazin,
        "cover": cover,
        "media": item.media_type if item else "",
        "ago": _ago(e.last_checked_at) if e.last_checked_at else "",
    }


WISH_CHECKS = VISIT_CHECKS  # titles per "Check now" on the wishlist page
ITEM_COST = 2  # VÖBB requests per item page (voebb.client: get_item)


def _wish_check_key(reader: str) -> str:
    return "wishlist:" + (reader or "all")


def _wish_check_plan(
    service: VoebbService, entries: list[WishlistEntry]
) -> tuple[list[list[WishlistEntry]], int, str]:
    """What "Check now" asks VÖBB about: one item page per record (every wish for it shares
    it), the records checked longest ago first, at most WISH_CHECKS and what the daily
    budget has left. Returns (records to check, records wanted, why it is capped)."""
    by_item: dict[str, list[WishlistEntry]] = {}
    for e in entries:
        if not e.pending:
            by_item.setdefault(e.item_id, []).append(e)
    groups = sorted(
        by_item.values(), key=lambda g: (min(e.last_checked_at or 0 for e in g), g[0].item_id)
    )
    fit = service.throttle.stats().remaining // ITEM_COST
    n = min(len(groups), WISH_CHECKS, fit)
    limited = "budget" if n < min(len(groups), WISH_CHECKS) else ""
    return groups[:n], len(groups), limited or ("batch" if n < len(groups) else "")


async def _wish_check_work(
    service: VoebbService, groups: list[list[WishlistEntry]], job: Job
) -> None:
    """Check the records one after the other (ITEM_COST requests each; the other wishes for
    the same record read the fresh cache). Stops - never retries - when the throttle says
    no; failures feed the circuit breaker, which then stops it too."""
    for group in groups:
        try:
            service.throttle.check(ITEM_COST)
        except BudgetExhausted:
            job.result["limited"] = "budget"
            return
        except TrafficLimited:
            job.result["limited"] = "paused"
            return
        newly = False
        for n, entry in enumerate(group):
            after = await service.wishlist_check(entry, refresh=n == 0)
            if after is None or after.last_error:
                job.result["errors"] += 1
                break  # the record could not be read: don't ask again for the next reader
            newly = newly or bool(after.available and not entry.available)
        job.result["new"] += newly  # per title, not per reader
        await job.step()


GAME_ITEM_CHECKS = 3  # live game search: item pages opened to show where hits stand


async def _live_games(service: VoebbService, q: str) -> list[dict[str, Any]]:
    """One catalogue search for console games (cached) + up to GAME_ITEM_CHECKS item pages
    (2 requests each, cached) for the copies per library."""
    fetched = await service.search(q, [Format.CONSOLE_GAME], 20)
    out = []
    for i, r in enumerate(fetched.data):
        title, platform = split_platform(r.title)
        hit: dict[str, Any] = {
            "item_id": r.item_id,
            "title": title or r.title,
            "platform": platform_label(platform) if platform else "",
            "available": r.available,
            "availability": r.availability,
            "copies": None,
        }
        if i < GAME_ITEM_CHECKS and r.item_id:
            try:
                page = await service.item(r.item_id)
            except (TrafficLimited, VoebbError) as err:
                log.info("game search: item %s not opened: %s", r.item_id, err)
            else:
                hit["copies"] = [
                    copy_view(c, fresh=page.source != "stale")
                    for c in sorted(page.data.copies, key=lambda c: (not c.available, c.branch))
                ]
        out.append(hit)
    return out


def _wish_swap(request: Request, look: str, **wish: str) -> HTMLResponse:
    """htmx answer to a ♡: the button in its "Watching" state (no flash, no reload)."""
    w = {"item_id": "", "isbn": "", "title": "", "author": "", **wish}
    w["look"] = look if look in ("row", "icon", "full") else "row"
    return render(request, "_wish_swap.html", w=w, just_wished=True)


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session["flash"] = {"message": message, "kind": kind}


def friendly(fn: Callable[..., Awaitable[Response]]) -> Callable[..., Awaitable[Response]]:
    """Library errors become an error page with a plain message (not the API's JSON)."""

    @functools.wraps(fn)
    async def wrapper(request: Request, *args: Any, **kwargs: Any) -> Response:
        hint = ""
        try:
            return await fn(request, *args, **kwargs)
        except CircuitOpen as err:
            message = _(
                "voebb.de failed several times in a row, so live lookups pause for a while."
            )
            hint = _resume_hint(err.retry_at)
        except BudgetExhausted as err:
            message = _("Today's budget of requests to voebb.de is used up.")
            hint = _resume_hint(err.retry_at)
        except TrafficLimited as err:
            message = _("VÖBB is not being asked right now: {reason}.", reason=err)
            hint = _resume_hint(err.retry_at)
        except ActionNotAllowed as err:
            message = _("This action is switched off in the gateway settings: {reason}", reason=err)
        except ProviderError as err:
            message = _("Book metadata services are unreachable right now ({reason}).", reason=err)
        except NetworkError as err:
            message = _("voebb.de is not answering right now ({reason}).", reason=err)
            # this failure may just have opened the breaker: then say until when
            stats = _service(request).throttle.stats()
            hint = (
                _resume_hint(stats.open_until)
                if stats.circuit_open
                else _("It is usually back within a few minutes.")
            )
        except VoebbError as err:
            message = _("VÖBB request failed: {reason}", reason=f"{type(err).__name__}: {err}")
        except ValueError as err:
            message = _(str(err))
        return render(
            request,
            "error.html",
            status=502,
            message=message,
            hint=hint,
            retry=await _retry_url(request),
        )

    return wrapper


def _resume_hint(when: datetime | None) -> str:
    """'Live lookups resume around 14:30.' / '... tomorrow at 00:00.' ('' if unknown)."""
    if when is None:
        return ""
    local = when.astimezone(hours.BERLIN)
    if local.date() > datetime.now(hours.BERLIN).date():
        return _("Live lookups resume tomorrow at {time}.", time=f"{local:%H:%M}")
    return _("Live lookups resume around {time}.", time=f"{local:%H:%M}")


async def _retry_url(request: Request) -> str:
    """Error page "Try again": the same URL for a GET; for a failed POST the page the form
    was on (Referer, else the form's ``next``) - never a re-post."""
    if request.method in ("GET", "HEAD"):
        url = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return _safe_next(url)
    referer = urlsplit(request.headers.get("referer", ""))
    if referer.path and referer.netloc in ("", request.url.netloc):
        return _safe_next(referer.path + (f"?{referer.query}" if referer.query else ""))
    try:
        form = await request.form()  # cached by Starlette after the route parsed it
    except Exception:  # a broken body: fall back to the overview
        return "/web/"
    next_url = form.get("next")
    return _safe_next(next_url if isinstance(next_url, str) else "")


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


def build_router(settings: Settings, oauth: OAuth | None) -> APIRouter:
    callback_url = settings.web_public_url.rstrip("/") + "/web/auth/callback"
    router = APIRouter(prefix="/web", include_in_schema=False, dependencies=[Depends(use_language)])

    # -------------------------------------------------------------- language

    @router.get("/lang/{code}")
    async def set_language(code: str, next: str = "/web/") -> Response:
        """Language switcher: remember the choice for a year (no login needed)."""
        response = RedirectResponse(_safe_next(next), 303)
        if code in LANGUAGES:
            response.set_cookie(
                LANG_COOKIE,
                code,
                max_age=365 * 86400,
                path="/web",
                samesite="lax",
                httponly=True,
                secure=settings.web_public_url.startswith("https://"),
            )
        return response

    # ------------------------------------------------------------- login flow

    @router.get("/login")
    async def login(request: Request, next: str = "/web/") -> Response:
        if oauth is None:  # no-login mode without OIDC: nothing to log in to
            return RedirectResponse(_safe_next(next), 303)
        request.session["next"] = _safe_next(next)
        return await oauth.pocketid.authorize_redirect(request, callback_url)

    @router.get("/auth/callback", name="auth_callback")
    async def auth_callback(request: Request) -> Response:
        if oauth is None:
            return RedirectResponse("/web/", 303)
        try:
            token = await oauth.pocketid.authorize_access_token(request)
            claims = dict(token.get("userinfo") or {})
            if "groups" not in claims:  # some providers only put groups in userinfo
                claims.update(await oauth.pocketid.userinfo(token=token))
        except (OAuthError, ValueError) as err:
            log.warning("OIDC login failed: %s", err)
            return render(
                request,
                "error.html",
                status=400,
                message=_("Login failed: {reason}", reason=err),
                retry="/web/login",
            )
        groups = claims.get("groups") or []
        if settings.oidc_allowed_group and settings.oidc_allowed_group not in groups:
            log.warning("OIDC login refused for %s: not in group", claims.get("sub"))
            return render(
                request,
                "error.html",
                status=403,
                message=_(
                    "Your account is not in the '{group}' group. Ask the Pocket ID admin to add you.",
                    group=settings.oidc_allowed_group,
                ),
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
        if claims.get("sub"):  # the login's own reader: linked, same name, or new
            await _service(request).reader_login(
                str(claims["sub"]),
                str(request.session["user"]["name"] or ""),
                str(claims.get("preferred_username") or claims.get("email") or ""),
            )
        return RedirectResponse(next_url, 303)

    @router.post("/logout", dependencies=[CSRF])
    async def logout(request: Request) -> Response:
        request.session.clear()
        return render(request, "logged_out.html")

    # ------------------------------------------------- app install + offline (docs/WEB.md)

    @router.get("/sw.js", include_in_schema=False)
    async def service_worker() -> Response:
        """The service worker; served under /web/ so its scope is the web app."""
        return Response(
            (STATIC / "sw.js").read_bytes(),
            media_type="text/javascript",
            headers={"Service-Worker-Allowed": "/web/", "Cache-Control": "no-cache"},
        )

    @router.get("/manifest.webmanifest", include_in_schema=False)
    async def manifest(request: Request) -> Response:
        CURRENT.set(request_language(request))
        icons = [
            {"src": "/web/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/web/static/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {
                "src": "/web/static/icon-maskable-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ]
        body = {
            "name": "VÖBB",
            "short_name": "VÖBB",
            "description": _("The household's library cards: loans, trips, wishlist."),
            "start_url": "/web/",
            "scope": "/web/",
            "display": "standalone",
            "background_color": "#f4efe4",
            "theme_color": "#0a7d6f",
            "icons": icons,
        }
        return JSONResponse(body, media_type="application/manifest+json")

    @router.get("/offline", response_class=HTMLResponse, include_in_schema=False)
    async def offline(request: Request) -> Response:
        """Shown by the service worker for pages without a saved copy (no login, no data)."""
        return render(request, "offline.html", user=None, people=[], csrf="", flash=None)

    # ----------------------------------------------------------------- pages

    @router.get("/", response_class=HTMLResponse)
    @friendly
    async def dashboard(
        request: Request,
        user: User,
        service: Service,
        view: str = "",
        sort: str = "",
        card: str = "",
        branch: str = "",
        media: str = "",
        due: str = "",
    ) -> Response:
        """All cards' loans in one list: sort (due/title/author), filter (card/branch/media,
        due = overdue / due this week / in a trip bag), grouped by due date when sorted so."""
        if view in LOAN_VIEWS:
            request.session["loans_view"] = view  # remembered for this browser session
        if sort in LOAN_SORTS:
            request.session["loans_sort"] = sort
        view = request.session.get("loans_view", "list")
        sort = request.session.get("loans_sort", "due")
        people = await _people(service)
        covers: dict[str, str] = {}
        if service.settings.covers_enabled and (cover_service := _covers(request)):
            loans = [loan for p in people for loan in p.get("loans", [])]
            covers = await cover_service.cover_keys(loans)
            if len(covers) < len([loan for loan in loans if loan.barcode]):
                cover_service.kick(loans)  # metadata only, never VÖBB; shows on next load
        everything = [(p, loan) for p in people for loan in p.get("loans", [])]
        in_bag, staying = await _packing(service, [loan for _p, loan in everything])
        due = due if due in LOAN_DUE else ""
        rows = [
            (p, loan)
            for p, loan in everything
            if (not card or p["name"] == card)
            and (not branch or loan.library == branch)
            and (not media or loan.media_type == media)
            and (
                not due
                or (due == "bag" and _loan_key(loan) in in_bag)
                or (due != "bag" and _due_group(loan) == due)
            )
        ]
        rows.sort(key=LOAN_SORTS[sort])
        groups: list[tuple[str, list]] = []
        if sort == "due":
            for key in ("overdue", "week", "later"):
                if part := [r for r in rows if _due_group(r[1]) == key]:
                    groups.append((key, part))
        else:
            groups = [("", rows)] if rows else []
        dues = [loan.due_date for _p, loan in everything if loan.due_date]
        return render(
            request,
            "dashboard.html",
            people=people,
            in_bag=in_bag,
            staying=staying,
            groups=groups,
            due=due,
            counts={
                "overdue": sum(_due_group(loan) == "overdue" for _p, loan in everything),
                "week": sum(_due_group(loan) == "week" for _p, loan in everything),
                "bag": sum(_loan_key(loan) in in_bag for _p, loan in everything),
            },
            next_due=_day_date(min(dues)) if dues else "",
            card_names=[service.display_name(n) for n in service.account_names],  # refresh order
            loans_job=_job_view(_jobs(request).get("loans")),
            loans_as_of=_as_of(
                min((p["fetched_ts"] for p in people if p.get("fetched_ts")), default=0)
            ),
            loan_key=_loan_key,
            readlog=await _readlog(service),
            returned=len(await service.store.returned_pending()),
            covers=covers,
            view=view,
            rows=rows,
            total=len(everything),
            sort=sort,
            card=card,
            branch=branch,
            media=media,
            branches=sorted({loan.library for _, loan in everything if loan.library}),
            media_types=sorted({loan.media_type for _, loan in everything if loan.media_type}),
        )

    @router.post("/loans/refresh", dependencies=[CSRF])
    @friendly
    async def loans_refresh(
        request: Request,
        user: User,
        service: Service,
        next: Annotated[str, Form()] = "/web/",
    ) -> Response:
        """Read every card's loans from VÖBB again, in the background (~9 requests per
        card). The result lists what disappeared since the last read - returned and
        registered by the library - and what is new."""

        async def cached_loans() -> dict[str, tuple[str, Any]]:
            out: dict[str, tuple[str, Any]] = {}
            for name in service.account_names:
                entry = await service.store.cache_get(f"account:{name}")
                if entry is None:
                    continue
                try:
                    account = ACCOUNT.validate_python(entry.value)
                except ValueError:
                    continue
                out.update({f"{name}|{_loan_key(loan)}": (name, loan) for loan in account.loans})
            return out

        async def work(job: Job) -> None:
            before = await cached_loans()
            errors = []
            for name in service.account_names:
                try:
                    fetched = await service.account(name, refresh=True)
                    if fetched.warning:
                        errors.append(
                            f"{service.display_name(name)}: {translate_generated(fetched.warning)}"
                        )
                except VoebbError as err:
                    errors.append(f"{service.display_name(name)}: {translate_generated(str(err))}")
                await job.step()
            after = await cached_loans()

            def row(name: str, loan: Any) -> dict[str, str]:
                return {"title": loan.title, "who": service.display_name(name)}

            job.result = {
                "returned": [row(*before[k]) for k in before if k not in after],
                "new": [row(*after[k]) for k in after if k not in before],
                "errors": errors,
            }

        job = await _jobs(request).submit(
            "refresh_loans",
            work,
            key="loans",
            total=len(service.account_names),
            origin=_origin(request),
        )
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse(_job_view(job))
        return RedirectResponse(_safe_next(next), 303)

    @router.get("/loans/refresh")
    async def loans_refresh_status(request: Request, user: User) -> Response:
        return JSONResponse(_job_view(_jobs(request).get("loans")) or {})

    @router.get("/cards", response_class=HTMLResponse)
    @friendly
    async def cards(request: Request, user: User, service: Service) -> Response:
        """Library cards: validity, pickup code, counters, the renew/order switches, refresh."""
        return render(
            request,
            "cards.html",
            people=await _people(service),
            allow_renew=service.settings.allow_renew_for,
            allow_order=service.settings.allow_order_for,
            orders_today=await service.orders_today(),
            max_orders=service.settings.max_orders_per_day,
            loans_job=_job_view(_jobs(request).get("loans")),
        )

    # ------------------------------------------------------ trip to a library

    @router.get("/trip", response_class=HTMLResponse)
    @friendly
    async def trip(
        request: Request,
        user: User,
        service: Service,
        branch: str = "",
        sort: str = "",
        tab: str = "",
        part: str = "",
    ) -> Response:
        """The visit to one library (site: AGB and KiJuBi are one): Return (what to bring
        back, the bag, what stays home), Find (everyone's wishlist on the shelf there, by
        shelf mark) and Pick up (reservations waiting). ``part=find`` renders only the Find
        panel (the page swaps it in while a check runs)."""
        people = await _people(service)
        loans = [(p, loan) for p in people for loan in p.get("loans", [])]
        loans.sort(key=LOAN_SORTS["due"])
        places = _places(request)
        if branch:
            request.session["visit_branch"] = branch
        elif part or tab:
            branch = request.session.get("visit_branch", "")
        if not branch:
            sites: dict[str, dict[str, Any]] = {}
            for _p, loan in loans:
                if loan.library:
                    site = sites.setdefault(site_of(loan.library), {"branch": loan.library, "n": 0})
                    site["n"] += 1
            prefs = [b for r in service.readers for b in service.reader_branches(r.id)]
            for name in places.branches:  # the favourite libraries, even without loans
                if prefs and is_preferred(name, prefs):
                    sites.setdefault(site_of(name), {"branch": name, "n": 0})
            now = datetime.now(hours.BERLIN)
            choices = []
            for site, v in sorted(
                sites.items(),
                key=lambda c: (places.km(c[1]["branch"]) is None, places.km(c[1]["branch"]) or 0),
            ):
                b = v["branch"]
                place = places.branch(b) or {}
                week, staffed = _weeks(place, now)
                state = branch_status(place, week, now)
                desk = branch_status(place, staffed, now, desk=True)
                here = [loan for _p, loan in loans if same_site(loan.library, b)]
                choices.append(
                    {
                        "site": site,
                        "branch": b,
                        "n": len(here),
                        "overdue": sum(_due_group(loan) == "overdue" for loan in here),
                        "shelf": len((await _wishes_at(service, b))["shelf"]),
                        "open_state": _hours_status(state, now.weekday()) if state else "",
                        "open_now": bool(state and state.open_now),
                        "week": week,
                        "staffed": staffed,
                        "service": _service_text(desk, now.weekday()) if desk else "",
                    }
                )
            return render(
                request,
                "trip.html",
                branch="",
                choices=choices,
                people=people,
                weekday=now.weekday(),
                fee=service.settings.fee_return_transport,
            )
        if tab in ("return", "find", "pickup"):
            request.session["visit_tab"] = tab
        tab = request.session.get("visit_tab", "return")
        site = site_of(branch)
        wishes = await _wishes_at(service, branch)
        wish_job = _job_view(_jobs(request).get("wish:" + site_key(branch)))
        common = {
            "branch": branch,
            "site": site,
            "people": people,
            "wishes": wishes,
            "wish_job": wish_job,
            "oldest_check": _ago(wishes["oldest"]) if wishes["oldest"] else "",
            "visit_checks": VISIT_CHECKS,
            "section": lambda name: short_name(name) if is_site(name) else "",
            "is_magazin": is_magazin,
        }
        if part == "find":
            return render(request, "_visit_find.html", **common)
        bag = set(await _trip_bag(service, branch))
        keep_state = await _trip_keep(service, branch)
        keep = set(keep_state["keep"])
        here = [(p, loan) for p, loan in loans if same_site(loan.library, branch)]
        kept = [(p, loan) for p, loan in here if _loan_key(loan) in keep]  # stays home
        here = [(p, loan) for p, loan in here if _loan_key(loan) not in keep]
        other = [(p, loan) for p, loan in loans if not same_site(loan.library, branch)]
        extra = [loan for _p, loan in other if _loan_key(loan) in bag]
        if sort in TRIP_SORTS:
            request.session["trip_sort"] = sort
        sort = request.session.get("trip_sort", "shelf")
        here.sort(key=TRIP_SORTS.get(sort, TRIP_SORTS["shelf"]))
        order = {k: i for i, k in enumerate(await _trip_bag(service, branch))}
        bagged = sorted(  # the bag list: last packed first
            [(p, loan) for p, loan in loans if _loan_key(loan) in bag],
            key=lambda r: -order.get(_loan_key(r[1]), 0),
        )
        place = places.branch(branch) or {}
        now = datetime.now(hours.BERLIN)
        week, staffed = _weeks(place, now)
        service_state = branch_status(place, staffed, now, desk=True)
        service_loans = [loan for _p, loan in here if needs_service(loan.media_type)] + [
            loan for _p, loan in other if _loan_key(loan) in bag and needs_service(loan.media_type)
        ]
        covers: dict[str, str] = {}
        if service.settings.covers_enabled and (cover_service := _covers(request)):
            covers = await cover_service.cover_keys([loan for _p, loan in loans])
        packed_here = sum(1 for _p, loan in here if _loan_key(loan) in bag)
        choices: dict[str, str] = {}
        for _p, loan in loans:
            if loan.library:
                choices.setdefault(site_of(loan.library), loan.library)
        choices.setdefault(site, branch)
        return render(
            request,
            "trip.html",
            **common,
            tab=tab,
            readlog=await _readlog(service),
            returns=here,
            other=other,
            bag=bag,
            packed=packed_here + len(extra),
            total=len(here) + len(extra),
            total_here=len(here),
            fee=service.settings.fee_return_transport,
            extra_fees=len(extra) * service.settings.fee_return_transport,
            place=place,
            open_state=_hours_status(branch_status(place, week, now), now.weekday())
            if week
            else "",
            week=week,
            staffed=staffed,
            weekday=now.weekday(),
            covers=covers,
            loan_key=_loan_key,
            choices=sorted(choices.items()),
            sort=sort,
            kept=kept,
            renew_results=keep_state["results"],
            renew_pending=[
                (p, loan)
                for p, loan in kept
                if not keep_state["results"].get(_loan_key(loan), {}).get("ok")
            ],
            service=_service_text(service_state, now.weekday()) if service_state else "",
            service_now=bool(service_state and service_state.open_now),
            service_loans=service_loans,
            needs_service=lambda loan: needs_service(loan.media_type),
            expired_cards=[p["display_name"] for p in people if p.get("card_expired")],
            bagged=bagged,
            unbagged=[(p, loan) for p, loan in here + other if _loan_key(loan) not in bag],
            packed_here=packed_here,
            same=same_site,
            vt=lambda loan: "l" + hashlib.sha1(_loan_key(loan).encode()).hexdigest()[:12],
            percent=round(100 * (packed_here + len(extra)) / (len(here) + len(extra)))
            if (here or extra)
            else 0,
            ready=[p for p in people if p.get("summary") and p["summary"].ready_for_pickup],
            ordered=await _recent_orders(service, branch),
            waiting_reservations=sum(
                (p["summary"].reservations or 0) for p in people if p.get("summary")
            ),
        )

    @router.get("/pickup")
    async def pickup(request: Request, user: User) -> Response:
        """Old "In the library" page: now the Find tab of the visit page."""
        return RedirectResponse("/web/trip?tab=find", 303)

    @router.post("/trip/check", dependencies=[CSRF])
    @friendly
    async def visit_check(
        request: Request, user: User, service: Service, branch: Annotated[str, Form()]
    ) -> Response:
        """Ask VÖBB now about the wishlist titles that have (or may have) a copy at this
        site, in the background (~2 requests each, at most VISIT_CHECKS titles, the ones
        checked longest ago first). The page polls /web/trip/check and swaps the list in."""
        wishes = await _wishes_at(service, branch)
        entries = [e for e in await service.wishlist("all") if not e.pending]
        by_item: dict[str, list[WishlistEntry]] = {}
        for e in entries:
            by_item.setdefault(e.item_id, []).append(e)
        todo = sorted(
            wishes["to_check"],
            key=lambda i: (
                min((e.last_checked_at or 0) for e in by_item.get(i, [])) if by_item.get(i) else 0
            ),
        )[:VISIT_CHECKS]

        async def work(job: Job) -> None:
            for item_id in todo:
                for n, entry in enumerate(by_item.get(item_id, [])):
                    after = await service.wishlist_check(entry, refresh=n == 0)
                    if after and after.last_error and "budget" in after.last_error.casefold():
                        job.error = _("The daily VÖBB budget is used up - try again tomorrow.")
                        return
                await job.step()

        job = await _jobs(request).submit(
            "check_wishes",
            work,
            key="wish:" + site_key(branch),
            total=len(todo),
            args={"branch": branch, "site": site_of(branch)},
            origin=_origin(request),
        )
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse(_job_view(job))
        return RedirectResponse(f"/web/trip?{urlencode({'branch': branch, 'tab': 'find'})}", 303)

    @router.get("/trip/check")
    async def visit_check_status(request: Request, user: User, branch: str = "") -> Response:
        branch = branch or request.session.get("visit_branch", "")
        return JSONResponse(_job_view(_jobs(request).get("wish:" + site_key(branch))) or {})

    @router.post("/trip/bag", dependencies=[CSRF])
    @friendly
    async def trip_bag(
        request: Request,
        user: User,
        service: Service,
        branch: Annotated[str, Form()],
        key: Annotated[str, Form()] = "",
        clear: Annotated[bool, Form()] = False,
        put: Annotated[str, Form()] = "",
    ) -> Response:
        """Tick a loan into (or out of) the bag for this trip; ``clear`` empties the bag.
        ``put`` = "in" / "out" sets the state (JS, undo); without it the key toggles."""
        key = key[:120]
        async with service.trip_lock(site_key(branch)):
            bag = [] if clear else await _trip_bag(service, branch)
            if key:
                want = (key not in bag) if put not in ("in", "out") else put == "in"
                if key in (await _trip_keep(service, branch))["keep"]:
                    want = False
                bag = [k for k in bag if k != key] + ([key] if want else [])
            bag = bag[:300]
            await service.store.cache_put(_trip_cache_key(branch), bag, TRIP_TTL)
        if "application/json" in request.headers.get("accept", ""):  # in-place toggle (JS)
            return JSONResponse(await _bag_state(service, branch, bag, key))
        anchor = f"#loan-{quote(key)}" if key else ""
        return RedirectResponse(
            f"/web/trip?{urlencode({'branch': branch, 'tab': 'return'})}{anchor}", 303
        )

    @router.post("/trip/keep", dependencies=[CSRF])
    @friendly
    async def trip_keep(
        request: Request,
        user: User,
        service: Service,
        branch: Annotated[str, Form()],
        key: Annotated[str, Form()],
        put: Annotated[str, Form()] = "in",
    ) -> Response:
        """A loan stays home on this trip (``put=in``, to renew it) or goes back to the
        ones still to find (``put=out``)."""
        key = key[:120]
        async with service.trip_lock(site_key(branch)):
            state = await _trip_keep(service, branch)
            state["keep"] = [k for k in state["keep"] if k != key]
            state["results"].pop(key, None)
            if put == "in":
                state["keep"].append(key)
                bag = [k for k in await _trip_bag(service, branch) if k != key]
                await service.store.cache_put(_trip_cache_key(branch), bag, TRIP_TTL)
            await _trip_keep_put(service, branch, state)
        return RedirectResponse(f"/web/trip?{urlencode({'branch': branch, 'tab': 'return'})}", 303)

    @router.post("/trip/renew", dependencies=[CSRF])
    @friendly
    async def trip_renew(
        request: Request, user: User, service: Service, branch: Annotated[str, Form()]
    ) -> Response:
        """Renew everything that stays home on this trip, one VÖBB renewal per card.
        Renewed loans stay home; the others go back to "still to find" with the reason.

        Two locks: the renew lock (one renewal run per library at a time, so a second click
        finds the loans already renewed) is held throughout; the bag lock only for reading
        and writing the trip state, never during the VÖBB requests - bag ticks made while
        the renewal runs go through at once."""
        back = RedirectResponse(f"/web/trip?{urlencode({'branch': branch, 'tab': 'return'})}", 303)
        site = site_key(branch)
        async with service.trip_lock(f"renew:{site}"):
            async with service.trip_lock(site):
                state = await _trip_keep(service, branch)
            keep = set(state["keep"])
            todo: dict[str, list[Any]] = {}
            for p in await _people(service):
                for loan in p.get("loans", []):
                    k = _loan_key(loan)
                    if k in keep and loan.barcode and not state["results"].get(k, {}).get("ok"):
                        todo.setdefault(p["name"], []).append(loan)
            if not todo:
                flash(request, _("Nothing to renew."), "warn")
                return back
            outcome: dict[str, dict[str, Any]] = {}
            for name, loans in todo.items():
                if not service.settings.allow_renew_for(name):
                    for loan in loans:
                        outcome[_loan_key(loan)] = {
                            "ok": False,
                            "message": _("Renewing is switched off for this card."),
                        }
                    continue
                try:
                    results = await service.renew(
                        [loan.barcode for loan in loans], name, dry_run=False
                    )
                except VoebbError as err:
                    for loan in loans:
                        outcome[_loan_key(loan)] = {"ok": False, "message": str(err)[:200]}
                    continue
                by_barcode = {r.barcode: r for r in results}
                for loan in loans:
                    r = by_barcode.get(loan.barcode)
                    outcome[_loan_key(loan)] = {
                        "ok": bool(r and r.success),
                        "message": (r.message if r else _("VÖBB did not answer for this item."))[
                            :200
                        ],
                    }
                log.info(
                    "web trip renew by %s for %s: %d/%d",
                    user.get("sub"),
                    name,
                    sum(r.success for r in results),
                    len(loans),
                )
            failed = {k for k, r in outcome.items() if not r["ok"]}
            async with service.trip_lock(site):  # the state as it is now: ticks may have come in
                state = await _trip_keep(service, branch)
                state["results"].update(outcome)
                state["keep"] = [k for k in state["keep"] if k not in failed]  # these go back
                await _trip_keep_put(service, branch, state)
        ok = len(outcome) - len(failed)
        if failed:
            flash(
                request,
                _(
                    "{ok} renewed and can stay home; {bad} could not be renewed - pack them.",
                    ok=ok,
                    bad=len(failed),
                ),
                "warn",
            )
        else:
            flash(
                request,
                ngettext(
                    "{n} renewed - it can stay home.", "{n} renewed - they can stay home.", ok
                ),
                "ok",
            )
        return back

    @router.get("/cover/{isbn}")
    async def cover(request: Request, user: User, isbn: str, missing: str = "") -> Response:
        """A cover image; unknown ones get a placeholder, or 404 with ?missing=404 (cards
        that show the title instead: the <img> removes itself on error)."""
        found = await cover_service.image(isbn) if (cover_service := _covers(request)) else None
        if found is None:
            if missing == "404":
                return Response(status_code=404, headers=NO_COVER_CACHE)
            return Response(PLACEHOLDER, media_type="image/svg+xml", headers=NO_COVER_CACHE)
        data, content_type = found
        return Response(data, media_type=content_type, headers=COVER_CACHE)

    @router.post("/refresh", dependencies=[CSRF])
    @friendly
    async def refresh(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        next: Annotated[str, Form()] = "/web/cards",
    ) -> Response:
        fetched = await service.account(account, refresh=True)
        flash(
            request,
            f"{service.display_name(service.resolve(account))}: "
            + translate_generated(fetched.describe()),
        )
        return RedirectResponse(_safe_next(next), 303)

    async def renew_context(request: Request, service: VoebbService, name: str) -> dict:
        """Loans of the card (cover, author, media by barcode) and the household's cards
        for the switcher on the renew pages - cached data only."""
        people = await _people(service)
        loans = {
            loan.barcode: loan
            for p in people
            if p["name"] == name
            for loan in p.get("loans", [])
            if loan.barcode
        }
        covers: dict[str, str] = {}
        if service.settings.covers_enabled and (cover_service := _covers(request)):
            covers = await cover_service.cover_keys(list(loans.values()))
        return {
            "account": name,
            "display_name": service.display_name(name),
            "person": next((p for p in people if p["name"] == name), {}),
            "loans": loans,
            "covers": covers,
            "cards": [p for p in people if p.get("loans")],
            "allowed": service.settings.allow_renew_for(name),
        }

    @router.post("/renew/check", dependencies=[CSRF])
    @friendly
    async def renew_check(
        request: Request, user: User, service: Service, account: Annotated[str, Form()]
    ) -> Response:
        name = service.resolve(account)
        results = await service.renew(None, name, dry_run=True)
        return render(
            request, "renew.html", results=results, **await renew_context(request, service, name)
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
            flash(request, _("Nothing selected - no loans were renewed."), "warn")
            return RedirectResponse("/web/", 303)
        before = {loan.barcode: loan.due_date for loan in (await service.account(name)).data.loans}
        results = await service.renew(barcodes, name, dry_run=False)
        ok = sum(r.success for r in results)
        log.info("web renew by %s for %s: %d/%d", user.get("sub"), name, ok, len(results))
        rows = [
            {
                "barcode": r.barcode,
                "title": r.title,
                "old": before[r.barcode].isoformat() if before.get(r.barcode) else "",
                "due": r.due_date.isoformat() if r.due_date else "",
                "ok": r.success,
                "message": r.message[:200],
            }
            for r in results
        ]
        # shown by GET /web/renew (POST, then redirect: a reload never renews again)
        await service.store.cache_put(
            f"renewed:{name}", {"at": time.time(), "rows": rows}, RENEW_RESULT_TTL
        )
        return RedirectResponse(f"/web/renew?{urlencode({'account': name})}", 303)

    @router.get("/renew", response_class=HTMLResponse)
    @friendly
    async def renew_result(
        request: Request, user: User, service: Service, account: str = ""
    ) -> Response:
        """What the last renewal of this card did: renewed (new due date) / must go back."""
        name = service.resolve(account)
        entry = await service.store.cache_get(f"renewed:{name}")
        if entry is None or not entry.fresh or not isinstance(entry.value, dict):
            return RedirectResponse("/web/", 303)
        rows = [
            {
                **row,
                "old": date.fromisoformat(row["old"]) if row.get("old") else None,
                "due": date.fromisoformat(row["due"]) if row.get("due") else None,
            }
            for row in entry.value.get("rows", [])
        ]
        context = await renew_context(request, service, name)
        names = [p["name"] for p in context["cards"]]
        later = names[names.index(name) + 1 :] if name in names else names
        return render(
            request,
            "renew.html",
            done=rows,
            done_at=datetime.fromtimestamp(entry.value.get("at", 0), hours.BERLIN),
            next_card=later[0] if later else "",
            **context,
        )

    @router.get("/search", response_class=HTMLResponse)
    @friendly
    async def search(
        request: Request,
        user: User,
        service: Service,
        q: str = "",
        format: str = "",
        view: str = "",
        shelf: str = "",
        pages: int = 1,
        part: str = "",
    ) -> Response:
        """Catalogue search. ``pages``: result pages of 22 ("Show more" adds one; htmx
        appends only the new rows with ``part=more``, without JS it is a plain link).
        ``shelf=1``: only titles on the shelf at the "For" person's libraries."""
        if view in ("list", "cards"):
            request.session["search_view"] = view  # remembered for this browser session
        view = request.session.get("search_view", "list")
        who = _who(request, service)
        pages = service._search_pages(pages)
        shelf_branches = service.reader_branches(who)
        shelf = "1" if shelf == "1" and shelf_branches else ""
        more_part = part == "more" and bool(request.headers.get("HX-Request"))
        results = None
        as_of = None
        shelf_info: dict[str, Any] | None = None
        more = False
        more_cost = 0
        pages_of: list[int] = []
        splits: dict[str, Any] = {}
        error = ""
        if len(q.strip()) >= 2:
            fmts = (
                [Format[format.upper()]] if format and format.upper() in Format.__members__ else []
            )
            try:
                if shelf:
                    shelf_info = await _shelf_search(request, service, who, q, fmts, pages)
                    results, as_of = shelf_info["results"], shelf_info["as_of"]
                    pages_of, more = shelf_info["pages_of"], shelf_info["more"]
                    splits = shelf_info["splits"]
                else:
                    fetched = await service.search(q, fmts, limit=PAGE_SIZE * pages, pages=pages)
                    results, as_of = fetched.data, fetched.describe()
                    pages_of = [_page_of(r.position) for r in results]
                    more = len(results) >= PAGE_SIZE * pages
            except (TrafficLimited, VoebbError) as err:
                if not more_part:
                    raise
                error = (
                    _("VÖBB is not being asked right now: {reason}.", reason=err)
                    if isinstance(err, TrafficLimited)
                    else _("VÖBB request failed: {reason}", reason=f"{type(err).__name__}: {err}")
                )
            more = more and pages < service.settings.search_max_pages
            if more:
                scopes = shelf_info["checked"] if shelf_info else []
                more_cost = await _more_cost(service, q, fmts, pages, scopes)
        # rows already on the page before this "Show more" (htmx appends the rest)
        offset = sum(p < pages for p in pages_of) if more_part else 0
        context = {
            "q": q,
            "format": format,
            "shelf": shelf,
            "shelf_branches": shelf_branches,
            "shelf_info": shelf_info,
            "pages": pages,
            "more": more,
            "more_cost": more_cost,
            "offset": offset,
            "error": error,
            "results": results,
            "as_of": as_of,
            "view": view,
            "wished": {e.item_id for e in await service.wishlist(who)},
            "readlog": await _readlog(service),
            "splits_by_item": {
                **await _cached_splits(service, (results or [])[offset:], who, _places(request).km),
                **splits,
            },
        }
        if more_part:
            return render(request, "_search_more.html", **context)
        return render(
            request,
            "search.html",
            formats=[f.name.lower() for f in Format],
            format_chips=_format_chips(),
            other_formats=[f.name.lower() for f in Format if f.name.lower() not in MAIN_FORMATS],
            **context,
        )

    @router.get("/item/{item_id}", response_class=HTMLResponse)
    @friendly
    async def item(
        request: Request,
        user: User,
        service: Service,
        item_id: str,
        account: Annotated[str, Query()] = "",
        copies: str = "",
    ) -> Response:
        who = _who(request, service)
        # the plan and "your libraries" are for the "For" person's card unless one is picked
        name = service.resolve(account or service.reader_card(who))
        fetched, options = await service.pickup_plan(item_id, name)
        detail = fetched.data
        branches = service.settings.branches_for(name)
        places = _places(request)
        split = split_available(detail.available_branches, branches, places.km)
        return render(
            request,
            "item.html",
            item=detail,
            as_of=fetched.describe(),
            account=name,
            options=options,
            branches=branches,
            here_split=split,
            show_all=copies == "all" or not branches,
            copy_rows=_copy_rows(detail, branches, places, copies == "all"),
            n_branches=len({c.branch for c in detail.copies}),
            magazin=service.magazin_copy(detail),
            # "Plan a visit": the nearest library with a copy on the shelf (yours first)
            visit_branch=(split.mine or split.other or ("",))[0],
            wished={e.item_id for e in await service.wishlist(who)},
            readlog=await _readlog(service),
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
        language: str = "",
        part: str = "",
    ) -> Response:
        """Book search in DNB / Open Library - costs no VÖBB requests. ``part=strip``
        renders only the cover strip (the book page's "More like this")."""
        q, author, subject, similar = (
            " ".join(v.split())[:200] for v in (q, author, subject, similar)
        )
        language = language if language in BOOK_LANGUAGES else ""
        discovery = _discovery(request)
        results = None
        if similar:
            results = [
                d.book
                for d in await discovery.discover(
                    similar_to_isbn=similar, limit=12, check_voebb=False, language=language
                )
            ]
        elif q or author or subject:
            results = await discovery.search_books(
                query=q, author=author, subject=subject, language=language, limit=20
            )
        followed = [(r.id, r.name, await discovery.followed(r.id)) for r in service.readers]
        follows: dict[str, list[tuple[str, str]]] = {}  # author -> readers following them
        for reader_id, reader_name, authors in followed:
            for a in authors:
                follows.setdefault(a["name"], []).append((reader_id, reader_name))
        if part == "strip":  # "More like this" on the book page (htmx, metadata only)
            return render(request, "_more_like.html", results=results or [])
        return render(
            request,
            "discover.html",
            follows=follows,
            q=q,
            author=author,
            subject=subject,
            similar=similar,
            language=language,
            book_languages=BOOK_LANGUAGES,
            results=results,
            followed=followed,
            readlog=await _readlog(service) if results else None,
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
            raise ValueError(_("Give an ISBN or a title."))
        found = await _discovery(request).find_in_voebb(
            isbn=isbn, title=title[:200], author=author[:200], refresh=refresh
        )
        if found is None:
            raise ValueError(_("No such book found."))
        service = _service(request)
        preferred = service.reader_branches(_who(request, service))
        where: dict[str, Any] = {}
        for match in [m for m in found.voebb.matches if m.available and m.item_id][
            :BOOK_ITEM_CHECKS
        ]:
            try:
                item = (await service.item(match.item_id)).data  # 2 requests, cached 30 min
            except (TrafficLimited, VoebbError) as err:
                log.info("book page: item %s not opened: %s", match.item_id, err)
                break
            where[match.item_id] = split_available(
                item.available_branches, preferred, _places(request).km
            )
        who = _who(request, service)
        return render(
            request,
            "book.html",
            book=found.book,
            voebb=found.voebb,
            # every VÖBB version of the work: printed books first, then CD, eBook, DVD ...
            versions=sorted(
                found.voebb.matches, key=lambda m: (not is_print(m), m.media_type.casefold())
            ),
            is_print=is_print,
            wished={e.item_id for e in await service.wishlist(who)},
            where_by_item=where,
            readlog=await _readlog(service),
            following={a["name"] for a in await _discovery(request).followed(who)},
        )

    @router.get("/series", response_class=HTMLResponse)
    @friendly
    async def series(
        request: Request,
        user: User,
        service: Service,
        name: str = "",
        author: str = "",
        check: bool = False,
    ) -> Response:
        """A series' volumes for the selected person: on loan, on the shelf at their
        libraries, elsewhere, lent, not in VÖBB. Without ``check`` only free data is used
        (metadata + loans + what is cached); "Check VÖBB" spends ~5 requests per volume."""
        who = _who(request, service)
        overview = None
        if name.strip():
            overview = await _discovery(request).series_overview(
                series=name.strip()[:120],
                author=author.strip()[:120],
                account=who,
                max_checks=None if check else 0,
            )
        missing = [v for v in (overview.volumes if overview else []) if v.status != "on_loan"]
        readlog = await _readlog(service)
        marks = _series_marks(overview, who, readlog, await service.wishlist(who))
        return render(
            request,
            "series.html",
            readlog=readlog,
            marks=marks,
            wish_all=_wish_all(overview, marks),
            name=name,
            author=author,
            overview=overview,
            missing=missing,
            unchecked=sum(v.status == "not_checked" for v in missing),
            cap=service.settings.series_voebb_checks,
        )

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
            raise ValueError(_("Give an author's name."))
        account = service.resolve_reader(account)
        await _discovery(request).follow(name, account)
        flash(
            request,
            _(
                "{person} now follows {author}: new titles are announced weekly.",
                person=service.display_name(account),
                author=name,
            ),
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
        account = service.resolve_reader(account)
        await _discovery(request).unfollow(name, account)
        flash(
            request,
            _(
                "{person} no longer follows {author}.",
                person=service.display_name(account),
                author=name,
            ),
        )
        return RedirectResponse("/web/discover", 303)

    # ------------------------------------------------------------- Magazin orders

    @router.get("/order", response_class=HTMLResponse)
    @friendly
    async def order_page(
        request: Request,
        user: User,
        service: Service,
        item_id: str,
        account: str = "",
        branch: str = "",
        next: str = "/web/wishlist",
    ) -> Response:
        """Confirm a free Magazin order (to the pickup shelf of the copy's own library).
        Built from cached data: no VÖBB request until "Order" is pressed."""
        card = service.reader_card(account) if account in service.readers_by_id else account
        try:
            plan = await service.order_magazin(item_id, card, branch, dry_run=True)
        except ActionNotAllowed as err:
            flash(request, translate_generated(str(err)), "warn")
            return RedirectResponse(_safe_next(next), 303)
        wishers = [e.account for e in await service.wishlist("all") if e.item_id == item_id]
        return render(
            request,
            "order.html",
            # opened from the Find tab as a dialog (htmx): only the sheet
            block="sheet" if request.headers.get("HX-Request") else None,
            plan=plan,
            detail=await service.peek_item(item_id),
            wishers=list(dict.fromkeys(wishers)),
            cards=[
                (n, service.display_name(n), service.settings.allow_order_for(n))
                for n in service.account_names
            ],
            branch=branch,
            next=_safe_next(next),
            max_orders=service.settings.max_orders_per_day,
            section=lambda name: short_name(name) if is_site(name) else "",
        )

    @router.post("/order", dependencies=[CSRF])
    @friendly
    async def order_place(
        request: Request,
        user: User,
        service: Service,
        item_id: Annotated[str, Form()],
        account: Annotated[str, Form()],
        branch: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/web/wishlist",
    ) -> Response:
        """Place the order: one VÖBB order flow, the final step sent once (never retried)."""
        try:
            done = await service.order_magazin(item_id, account, branch, dry_run=False)
        except ActionNotAllowed as err:
            flash(request, translate_generated(str(err)), "warn")
            return RedirectResponse(_safe_next(next), 303)
        log.info("web magazin order by %s on %s: %s", user.get("sub"), done["account"], item_id)
        if done["verified"]:
            flash(
                request,
                _(
                    "Ordered: {title} - it will wait on the pickup shelf at {place} ({who}).",
                    title=done["title"],
                    place=short_name(done["pickup"]),
                    who=service.display_name(done["account"]),
                ),
                "ok",
            )
        else:
            flash(
                request,
                _(
                    "The order for {title} was sent, but VÖBB's answer was unclear - please check the account on voebb.de before ordering again.",
                    title=done["title"],
                ),
                "warn",
            )
        return RedirectResponse(_safe_next(next), 303)

    @router.get("/wishlist", response_class=HTMLResponse)
    @friendly
    async def wishlist(
        request: Request,
        user: User,
        service: Service,
        view: str = "",
        reader: str = "",
        status: str = "",
    ) -> Response:
        """Everyone's wishes, grouped by reader; filters by reader and status. 0 requests
        (cached item pages only). While "Check now" runs, js/wishlist.js reloads this page
        and swaps its ``#wl-live`` part (check status, filters, list) in."""
        if view in ("list", "cards"):
            request.session["wishlist_view"] = view  # remembered for this browser session
        view = request.session.get("wishlist_view", "list")
        reader = reader if reader in service.readers_by_id else ""
        status = status if status in WISH_FILTERS else ""
        entries = await service.wishlist("all")
        formats = await _wish_formats(_discovery(request), entries)
        rows = []
        for e in entries:
            item = None if e.pending else await service.peek_item(e.item_id)
            rows.append(_wish_row(service, e, item, service.reader_branches(e.account)))
        rows = _series_order(rows)
        await _game_covers(request, rows)
        mine = [r for r in rows if not reader or r["entry"].account == reader]
        counts = {f: sum(r["status"] in WISH_FILTERS[f] for r in mine) for f in WISH_FILTERS}
        shown = [r for r in mine if not status or r["status"] in WISH_FILTERS[status]]
        by_person = [
            (r.id, r.name, [row for row in shown if row["entry"].account == r.id])
            for r in service.readers
        ]
        checked = [e.last_checked_at for e in entries if e.last_checked_at]
        times = [r["entry"].last_checked_at or 0 for r in mine if not r["entry"].pending]
        return render(
            request,
            "wishlist.html",
            check_job=_job_view(_jobs(request).get(_wish_check_key(reader))),
            oldest_check=_ago(min(t for t in times if t)) if any(times) else "",
            never_checked=sum(1 for t in times if not t),
            wish_checks=WISH_CHECKS,
            by_person=by_person,
            rows=shown,
            total=len(entries),
            counts=counts,
            reader=reader,
            filter=status,
            view=view,
            formats=formats,
            last_check=_ago(max(checked)) if checked else "",
            n_readers=len({e.account for e in entries}),
        )

    @router.post("/wishlist/check", dependencies=[CSRF])
    @friendly
    async def wishlist_check(
        request: Request,
        user: User,
        service: Service,
        reader: Annotated[str, Form()] = "",
        status: Annotated[str, Form()] = "",
    ) -> Response:
        """Ask VÖBB now about the shown wishes (the reader filter), in the background: one
        item page per record (ITEM_COST requests), the ones checked longest ago first, at
        most WISH_CHECKS and what the daily budget allows. A second click joins the running
        job. The page polls GET /web/wishlist/check and swaps the list in; without JS this
        redirects back and the page shows the progress and the last check times."""
        reader = reader if reader in service.readers_by_id else ""
        key = _wish_check_key(reader)
        jobs = _jobs(request)
        job = jobs.get(key)
        if not (job and job.running):
            wishes = [e for e in await service.wishlist("all") if not reader or e.account == reader]
            groups, wanted, limited = _wish_check_plan(service, wishes)
            result = {"wanted": wanted, "new": 0, "errors": 0, "limited": limited}

            async def work(job: Job) -> None:
                await _wish_check_work(service, groups, job)

            job = await jobs.submit(
                "check_wishes",
                work,
                key=key,
                total=len(groups),
                args={"reader": reader or "all"},
                account=reader,
                result=result,
                origin=_origin(request),
            )
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse(_job_view(job))
        status = status if status in WISH_FILTERS else ""
        return RedirectResponse(
            f"/web/wishlist?{urlencode({'reader': reader, 'status': status})}", 303
        )

    @router.get("/wishlist/check")
    async def wishlist_check_status(request: Request, user: User, reader: str = "") -> Response:
        return JSONResponse(_job_view(_jobs(request).get(_wish_check_key(reader))) or {})

    @router.post("/wishlist/editions", dependencies=[CSRF])
    @friendly
    async def wishlist_editions(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        item_id: Annotated[str, Form()],
    ) -> Response:
        """Look up the other VÖBB versions of a wish (one catalogue search, cached)."""
        entry = await _wish(service, account, item_id)
        found = await _discovery(request).find_editions(entry)
        books = [o for o in found if o["print"] and o["item_id"] != item_id]
        flash(
            request,
            ngettext("{n} printed edition found.", "{n} printed editions found.", len(books))
            if books
            else _("No printed edition at VÖBB."),
            "ok" if books else "warn",
        )
        return RedirectResponse("/web/wishlist", 303)

    @router.post("/wishlist/switch", dependencies=[CSRF])
    @friendly
    async def wishlist_switch(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        item_id: Annotated[str, Form()],
        to: Annotated[str, Form()],
    ) -> Response:
        """Point a wish at another version of the same work (e.g. the book instead of the
        audiobook CD), keeping the person, note and libraries. Only to a version found for
        this wish - never an arbitrary record."""
        entry = await _wish(service, account, item_id)
        discovery = _discovery(request)
        known = await discovery.editions(item_id) or []
        if not any(o["item_id"] == to for o in known):
            raise ValueError(_("That edition is not one of this wish's editions."))
        store = service.store
        await store.wishlist_add(
            entry.account,
            to,
            title=entry.title,
            author=entry.author,
            note=entry.note,
            branches=entry.branches,
            series=entry.series,
            series_number=entry.series_number,
            added_at=entry.added_at,
        )
        await store.wishlist_remove(entry.account, item_id)
        await store.cache_put(  # the new record knows the same editions
            f"meta:editions:{to}", known, service.settings.ttl_metadata
        )
        flash(request, _("'{title}': now watching the book.", title=entry.title or to), "ok")
        return RedirectResponse("/web/wishlist", 303)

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
        series: Annotated[str, Form()] = "",
        series_number: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "",
        look: Annotated[str, Form()] = "",
    ) -> Response:
        name = service.resolve_reader(account)
        await service.wishlist_add(  # alert only for the person's own libraries
            item_id,
            name,
            title=title,
            author=author,
            branches=service.reader_branches(name),
            series=series[:200],
            series_number=_volume_no(series_number),
        )
        if request.headers.get("HX-Request"):  # the ♡ swaps itself for "Watching"
            return _wish_swap(request, look, item_id=item_id, title=title, author=author)
        flash(
            request,
            _(
                "Watching '{title}' for {person}.",
                title=title or item_id,
                person=service.display_name(name),
            ),
            "ok",
        )
        if next:
            return RedirectResponse(_safe_next(next), 303)
        return RedirectResponse(f"/web/item/{quote(item_id)}?account={quote(name)}", 303)

    @router.post("/wishlist/book", dependencies=[CSRF])
    @friendly
    async def wishlist_add_book(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        isbn: Annotated[str, Form()] = "",
        title: Annotated[str, Form()] = "",
        author: Annotated[str, Form()] = "",
        series: Annotated[str, Form()] = "",
        series_number: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/web/wishlist",
        look: Annotated[str, Form()] = "",
    ) -> Response:
        """Wish for a book straight from Discover: its VÖBB record is looked up in the
        background right away (one catalogue search, background budget)."""
        name = service.resolve_reader(account)
        entry = await service.wishlist_add_book(
            name,
            isbn=isbn.strip()[:20],
            title=title[:300],
            author=author[:200],
            branches=service.reader_branches(name),
            series=series[:200],
            series_number=_volume_no(series_number),
        )
        _jobs(request).run(_resolve_soon(_discovery(request), entry), name="resolve-wish")
        if request.headers.get("HX-Request"):
            return _wish_swap(request, look, isbn=isbn, title=title, author=author)
        flash(
            request,
            _(
                "'{title}' is on {person}'s wishlist - looking it up in VÖBB.",
                title=title or isbn,
                person=service.display_name(name),
            ),
            "ok",
        )
        return RedirectResponse(_safe_next(next), 303)

    @router.post("/read", dependencies=[CSRF])
    @friendly
    async def read_toggle(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        item_id: Annotated[str, Form()] = "",
        isbn: Annotated[str, Form()] = "",
        title: Annotated[str, Form()] = "",
        author: Annotated[str, Form()] = "",
        undo: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/web/discover",
    ) -> Response:
        """✓ Read: mark a book as read by this person (Search, Discover, book page), or
        undo the mark. Shown as a notice wherever the book turns up again."""
        name = service.resolve_reader(account)
        person = service.display_name(name)
        if undo:
            await service.store.read_unmark(name, undo)
            flash(request, _("'{title}' is no longer marked as read.", title=title or isbn))
        else:
            await _mark_read(
                service, name, _me(request), item_id=item_id, isbn=isbn, title=title, author=author
            )
            flash(
                request,
                _("'{title}' marked as read for {person}.", title=title or isbn, person=person),
                "ok",
            )
        return RedirectResponse(_safe_next(next), 303)

    @router.post("/wishlist/bulk", dependencies=[CSRF])
    @friendly
    async def wishlist_bulk(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        kind: Annotated[str, Form()] = "item",
        pick: Annotated[list[str], Form()] = [],  # noqa: B006 - FastAPI default
        next: Annotated[str, Form()] = "/web/wishlist",
        do: Annotated[str, Form()] = "wish",
    ) -> Response:
        """Ticked results of Search (kind=item: catalogue ids, no request) or Discover
        (kind=book: placeholders, looked up one by one in the background, capped)."""
        name = service.resolve_reader(account)
        branches = service.reader_branches(name)
        have = {e.item_id for e in await service.wishlist(name)}
        picks = []
        for raw in pick:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if isinstance(data, dict):
                keys = ("id", "isbn", "title", "author", "series", "no")
                picks.append({k: str(data.get(k) or "") for k in keys})
        if do == "read":  # mark the ticked books as read: local only, no request, no cap
            marked = 0
            for p in picks:
                if p["id"] or p["isbn"] or p["title"]:
                    marked += await _mark_read(
                        service,
                        name,
                        _me(request),
                        item_id=p["id"],
                        isbn=p["isbn"],
                        title=p["title"],
                        author=p["author"],
                    )
            flash(
                request,
                ngettext(
                    "{n} title marked as read for {person}.",
                    "{n} titles marked as read for {person}.",
                    marked,
                    person=service.display_name(name),
                ),
                "ok",
            )
            return RedirectResponse(_safe_next(next), 303)
        added: list[Any] = []
        skipped = 0
        capped = 0
        for p in picks:
            series = {"series": p["series"][:200], "series_number": _volume_no(p["no"])}
            if kind == "book" and not p["id"].strip():
                key = pending_key(isbn=p["isbn"].strip(), title=p["title"], author=p["author"])
                if not (p["isbn"] or p["title"]) or key in have:
                    skipped += 1
                    continue
                if len(added) >= BULK_DISCOVER_MAX:
                    capped += 1
                    continue
                entry = await service.wishlist_add_book(
                    name,
                    isbn=p["isbn"].strip()[:20],
                    title=p["title"][:300],
                    author=p["author"][:200],
                    branches=branches,
                    **series,
                )
            else:  # a catalogue record (Search; Series volumes already checked): no request
                item_id = p["id"].strip()
                if not item_id or item_id in have:
                    skipped += 1
                    continue
                entry = await service.wishlist_add(
                    item_id,
                    name,
                    title=p["title"][:300],
                    author=p["author"][:200],
                    branches=branches,
                    **series,
                )
            have.add(entry.item_id)
            added.append(entry)
        if pending := [e for e in added if e.pending]:
            _jobs(request).run(
                _resolve_in_turn(_discovery(request), pending), name="resolve-wishes"
            )
        person = service.display_name(name)
        message = ngettext(
            "{n} title added to {person}'s wishlist.",
            "{n} titles added to {person}'s wishlist.",
            len(added),
            person=person,
        )
        if skipped:
            message += " " + ngettext("{n} was already on it.", "{n} were already on it.", skipped)
        if capped:
            message += " " + ngettext(
                "{n} more left out: at most {max} at once from Discover.",
                "{n} more left out: at most {max} at once from Discover.",
                capped,
                max=BULK_DISCOVER_MAX,
            )
        flash(request, message, "ok" if added and not capped else "warn")
        return RedirectResponse(_safe_next(next), 303)

    # ------------------------------------------------- games (docs/GAMES.md)

    @router.get("/games", response_class=HTMLResponse)
    @friendly
    async def games_page(
        request: Request,
        user: User,
        service: Service,
        branch: str = "",
        platform: str = "",
        all: str = "",
        q: str = "",
        live: bool = False,
    ) -> Response:
        """The games index (0 requests), filtered by library, platform, on the shelf and a
        title search. Nothing found + "Search VÖBB" = one live catalogue search for console
        games (cached) plus the item pages of the first hits (where they stand)."""
        games = _games(request)
        show_all = bool(all)
        q = " ".join(q.split())[:80]
        index = await games.list_games(
            platform, available_only=not show_all, branch=branch, query=q
        )
        titles = group_titles(index["games"])
        await games.add_copies(titles)
        for g in titles:
            g["game"], g["cover"] = (g["title"], g["platform"]), ""
        await _game_covers(request, titles)  # IGDB (cached; new ones in the background)
        catalogue: list[dict[str, Any]] | None = None
        if live and len(q) >= 2 and not titles:
            catalogue = await _live_games(service, q)
        everything = await games.list_games(platform)  # header counts, "Watching" (0 requests)
        if branch:  # the branch list in the header always shows every indexed library
            index["branches"] = everything["branches"]
        for b in index["branches"]:
            b["ago"] = _ago(b["scanned_ts"]) if b.get("scanned_ts") else ""
        who = _who(request, service)
        wishes = await service.wishlist(who)
        wished = {e.item_id for e in wishes}
        by_id = {g["item_id"]: g for g in everything["games"]}
        watching = [(e, by_id[e.item_id]) for e in wishes if e.item_id in by_id]
        configured = list(service.settings.game_platforms)
        platforms = [(c, platform_label(c)) for c in configured]
        shown = [platform] if platform else configured
        return render(
            request,
            "games.html",
            index=index,
            branch=branch,
            platform=platform,
            platforms=platforms,
            platform_names=", ".join(platform_label(c) for c in shown),
            show_all=show_all,
            wished=wished,
            watching=watching,
            n_games=len(everything["games"]),
            n_shelf=sum(bool(g["available_at"]) for g in everything["games"]),
            titles=titles,
            q=q,
            catalogue=catalogue,
            covers={g["ean"] for g in index["games"] if g["ean"] and games.has_cover(g["ean"])},
            igdb_credit=bool((cs := _covers(request)) and cs.games_enabled),
        )

    @router.get("/game-cover/{ean}")
    async def game_cover(request: Request, user: User, ean: str) -> Response:
        data = _games(request).cover(ean)
        if data is None:
            return Response(PLACEHOLDER, media_type="image/svg+xml", headers=NO_COVER_CACHE)
        return Response(data, media_type=sniff_image(data), headers=COVER_CACHE)

    @router.post("/games/refresh", dependencies=[CSRF])
    @friendly
    async def games_refresh(
        request: Request, user: User, branch: Annotated[str, Form()] = ""
    ) -> Response:
        try:
            result = await _games(request).refresh(branch)
        except (ActionNotAllowed, TrafficLimited) as err:
            flash(request, _("Not rescanned: {reason}", reason=err), "warn")
        else:
            flash(
                request,
                ngettext(
                    "{branch}: {n} game found.",
                    "{branch}: {n} games found.",
                    result["games"],
                    branch=short_name(result["branch"]),
                ),
                "ok",
            )
        return RedirectResponse(f"/web/games?{urlencode({'branch': branch})}", 303)

    @router.get("/libraries", response_class=HTMLResponse)
    async def libraries(
        request: Request,
        user: User,
        service: Service,
        view: str = "",
        open: bool = False,
        mine: bool = False,
    ) -> Response:
        """All VÖBB branches by distance from home, with opening hours (today and the week)
        and a map. Bundled data - no requests. Filters: ``open`` now, ``mine`` (★)."""
        if view in ("list", "map"):
            request.session["libraries_view"] = view
        view = request.session.get("libraries_view", "list")
        who = _who(request, service)
        preferred = service.reader_branches(who)
        now = datetime.now(hours.BERLIN)
        rows = []
        for name, place, d in _places(request).all_by_distance():
            week, staffed = _weeks(place, now)
            state = branch_status(place, week, now)
            staff_state = branch_status(place, staffed, now, desk=True)
            rows.append(
                {
                    "name": name,
                    "short": short_name(name),
                    "place": place,
                    "km": d,
                    "fav": is_preferred(name, preferred),
                    "week": week,
                    "staffed": staffed,
                    "state": state,
                    # open, but nobody at the desk: self-service with the library card
                    "self_service": bool(
                        state and state.open_now and staff_state and not staff_state.open_now
                    ),
                    "today": hours.span_text(week.today(now)) if week else "",
                    "upcoming": _upcoming(place, now),
                }
            )
        total = len(rows)
        favs = [r for r in rows if r["fav"]]
        fav_open = sum(1 for r in favs if r["state"] and r["state"].open_now)
        if open:
            rows = [r for r in rows if r["state"] and r["state"].open_now]
        if mine:
            rows = [r for r in rows if r["fav"]]
        map_data = [
            {
                "lat": r["place"]["lat"],
                "lon": r["place"]["lon"],
                "name": r["name"],
                "short": r["short"],
                "fav": r["fav"],
                "open": bool(r["state"] and r["state"].open_now),
                "status": _hours_status(r["state"], now.weekday())
                if r["week"]
                else _("hours unknown"),
                "today": r["today"],
                "today_label": _("Today"),
                "self_service": _("self-service now - get in with your library card")
                if r["self_service"]
                else "",
                "distance": km_text(r["km"]),
                "address": r["place"].get("address", ""),
            }
            for r in rows
        ]
        return render(
            request,
            "libraries.html",
            rows=rows,
            view=view,
            open_only=open,
            mine=mine,
            total=total,
            fav_count=len(favs),
            fav_open=fav_open,
            now=now,
            selected=next((r for r in rows if r["fav"]), rows[0] if rows else None),
            home=_places(request).home,
            preferred=preferred,
            person=service.display_name(who),
            weekday=now.weekday(),
            days=hours.DAYS,
            map_data=map_data,
            directory=any(r["place"].get("hours_source") == "voebb.de" for r in rows),
            features=FEATURE_ICONS,
        )

    @router.get("/who")
    @friendly
    async def choose_person(
        request: Request, user: User, service: Service, account: str, next: str = "/web/discover"
    ) -> Response:
        """The person picker: remember whose wishlist the ♡ buttons add to."""
        request.session["who"] = service.resolve_reader(account)
        return RedirectResponse(_safe_next(next), 303)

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

    # ------------------------------------------- reading + readers (docs/READERS.md)

    @router.get("/reading", response_class=HTMLResponse)
    @friendly
    async def reading(request: Request, user: User, service: Service, reader: str = "") -> Response:
        """Returned loans waiting for "who read it?", and what each reader read."""
        shown = service.resolve_reader(reader) if reader else _who(request, service)
        pending = []
        for row in await service.store.returned_pending():  # games are left out there
            pending.append(row)
            readers = service.card_readers(row["account"])
            row["readers"] = readers or [_who(request, service)]
        cards = service.readers_by_id[shown].cards if shown in service.readers_by_id else []
        return render(
            request,
            "reading.html",
            pending=pending,
            shown=shown,
            marks=_read_sort(await service.store.read_marks(shown)),
            borrowed=borrowed_before(await _history(service), cards),
            several_cards=len(cards) > 1,
        )

    @router.post("/read/date", dependencies=[CSRF])
    @friendly
    async def read_date(
        request: Request,
        user: User,
        service: Service,
        account: Annotated[str, Form()],
        key: Annotated[str, Form()],
        read_on: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/web/reading",
    ) -> Response:
        """Reading page: when a book was read (day, month or year; empty clears it).
        htmx swaps the row in place; without JS it is a normal form post + redirect."""
        name = service.resolve_reader(account)
        found = [m for m in await service.store.read_marks(name) if m["key"] == key]
        if not found:
            raise ValueError(_("No such book found."))
        mark, error, value = found[0], "", ""
        try:
            value = parse_read_on(read_on)
        except ValueError as err:
            error = str(err)
        else:
            await service.store.set_read_on(name, key, value)
            mark = {**mark, "read_on": value}
        if request.headers.get("HX-Request"):
            return render(
                request,
                "_read_mark.html",
                m=mark,
                shown=name,
                here=_safe_next(next),
                date_error=error,
                typed=read_on if error else "",
            )
        title = mark["title"] or mark["isbn"] or mark["item_id"]
        if error:
            flash(request, error, "warn")
        elif value:
            flash(
                request, _("'{title}': read {date}.", title=title, date=read_on_text(value)), "ok"
            )
        else:
            flash(request, _("'{title}': date removed.", title=title))
        return RedirectResponse(_safe_next(next), 303)

    @router.post("/returned", dependencies=[CSRF])
    @friendly
    async def returned_review(
        request: Request,
        user: User,
        service: Service,
        card: Annotated[str, Form()],
        key: Annotated[str, Form()],
        reader: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/web/reading",
    ) -> Response:
        """A returned loan: who read it (marks it as read for them), or nobody."""
        row = await service.store.history_row(card, key)
        if row is None:
            raise ValueError(_("No such book found."))
        if reader:
            name = service.resolve_reader(reader)
            await _mark_read(
                service,
                name,
                _me(request),
                item_id=row.get("item_id") or "",
                isbn=row.get("isbn") or "",
                title=row["title"],
                author=row.get("author") or "",
            )
            await service.store.history_review(card, key, "read")
            flash(
                request,
                _(
                    "'{title}' marked as read for {person}.",
                    title=row["title"],
                    person=service.display_name(name),
                ),
                "ok",
            )
        else:
            await service.store.history_review(card, key, "skip")
        return RedirectResponse(_safe_next(next), 303)

    @router.post("/returned/skip-all", dependencies=[CSRF])
    @friendly
    async def returned_skip_all(request: Request, user: User, service: Service) -> Response:
        for row in await service.store.returned_pending(limit=1000):
            await service.store.history_review(row["account"], row["key"], "skip")
        return RedirectResponse("/web/reading", 303)

    @router.get("/readers", response_class=HTMLResponse)
    @friendly
    async def readers_page(request: Request, user: User, service: Service) -> Response:
        """The household: readers, the cards they borrow with, linked logins, and what each
        has (libraries from the first card, wishes, followed authors)."""
        wishes: dict[str, int] = {}
        for entry in await service.store.wishlist_all(None):
            wishes[entry.account] = wishes.get(entry.account, 0) + 1
        follows: dict[str, list[str]] = {}
        for row in await service.store.authors(None):
            follows.setdefault(row["account"], []).append(row["name"])
        rows = [
            {
                "id": r.id,
                "name": r.name,
                "cards": [c for c in r.cards if c in service.account_names],
                "sub": r.sub,
                "login_name": r.login_name,
                "branches": [short_name(b) for b in service.reader_branches(r.id)],
                "wishes": wishes.get(r.id, 0),
                "follows": follows.get(r.id, []),
                "tone": zlib.crc32(r.id.encode()) % 6,  # avatar colour, stable per reader
                "deletable": r.id not in service.account_names,
            }
            for r in service.readers
        ]
        return render(
            request,
            "readers.html",
            readers=rows,
            cards=[(n, service.display_name(n)) for n in service.account_names],
            default_card=service.display_name(service.settings.default_account),
            my_reader=service.reader_for_sub(user.get("sub")),
        )

    @router.post("/readers", dependencies=[CSRF])
    @friendly
    async def readers_change(
        request: Request,
        user: User,
        service: Service,
        do: Annotated[str, Form()],
        reader: Annotated[str, Form()] = "",
        name: Annotated[str, Form()] = "",
        cards: Annotated[list[str], Form()] = [],  # noqa: B006 - FastAPI default
    ) -> Response:
        """add / save (name + cards) / me (link my login) / unlink / delete."""
        if do == "add":
            if not name.strip():
                raise ValueError(_("Give a name."))
            await service.reader_create(name, cards)
            flash(request, _("{person} added.", person=name.strip()), "ok")
        elif do == "save":
            await service.reader_update(reader, name, cards)
        elif do == "me":
            if user.get("anonymous") or not user.get("sub"):
                raise ValueError(_("Log in to link a reader to your login."))
            await service.reader_link(reader, str(user["sub"]), str(user.get("name") or ""))
            request.session.pop("who", None)  # the picker follows the login again
        elif do == "unlink":
            await service.reader_link(reader, None)
        elif do == "delete":
            await service.reader_delete(reader)
        return RedirectResponse("/web/readers", 303)

    @router.get("/status", response_class=HTMLResponse)
    @friendly
    async def status(request: Request, user: User, service: Service) -> Response:
        gateway = await service.status()
        return render(
            request, "status.html", gateway=gateway, view=_status_view(settings, service, gateway)
        )

    @router.post("/status/canary", dependencies=[CSRF])
    @friendly
    async def run_canary(request: Request, user: User, service: Service) -> Response:
        """The daily check, now (~5 VÖBB requests)."""
        result = await service.canary()
        if result["ok"]:
            flash(request, _("Daily check passed."), "ok")
        else:
            flash(request, _("Daily check: {error}", error=result.get("error", "")), "warn")
        return RedirectResponse("/web/status", 303)

    return router


def install_web(app: FastAPI, settings: Settings, oauth: OAuth | None = None) -> None:
    """Mount the web app (only called when OIDC is configured). Tests pass ``oauth``."""
    if oauth is None and settings.oidc_enabled:
        oauth = make_oauth(settings)
    app.state.oauth = oauth
    app.include_router(build_router(settings, oauth))
    # bundled assets (Leaflet for the libraries map) - no CDN, nothing personal
    app.mount("/web/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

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
