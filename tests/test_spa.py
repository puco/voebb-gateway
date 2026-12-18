"""The SPA's files at /app (gateway.spa) and the checked-in OpenAPI document."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway import spa
from gateway.web import _safe_next

from .test_web import web_client

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def dist(tmp_path):
    root = tmp_path / "dist"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><div id=root></div>")
    (root / "assets" / "index-abc123.js").write_text("console.log(1)")
    (root / "sw.js").write_text("self.skipWaiting()")
    (tmp_path / "secret.txt").write_text("outside")
    return root


@pytest.fixture
def client(dist):
    app = FastAPI()
    spa.install_spa(app, dist)
    with TestClient(app, follow_redirects=False) as c:
        yield c


def test_client_routes_get_the_shell_revalidated(client):
    for path in ("/app/", "/app/loans", "/app/item/AK123", "/app/visit?branch=x"):
        r = client.get(path)
        assert r.status_code == 200 and "id=root" in r.text, path
        assert r.headers["cache-control"] == "no-cache"
    assert client.get("/app").headers["location"] == "/app/"


def test_hashed_assets_are_immutable_other_files_revalidated(client):
    r = client.get("/app/assets/index-abc123.js")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    r = client.get("/app/sw.js")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["service-worker-allowed"] == "/app/"


def test_missing_files_and_escapes_are_404_not_the_shell(client):
    assert client.get("/app/assets/gone.js").status_code == 404
    assert client.get("/app/favicon.png").status_code == 404
    assert client.get("/app/..%2Fsecret.txt").status_code in (404, 200)
    assert "outside" not in client.get("/app/..%2Fsecret.txt").text


def test_not_built_answers_503_with_a_hint(tmp_path):
    app = FastAPI()
    spa.install_spa(app, tmp_path / "nothing")
    with TestClient(app) as c:
        r = c.get("/app/loans")
        assert r.status_code == 503 and "npm --prefix frontend" in r.text


def test_the_gateway_serves_the_shell_without_bearer_token(tmp_path, monkeypatch, dist):
    monkeypatch.setattr(spa, "DIST", dist)
    with web_client(tmp_path) as c:
        r = c.get("/app/loans")
        assert r.status_code == 200 and "id=root" in r.text
        # the data stays behind the web login (401 + where to log in)
        r = c.get("/web/api/session")
        assert r.status_code == 401 and r.headers["x-login-url"].startswith("/web/login")
        assert c.get("/api/v1/status").status_code == 401


def test_login_may_return_to_the_app_but_nowhere_else():
    assert _safe_next("/app/") == "/app/"
    assert _safe_next("/app/item/AK1?x=1") == "/app/item/AK1?x=1"
    assert _safe_next("/application") == "/web/"
    assert _safe_next("//evil.example/app/") == "/web/"
    assert _safe_next("https://evil.example/app/") == "/web/"


def test_checked_in_openapi_matches_the_routes(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import spa_openapi

    saved = dict(os.environ)  # the demo settings clear VOEBB_* variables
    try:
        current = spa_openapi.render(spa_openapi.document())
    finally:
        os.environ.clear()
        os.environ.update(saved)
    stored = (ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8")
    assert json.loads(stored) == json.loads(current), (
        "frontend/openapi.json is out of date: run `uv run python scripts/spa_openapi.py` "
        "and `npm --prefix frontend run types`"
    )
