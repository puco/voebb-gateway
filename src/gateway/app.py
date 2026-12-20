"""ASGI app: FastAPI (REST + /healthz) with the FastMCP app mounted at /mcp.

Wiring (all objects are created eagerly, IO happens in the lifespan):

    Settings -> Throttle -> VoebbClient per card ─┐   (one Throttle for all cards)
                Store, Notifier ──────────────────┴> VoebbService ─┬> REST router
    BookLookup (DNB, Open Library, Google) ─> DiscoveryService ┼> MCP tools
                                                              └> Poller

Gotcha: FastMCP's session manager lives in the *MCP app's* lifespan, and a
mounted sub-app's lifespan never runs on its own - so our lifespan enters it
explicitly. Forgetting this gives "Task group is not initialized" on connect.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import JSONResponse, RedirectResponse, Response

from books import BookLookup, CoverFetcher, DnbSru, GoogleBooks, Igdb, OpenLibrary, RateLimiter
from voebb import Credentials, Throttle, VoebbClient
from voebb.throttle import BERLIN

from .api import install_error_handlers, router
from .auth import BearerAuthMiddleware
from .config import Settings
from .covers import CoverService
from .discovery import DiscoveryService
from .events import EventBus
from .games import GamesService
from .jobs import JobRunner
from .mcp_auth import build_mcp_auth
from .mcp_server import build_mcp
from .notify import Notifier
from .places import Places
from .poller import Poller
from .service import VoebbService
from .spa import install_spa
from .spa_api import install_spa_api
from .store import Store
from .version import build_info
from .web import install_web

log = logging.getLogger(__name__)

# Tab icon: books on a shelf with a bookmark (static/icon.svg, also served at /favicon.ico).
ICON = (Path(__file__).parent / "static" / "icon.svg").read_bytes()


def build_service(
    settings: Settings,
    *,
    client: VoebbClient | None = None,
    clients: dict[str, VoebbClient] | None = None,
) -> VoebbService:
    """One VoebbClient per configured card, all sharing ONE Throttle (one budget for the
    household). The default card's client also serves the catalogue.

    Tests inject ``client`` (used for every card) and/or ``clients`` (per name).
    """
    if clients is None:
        if client is not None:
            clients = dict.fromkeys(settings.account_configs, client)
        else:
            throttle = Throttle(
                min_interval=settings.min_interval_seconds,
                jitter=settings.jitter_seconds,
                daily_budget=settings.daily_budget,
                background_share=settings.background_share,
                state_file=settings.throttle_state_path,
            )

            def new_client(credentials: Credentials | None) -> VoebbClient:
                return VoebbClient(
                    throttle,
                    credentials,
                    user_agent=settings.user_agent,
                    session_reuse_seconds=settings.session_reuse_seconds,
                )

            clients = {
                name: new_client(Credentials(cfg.card_number, cfg.password.get_secret_value()))
                for name, cfg in settings.account_configs.items()
            }
            client = clients.get(settings.default_account) or new_client(None)
    if client is None:
        client = clients[settings.default_account]
    return VoebbService(
        settings=settings,
        client=client,
        throttle=client.throttle,
        store=Store(settings.db_path, default_account=settings.default_account),
        notifier=Notifier(ha_webhook_url=settings.ha_webhook_url, ntfy_url=settings.ntfy_url),
        clients=clients,
    )


def build_lookup(settings: Settings) -> BookLookup:
    """Metadata providers, each with its own polite limiter (not the VÖBB budget)."""
    common = {"user_agent": settings.user_agent}

    def limiter() -> RateLimiter:
        return RateLimiter(
            settings.metadata_min_interval_seconds, daily_cap=settings.metadata_daily_cap
        )

    providers = []
    if settings.dnb_enabled:
        providers.append(DnbSru(limiter=limiter(), **common))
    if settings.openlibrary_enabled:
        providers.append(OpenLibrary(limiter=limiter(), **common))
    if key := settings.google_books_api_key.get_secret_value():
        providers.append(GoogleBooks(api_key=key, limiter=limiter(), **common))
    return BookLookup(providers)


def build_covers(
    settings: Settings, service: VoebbService, discovery: DiscoveryService
) -> CoverService:
    fetcher = CoverFetcher(
        user_agent=settings.user_agent,
        limiter=RateLimiter(
            settings.metadata_min_interval_seconds, daily_cap=settings.metadata_daily_cap
        ),
    )
    igdb = None
    if settings.igdb_client_id and (secret := settings.igdb_client_secret.get_secret_value()):
        igdb = Igdb(  # game covers (docs/COVERS.md); its own limiter, not the VÖBB budget
            client_id=settings.igdb_client_id,
            client_secret=secret,
            user_agent=settings.user_agent,
            limiter=RateLimiter(
                settings.igdb_min_interval_seconds, daily_cap=settings.igdb_daily_cap
            ),
        )
    return CoverService(settings, service, discovery, fetcher, igdb)


def create_app(
    settings: Settings | None = None,
    *,
    service: VoebbService | None = None,
    discovery: DiscoveryService | None = None,
    oauth: Any = None,
    covers: CoverService | None = None,
    places: Places | None = None,
) -> FastAPI:
    settings = settings or Settings()
    token = settings.api_token.get_secret_value()
    service = service or build_service(settings)
    discovery = discovery or DiscoveryService(settings, service, build_lookup(settings))
    covers = covers or build_covers(settings, service, discovery)
    places = places or Places(settings, service.store)
    service.places = places
    games = GamesService(service)
    events = EventBus()  # the SPA's event stream (docs/SPA_API.md)
    service.listeners.append(lambda key: events.invalidate([key]))
    jobs = JobRunner(service.store, events)
    poller = Poller(service, settings, discovery, covers, games, places, jobs)

    mcp = build_mcp(service, discovery, games)
    hosts = ["localhost", "127.0.0.1", "voebb-gateway", *settings.public_hosts]
    if mcp_auth := build_mcp_auth(settings):  # OAuth for Claude connectors (docs/DEPLOYMENT.md)
        mcp.auth = mcp_auth
        hosts.append(urlsplit(settings.public_base_url).hostname or "")  # OAuth issuer host
    mcp_app = mcp.http_app(
        path="/mcp",
        stateless_http=True,  # survives restarts/proxies; our tools need no server->client push
        # "auto" only guards loopback-bound servers; we bind 0.0.0.0 behind a tunnel -> force it.
        host_origin_protection=True,
        allowed_hosts=hosts,
    )
    # With OAuth, FastMCP authenticates /mcp itself (OAuth or the static token) and the
    # OAuth routes must be reachable without a token.
    passthrough = {getattr(r, "path", "") for r in mcp_app.routes} if mcp_auth else set()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            stack.push_async_callback(service.store.close)
            stack.push_async_callback(service.aclose)  # before the store closes
            stack.push_async_callback(service.notifier.aclose)
            stack.push_async_callback(discovery.aclose)
            for client in service.all_clients():
                stack.push_async_callback(client.aclose)
            stack.push_async_callback(covers.aclose)

            await service.store.open()
            await service.load_readers()
            await jobs.start()  # marks jobs a previous run left unfinished as failed
            stack.push_async_callback(jobs.aclose)
            await places.locate_home()
            if cached := await service.cached_branch_directory():
                entries, fetched_at = cached
                day = datetime.fromtimestamp(fetched_at, BERLIN).date().isoformat()
                places.apply_directory(entries, day)

            await stack.enter_async_context(mcp_app.lifespan(app))
            poller.start()
            stack.push_async_callback(poller.stop)
            log.info(
                "voebb-gateway up: budget %d/day, accounts %s, public hosts %s, web %s",
                settings.daily_budget,
                ", ".join(settings.account_configs) or "NONE (no card configured)",
                settings.public_hosts or "-",
                settings.web_public_url + "/web/" if settings.web_enabled else "off",
            )
            yield

    app = FastAPI(title="voebb-gateway", version=build_info()["version"], lifespan=lifespan)
    app.state.service = service
    app.state.discovery = discovery
    app.state.poller = poller
    app.state.covers = covers
    app.state.places = places
    app.state.games = games
    app.state.jobs = jobs
    app.state.events = events

    @app.get("/", include_in_schema=False)
    async def root() -> Response:
        if settings.web_enabled:
            return RedirectResponse("/app/", 303)  # the new app; the old one stays at /web/
        return JSONResponse({"error": "not_found"}, 404)

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        return Response(
            ICON, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"}
        )

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict:
        stats = service.throttle.stats()
        return {
            "ok": True,
            "circuit_open": stats.circuit_open,
            "requests_today": stats.used,
            "commit": build_info()["short"],
        }

    @app.get("/version", include_in_schema=False)
    async def version() -> dict:
        """Which build is running (open, like /healthz: the code is public anyway)."""
        info = build_info()
        return {k: info[k] for k in ("version", "commit", "built", "url")}

    app.include_router(router)
    install_error_handlers(app)
    if settings.web_enabled:
        install_web(app, settings, oauth)  # /web: OIDC login + pages (docs/WEB.md)
        install_spa_api(app)  # /web/api: JSON + events for the SPA (docs/SPA_API.md)
        install_spa(app)  # /app: the React SPA's files (gateway.spa)
    app.mount("/", mcp_app)  # serves /mcp; mounted last so API routes win
    app.add_middleware(BearerAuthMiddleware, token=token, passthrough=passthrough)
    return app
