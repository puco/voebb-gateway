"""Bearer-token auth for everything except /healthz, the web app and the SPA shell (/app).

The web app (/web/..., docs/WEB.md) authenticates people with OIDC (Pocket ID) and a
session cookie instead - its router checks that on every page. Bare "/" only redirects
there. Without OIDC configured the web router is not mounted, so /web/... is a 404.

Pure ASGI middleware so it covers the mounted MCP app and the REST API alike.

Claude custom connectors support static credentials in request headers, so a
long random token is enough for a single-user deployment. With MCP OAuth on
(gateway.mcp_auth, docs/DEPLOYMENT.md §6) the paths served by the MCP app - /mcp and
the OAuth discovery/authorize/token/register/callback/consent routes - are passed
through: FastMCP's own auth guards /mcp then and still accepts this token there.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Iterable

from starlette.types import ASGIApp, Receive, Scope, Send

OPEN_PATHS = frozenset({"/healthz", "/version", "/", "/favicon.ico"})
SESSION_PREFIX = "/web"  # session-authenticated in gateway.web, not here
APP_PREFIX = "/app"  # the SPA's static shell (gateway.spa): no data, it reads /web/api


def is_open(path: str) -> bool:
    return path in OPEN_PATHS or any(
        path == p or path.startswith(p + "/") for p in (SESSION_PREFIX, APP_PREFIX)
    )


class BearerAuthMiddleware:
    def __init__(self, app: ASGIApp, token: str, passthrough: Iterable[str] = ()) -> None:
        if len(token) < 32:
            raise ValueError(
                "VOEBB_API_TOKEN must be at least 32 characters (use `openssl rand -hex 32`)"
            )
        self.app = app
        self._expected = f"Bearer {token}".encode()
        self._passthrough = frozenset(passthrough)  # exact paths with their own auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or is_open(path) or path in self._passthrough:
            await self.app(scope, receive, send)
            return
        supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
        if hmac.compare_digest(supplied, self._expected):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b'Bearer realm="voebb-gateway"'),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
