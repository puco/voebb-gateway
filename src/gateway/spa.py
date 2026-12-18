"""Serves the React SPA (``frontend/``, docs/SPA_API.md "The app at /app") at ``/app``.

The build (``npm --prefix frontend run build``) writes to ``src/gateway/spa/``; the Docker
image builds it in a node stage. Hashed files under ``/app/assets/`` are cached for a year,
everything else (``index.html`` for every client route, the service worker, the manifest)
is revalidated on each load so a new build shows up at once.

The shell holds no data and is public like ``/favicon.ico``: the browser does not send the
web session cookie (path ``/web``) to ``/app``. Every piece of data comes from
``/web/api``, which answers 401 with ``X-Login-Url`` without a login - the app then sends
the browser to ``/web/login?next=/app/...``.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

PREFIX = "/app"
DIST = Path(__file__).parent / "spa"
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"

NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>App not built</title>
<p>The app is not built. Run <code>npm --prefix frontend ci &amp;&amp;
npm --prefix frontend run build</code>, or use the <a href="/web/">web app</a>.</p>"""


def _inside(root: Path, rel: str) -> Path | None:
    """``root/rel`` if it is a file inside ``root`` (no ``..`` escapes)."""
    try:
        path = (root / rel).resolve()
        path.relative_to(root.resolve())
    except (ValueError, OSError):
        return None
    return path if path.is_file() else None


def install_spa(app: FastAPI, dist: Path | None = None) -> None:
    root = dist or DIST

    @app.get(PREFIX, include_in_schema=False)
    async def app_root() -> Response:
        return RedirectResponse(PREFIX + "/", 308)

    @app.get(PREFIX + "/{path:path}", include_in_schema=False)
    async def app_files(path: str) -> Response:
        index = root / "index.html"
        if not index.is_file():
            return HTMLResponse(NOT_BUILT, 503, headers={"Cache-Control": "no-store"})
        if path:
            found = _inside(root, path)
            if found is not None:
                cache = IMMUTABLE if path.startswith("assets/") else REVALIDATE
                headers = {"Cache-Control": cache}
                if found.name == "sw.js":
                    headers["Service-Worker-Allowed"] = PREFIX + "/"
                return FileResponse(found, headers=headers)
            if path.startswith("assets/") or "." in path.rsplit("/", 1)[-1]:
                return Response("not found", 404, headers={"Cache-Control": "no-store"})
        # a client route (/app/loans, /app/item/AK123 ...): the app decides what to show
        return FileResponse(index, headers={"Cache-Control": REVALIDATE})
