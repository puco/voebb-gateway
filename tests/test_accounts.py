"""Several named library cards (docs/MULTI_ACCOUNT.md): settings, store migration,
service isolation, poller schedule, MCP and REST."""

from __future__ import annotations

import sqlite3
from datetime import datetime, time

import pytest
from fastapi.testclient import TestClient

from gateway.app import build_service, create_app
from gateway.config import AccountConfigError, Settings
from gateway.poller import Poller, account_schedule, next_account_poll
from gateway.service import UnknownAccount
from gateway.store import SCHEMA_VERSION, V2_TABLES, Store
from voebb import AuthError, Throttle
from voebb.throttle import BERLIN

from .test_gateway import AUTH, TOKEN, FakeClient, _rpc

ENV = {
    "VOEBB_ACCOUNT_MARTIN_CARD": "111",
    "VOEBB_ACCOUNT_MARTIN_PASSWORD": "pw-martin",
    "VOEBB_ACCOUNT_ANNA_CARD": "222",
    "VOEBB_ACCOUNT_ANNA_PASSWORD": "pw-anna",
    "VOEBB_ACCOUNT_ANNA_DISPLAY_NAME": "Anna",
    "VOEBB_ACCOUNT_ANNA_PREFERRED_BRANCHES": "Pankow,Wasserturm",
    "VOEBB_ACCOUNT_ANNA_ALLOW_RENEW": "false",
}


def family_settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "api_token": TOKEN,
        "accounts": "martin,anna",
        "account_env": ENV,
        "data_dir": tmp_path,
        "poller_enabled": False,
        "preferred_branches": ["Janusz-Korczak"],
        **overrides,
    }
    return Settings(**values)


# ------------------------------------------------------------------ settings


def test_single_card_is_the_default_account():
    s = Settings(_env_file=None, card_number="1", password="p")
    assert s.account_names == ["default"] and s.default_account == "default"
    assert s.has_credentials


def test_no_card_still_has_a_local_default_account():
    s = Settings(_env_file=None)
    assert s.account_configs == {} and s.account_names == ["default"]
    assert not s.has_credentials


def test_family_accounts_with_overrides(tmp_path):
    s = family_settings(tmp_path)
    assert s.account_names == ["martin", "anna"] and s.default_account == "martin"
    assert s.account_configs["martin"].display_name == "Martin"
    assert s.branches_for("martin") == ["Janusz-Korczak"]  # inherited
    assert s.branches_for("anna") == ["Pankow", "Wasserturm"]
    assert s.allow_renew_for("martin") is True and s.allow_renew_for("anna") is False
    s.allow_order = True  # overrides that are not set follow the global value at use time
    assert s.allow_order_for("anna") is True


@pytest.mark.parametrize(
    ("accounts", "env", "message"),
    [
        ("all", {}, "reserved"),
        ("Bad Name", {}, "invalid account name"),
        (
            "a-b,a_b",
            {"VOEBB_ACCOUNT_A_B_CARD": "1", "VOEBB_ACCOUNT_A_B_PASSWORD": "SECRET-PW"},
            "both use VOEBB_ACCOUNT_A_B_",
        ),
        ("anna", {"VOEBB_ACCOUNT_ANNA_PASSWORD": "SECRET-PW"}, "VOEBB_ACCOUNT_ANNA_CARD"),
        (
            "anna",
            {
                "VOEBB_ACCOUNT_ANNA_CARD": "2",
                "VOEBB_ACCOUNT_ANNA_PASSWORD": "SECRET-PW",
                "VOEBB_ACCOUNT_ANNA_ALLOW_ORDER": "maybe",
            },
            "true/false",
        ),
    ],
)
def test_bad_account_config_fails_without_echoing_passwords(accounts, env, message):
    with pytest.raises(AccountConfigError, match=message) as info:
        Settings(_env_file=None, accounts=accounts, account_env=env)
    assert "SECRET-PW" not in repr(info.value) and "SECRET-PW" not in str(info.value)


# --------------------------------------------------------------------- store


async def test_v2_file_migrates_rows_to_the_default_account(tmp_path):
    path = tmp_path / "gateway.sqlite3"
    with sqlite3.connect(path) as db:  # a single-card database written by schema v2
        db.executescript(V2_TABLES)
        db.execute("INSERT INTO wishlist (item_id, title, added_at) VALUES ('AK1', 'Old', 1)")
        db.execute(
            "INSERT INTO loan_history (key, title, first_seen, last_seen) "
            "VALUES ('0001', 'Borrowed', 1, 1)"
        )
        db.execute("INSERT INTO followed_authors (name, added_at) VALUES ('Juli Zeh', 1)")
        db.execute("PRAGMA user_version=2")
    db.close()

    store = Store(path, default_account="martin")
    await store.open()
    try:
        assert [e.title for e in await store.wishlist_all("martin")] == ["Old"]
        assert [h["title"] for h in await store.history("martin")] == ["Borrowed"]
        assert [a["name"] for a in await store.authors("martin")] == ["Juli Zeh"]
        assert await store.wishlist_all("anna") == []
        # the account is part of the key now: the same title on two wishlists
        await store.wishlist_add("anna", "AK1", title="Anna's copy")
        assert len(await store.wishlist_all(None)) == 2
        async with store.db.execute("PRAGMA user_version") as cur:
            assert (await cur.fetchone())[0] == SCHEMA_VERSION
    finally:
        await store.close()

    reopened = Store(path, default_account="martin")  # migration ran once, data stays
    await reopened.open()
    try:
        assert len(await reopened.wishlist_all(None)) == 2
    finally:
        await reopened.close()


# ------------------------------------------------------------------- service


@pytest.fixture
def fam(tmp_path):
    settings = family_settings(tmp_path)
    throttle = Throttle(daily_budget=50, state_file=settings.throttle_state_path)
    fakes = {"martin": FakeClient(throttle), "anna": FakeClient(throttle)}
    service = build_service(settings, clients=fakes)  # type: ignore[arg-type]
    return settings, service, fakes


async def test_each_card_has_its_own_client_and_cache(fam):
    _, service, fakes = fam
    await service.store.open()
    try:
        assert service.client is fakes["martin"]  # catalogue via the default card
        assert fakes["martin"].throttle is fakes["anna"].throttle  # one household budget
        await service.account("anna")
        assert fakes["anna"].calls == {"account": 1} and fakes["martin"].calls == {}
        assert (await service.account("anna")).source == "cache"
        assert (await service.account()).source == "live"  # '' = martin, separate key
        assert fakes["martin"].calls == {"account": 1}
        with pytest.raises(UnknownAccount, match="martin, anna"):
            await service.account("bob")
    finally:
        await service.store.close()


async def test_per_person_data_stays_apart(fam):
    _, service, _ = fam
    await service.store.open()
    try:
        await service.wishlist_add("AK1", "anna", title="Momo")
        assert await service.wishlist() == []  # martin's list
        assert [e.account for e in await service.wishlist("anna")] == ["anna"]
        assert len(await service.wishlist("all")) == 1
        await service.account("anna")
        assert await service.reading_history(account="martin") == []
        assert len(await service.reading_history(account="anna")) == 5
    finally:
        await service.store.close()


async def test_per_account_renew_switch(fam):
    from gateway.service import ActionNotAllowed

    _, service, fakes = fam
    with pytest.raises(ActionNotAllowed, match="anna"):
        await service.renew(None, "anna", dry_run=False)
    assert "renew" not in fakes["anna"].calls
    await service.renew(None, "anna", dry_run=True)  # the check itself is allowed
    assert fakes["anna"].calls == {"renew": 1}


async def test_family_view_survives_one_failing_card(fam):
    _, service, fakes = fam
    await service.store.open()
    try:
        fakes["anna"].fail_with = AuthError("wrong password")
        result = await service.all_accounts()
        assert result["martin"].source == "live"
        assert isinstance(result["anna"], AuthError)
    finally:
        await service.store.close()


async def test_pickup_uses_the_persons_branches(fam):
    _, service, _ = fam
    await service.store.open()
    try:
        _, options = await service.pickup_plan("AK1", "anna")
        assert "Janusz-Korczak" in options[0].pickup_branch  # 'Pankow' matches it for anna
        _, options = await service.pickup_plan("AK1")
        assert options[0].kind == "walk_in"
    finally:
        await service.store.close()


# -------------------------------------------------------------------- poller


async def test_failed_account_poll_does_not_retry_for_covers(fam):
    settings, service, fakes = fam
    settings.covers_enabled = True
    attempts = 0

    async def reject_login():
        nonlocal attempts
        attempts += 1
        raise AuthError("wrong password")

    fakes["martin"].account = reject_login
    await service.store.open()
    try:
        poller = Poller(service, settings, covers=object())  # type: ignore[arg-type]
        await poller.poll_account("martin")
        assert attempts == 1
    finally:
        await service.store.close()
        await service.notifier.aclose()


def test_account_polls_are_staggered(tmp_path):
    settings = family_settings(tmp_path, account_poll_times="07:40,18:20")
    schedule = account_schedule(settings)
    assert schedule == [
        (time(7, 40), "martin"),
        (time(7, 55), "anna"),
        (time(18, 20), "martin"),
        (time(18, 35), "anna"),
    ]
    when, name = next_account_poll(datetime(2026, 12, 11, 7, 45, tzinfo=BERLIN), schedule)
    assert (when.time(), name) == (time(7, 55), "anna")
    when, name = next_account_poll(datetime(2026, 12, 11, 19, 0, tzinfo=BERLIN), schedule)
    assert (when.date().day, when.time(), name) == (12, time(7, 40), "martin")


# ----------------------------------------------------------------- MCP & REST


@pytest.fixture
def http(fam):
    settings, service, _ = fam
    with TestClient(create_app(settings, service=service)) as client:
        yield client


def test_mcp_account_parameter_lists_the_names(http):
    tools = {t["name"]: t for t in _rpc(http, "tools/list")["result"]["tools"]}
    assert "list_accounts" in tools
    enum = tools["get_account"]["inputSchema"]["properties"]["account"]["enum"]
    assert enum == ["", "martin", "anna", "all"]
    assert "all" not in tools["order_item"]["inputSchema"]["properties"]["account"]["enum"]


def test_mcp_get_account_all(http):
    result = _rpc(
        http, "tools/call", {"name": "get_account", "arguments": {"account": "all"}}, id_=2
    )["result"]
    accounts = result["structuredContent"]["accounts"]
    assert set(accounts) == {"martin", "anna"}
    assert accounts["anna"]["display_name"] == "Anna" and len(accounts["anna"]["loans"]) == 5


def test_mcp_renew_all_rejects_empty_selection_and_reports_disabled_cards(http, fam):
    _, _, fakes = fam

    def renew(arguments):
        return _rpc(http, "tools/call", {"name": "renew_loans", "arguments": arguments})["result"]

    args = {"account": "all", "dry_run": False}
    assert renew({**args, "barcodes": []})["isError"]
    assert all("renew" not in fake.calls for fake in fakes.values())

    accounts = renew(args)["structuredContent"]["accounts"]
    assert accounts["martin"] == [] and fakes["martin"].calls["renew"] == 1
    assert "disabled" in accounts["anna"]["error"] and "renew" not in fakes["anna"].calls


def test_rest_routes_per_account(http, fam):
    _, _, fakes = fam
    body = http.get("/api/v1/accounts/anna/account", headers=AUTH).json()
    assert body["account"] == "anna" and body["loans_count"] == 5
    assert http.get("/api/v1/account", headers=AUTH).json()["account"] == "martin"
    assert http.get("/api/v1/account?account=anna", headers=AUTH).json()["source"] == "cache"
    r = http.get("/api/v1/accounts/bob/account", headers=AUTH)
    assert r.status_code == 404 and r.json()["error"] == "unknown_account"
    assert fakes["anna"].calls == {"account": 1}


def test_rest_accounts_and_family_due(http):
    names = [a["name"] for a in http.get("/api/v1/accounts", headers=AUTH).json()["accounts"]]
    assert names == ["martin", "anna"]
    due = http.get("/api/v1/family/due", headers=AUTH).json()  # fixture loans are overdue
    assert due["count"] == 10 and {loan["account"] for loan in due["loans"]} == {"martin", "anna"}
    assert [loan["due_date"] for loan in due["loans"]] == sorted(
        loan["due_date"] for loan in due["loans"]
    )


async def test_mcp_mark_read_shows_up_in_reading_history(fam):
    from fastmcp import Client

    from gateway.mcp_server import build_mcp

    _, service, _ = fam
    await service.store.open()
    await service.load_readers()
    try:
        async with Client(build_mcp(service)) as client:
            args = {"title": "Momo", "author": "Michael Ende", "reader": "Anna"}  # by name
            assert (await client.call_tool("mark_read", args)).data["marked"] is True
            history = (await client.call_tool("reading_history", {"reader": "anna"})).data
            assert [m["title"] for m in history["marked_read"]] == ["Momo"]
            assert history["reader"] == "anna" and "anna" in history["borrowed_on_their_cards"]
            readers = (await client.call_tool("list_accounts", {})).data["readers"]
            assert [(r["id"], r["cards"]) for r in readers] == [
                ("martin", ["martin"]),
                ("anna", ["anna"]),
            ]
            undone = await client.call_tool("mark_read", {**args, "undo": True})
            assert undone.data["unmarked"] is True
        assert await service.store.read_marks() == []
    finally:
        await service.store.close()


async def test_mcp_bulk_read_marks_from_a_reading_log(fam):
    """A photographed Leseausweis: dry run first, then saved; dates added, never removed."""
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from gateway.mcp_server import build_mcp

    _, service, _ = fam
    await service.store.open()
    await service.load_readers()
    try:
        async with Client(build_mcp(service)) as client:
            await client.call_tool(
                "mark_read", {"title": "Momo", "author": "Michael Ende", "reader": "anna"}
            )
            books = [
                {"title": "Momo", "author": "Michael Ende", "read_on": "2026-03-14"},
                {"title": "Die kleine Hexe", "read_on": "2026-04"},
                {"title": "Die kleine Hexe", "read_on": "2026-05-01"},
                {"title": "", "read_on": "2026"},
            ]
            args = {"books": books, "reader": "anna"}
            dry = (await client.call_tool("mark_read_bulk", args)).data
            assert dry["dry_run"] is True and dry["saved"] is False
            assert [b["result"] for b in dry["books"]] == [
                "date added",
                "new",
                "duplicate in this list",
                "skipped: no title or isbn",
            ]
            assert len(await service.store.read_marks("anna")) == 1  # nothing written yet

            saved = (await client.call_tool("mark_read_bulk", {**args, "dry_run": False})).data
            assert saved["counts"] == {
                "date added": 1,
                "new": 1,
                "duplicate in this list": 1,
                "skipped: no title or isbn": 1,
            }
            history = (await client.call_tool("reading_history", {"reader": "anna"})).data
            assert {m["title"]: m["read_on"] for m in history["marked_read"]} == {
                "Momo": "2026-03-14",
                "Die kleine Hexe": "2026-04",
            }
            again = (await client.call_tool("mark_read_bulk", {**args, "dry_run": False})).data
            assert again["counts"]["already marked"] == 2

            for bad in ("14.03.2026", "2026-13", "2999-01-01"):
                with pytest.raises(ToolError, match="read_on"):
                    await client.call_tool(
                        "mark_read_bulk",
                        {"books": [{"title": "X", "read_on": bad}], "reader": "anna"},
                    )
            dated = await client.call_tool(
                "mark_read",
                {
                    "title": "Momo",
                    "author": "Michael Ende",
                    "read_on": "2026-03-15",
                    "reader": "anna",
                },
            )
            assert dated.data == {"reader": "anna", "marked": False, "dated": True}
    finally:
        await service.store.close()
