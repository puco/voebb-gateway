"""SPA API for the shell and the Loans page (src/gateway/spa_api_loans.py): rail footer,
language switch, the Loans page's extras."""

from __future__ import annotations

from .test_spa_api import api  # noqa: F401 - pytest fixture


def test_shell_has_requests_and_build(api):  # noqa: F811
    body = api.get("/web/api/shell").json()
    assert body["traffic"].keys() == {"used", "budget", "remaining", "circuit_open"}
    assert body["traffic"]["budget"] > 0 and body["build"]["label"]


def test_language_switch_sets_the_web_apps_cookie(api):  # noqa: F811
    r = api.post("/web/api/language", json={"code": "de"})
    assert r.status_code == 200 and r.json() == {"language": "de"}
    assert "voebb_lang=de" in r.headers["set-cookie"] and "Path=/web" in r.headers["set-cookie"]
    assert api.get("/web/api/session").json()["language"] == "de"
    assert api.post("/web/api/language", json={"code": "xx"}).status_code == 422
    token = api.headers.pop("X-CSRF-Token")
    assert api.post("/web/api/language", json={"code": "en"}).status_code == 403
    api.headers["X-CSRF-Token"] = token


def test_loan_extras_have_branches_and_readability(api):  # noqa: F811
    loans = api.get("/web/api/loans").json()["loans"]
    extras = api.get("/web/api/loans/extras").json()
    assert {(x["card"], x["key"]) for x in extras["loans"]} == {
        (x["card"], x["key"]) for x in loans
    }
    row = next(x for x in extras["loans"] if x["readable"])
    assert row["branch_short"] and row["marked"] == {} and not row["read_before"]
    assert extras["returned"] == []  # read marks and "who read it?": test_spa_api_reading


def test_openapi_has_the_shell_and_loans_routes(api):  # noqa: F811
    paths = api.get("/web/api/openapi.json").json()["paths"]
    assert {
        "/web/api/shell",
        "/web/api/language",
        "/web/api/loans/extras",
    } <= set(paths)
    for old in ("read", "returned", "returned/skip-all"):  # -> /reading/... (test_spa_api_reading)
        assert f"/web/api/loans/{old}" not in paths


def test_the_app_installs_and_works_offline_under_app():
    """frontend/public: manifest and service worker scoped to /app/, the API never cached."""
    import json
    from pathlib import Path

    public = Path(__file__).parents[1] / "frontend" / "public"
    manifest = json.loads((public / "manifest.webmanifest").read_text())
    assert manifest["scope"] == "/app/" and manifest["start_url"].startswith("/app/")
    sw = (public / "sw.js").read_text()
    assert '"/app/offline.html"' in sw and "/web/api/" not in sw.split("const cacheable")[1]
    assert (public / "offline.html").is_file()
