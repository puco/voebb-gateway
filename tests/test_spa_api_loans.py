"""SPA API for the shell and the Loans page (src/gateway/spa_api_loans.py): rail footer,
language switch, read marks and "who read it?" for returned loans."""

from __future__ import annotations

import asyncio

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


def test_loan_extras_branch_and_read_marks(api):  # noqa: F811
    loans = api.get("/web/api/loans").json()["loans"]
    extras = api.get("/web/api/loans/extras").json()
    assert {(x["card"], x["key"]) for x in extras["loans"]} == {
        (x["card"], x["key"]) for x in loans
    }
    row = next(x for x in extras["loans"] if x["readable"])
    loan = next(x for x in loans if x["key"] == row["key"] and x["card"] == row["card"])
    assert row["branch_short"] and row["marked"] == {} and not row["read_before"]
    r = api.post(
        "/web/api/loans/read",
        json={"reader": row["card"], "title": loan["title"], "author": loan["author"]},
    )
    key = r.json()["marked"]
    assert r.status_code == 200 and key
    after = api.get("/web/api/loans/extras").json()["loans"]
    again = next(x for x in after if x["card"] == row["card"] and x["key"] == row["key"])
    assert again["marked"] == {row["card"]: key}  # read_before: "has it now" wins, as on /web
    r = api.post("/web/api/loans/read", json={"reader": row["card"], "undo": key})
    assert r.json() == {"marked": ""}
    assert api.post("/web/api/loans/read", json={"reader": row["card"]}).status_code == 422


def test_games_cannot_be_read():
    from gateway.spa_api_loans import is_game

    assert is_game("Konsolenspiel") and is_game("Konventionelles Spiel")
    assert not is_game("Hörspiel CD") and not is_game("Buch")


def test_returned_loans_ask_who_read_them(api):  # noqa: F811
    api.get("/web/api/loans")
    store = api.app.state.service.store
    asyncio.run(store.history_record("anna", []))  # all of Anna's loans are back
    pending = api.get("/web/api/loans/extras").json()["returned"]
    assert pending and all(r["card"] == "anna" and r["readers"] == ["anna"] for r in pending)
    first, second = pending[0], pending[1]
    r = api.post(
        "/web/api/loans/returned", json={"card": "anna", "key": first["key"], "reader": "anna"}
    )
    assert r.status_code == 200 and r.json()["marked"]
    api.post("/web/api/loans/returned", json={"card": "anna", "key": second["key"]})
    left = api.get("/web/api/loans/extras").json()["returned"]
    assert len(left) == len(pending) - 2
    marks = asyncio.run(store.read_marks("anna"))
    assert [m["title"] for m in marks] == [first["title"]] and marks[0]["marked_by"] == "Mama"
    assert (
        api.post("/web/api/loans/returned", json={"card": "anna", "key": "nope"}).status_code == 404
    )
    assert api.post("/web/api/loans/returned/skip-all").json() == {"skipped": len(left)}
    assert api.get("/web/api/loans/extras").json()["returned"] == []


def test_openapi_has_the_shell_and_loans_routes(api):  # noqa: F811
    paths = api.get("/web/api/openapi.json").json()["paths"]
    assert {
        "/web/api/shell",
        "/web/api/language",
        "/web/api/loans/extras",
        "/web/api/loans/read",
        "/web/api/loans/returned",
        "/web/api/loans/returned/skip-all",
    } <= set(paths)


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
