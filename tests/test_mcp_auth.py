"""MCP OAuth (gateway.mcp_auth): metadata, DCR, 401 challenge, static token, group rule.

Offline: OIDC discovery and the Pocket ID JWKS are replaced by a local RSA key, and
respx blocks any other HTTP. The Pocket ID round trip (authorize -> callback) is skipped:
tests put the upstream tokens where the callback would, then use the real /token and /mcp.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time

import pytest
import respx
from fastapi.testclient import TestClient
from fastmcp.server.auth.oauth_proxy.models import ClientCode
from fastmcp.server.auth.oidc_proxy import OIDCConfiguration
from fastmcp.server.auth.providers.jwt import RSAKeyPair

from gateway.app import build_service, create_app
from gateway.config import ConfigError, Settings
from gateway.mcp_auth import GroupJWTVerifier, PocketIdProxy, StaticTokenAuth
from voebb import Throttle

from .test_gateway import TOKEN, FakeClient

ISSUER = "https://id.example.org"
CLIENT_ID = "mcp-client-id"
BASE = "https://voebb.example.org"
REDIRECT = "https://claude.example.com/api/mcp/auth_callback"
KEY = RSAKeyPair.generate()
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}


def id_token(groups: list[str] | None, *, audience: str = CLIENT_ID) -> str:
    extra = {"name": "Erika Muster", "email": "erika@example.org"}
    if groups is not None:
        extra["groups"] = groups
    return KEY.create_token(
        subject="user-1", issuer=ISSUER, audience=audience, additional_claims=extra
    )


@pytest.fixture(autouse=True)
def offline_pocket_id(monkeypatch):
    config = OIDCConfiguration(
        issuer=ISSUER,
        authorization_endpoint=f"{ISSUER}/authorize",
        token_endpoint=f"{ISSUER}/api/oidc/token",
        jwks_uri=f"{ISSUER}/.well-known/jwks.json",
        response_types_supported=["code"],
        subject_types_supported=["public"],
        id_token_signing_alg_values_supported=["RS256"],
    )
    monkeypatch.setattr(PocketIdProxy, "get_oidc_configuration", lambda self, *a, **k: config)

    def verifier(self, *, audience=None, **_):
        return GroupJWTVerifier(
            allowed_group=self._allowed_group,
            public_key=KEY.public_key,
            issuer=ISSUER,
            audience=audience,
        )

    monkeypatch.setattr(PocketIdProxy, "get_token_verifier", verifier)
    with respx.mock(assert_all_called=False):  # any real HTTP would fail the test
        yield


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        api_token=TOKEN,
        card_number="123",
        password="pw",
        data_dir=tmp_path,
        poller_enabled=False,
        public_hosts=["voebb.example.org"],
        oidc_issuer=ISSUER,
        oidc_allowed_group="voebb",
        mcp_oidc_client_id=CLIENT_ID,
        mcp_oidc_client_secret="s" * 40,
        public_url=BASE,
    )


@pytest.fixture
def app(settings):
    fake = FakeClient(Throttle(daily_budget=50, state_file=settings.throttle_state_path))
    return create_app(settings, service=build_service(settings, client=fake))  # type: ignore[arg-type]


@pytest.fixture
def http(app):
    with TestClient(app, base_url=BASE) as client:
        yield client


def proxy_of(app) -> PocketIdProxy:
    for route in app.routes:
        auth = getattr(getattr(route, "app", None), "state", None)
        if auth is not None and getattr(auth, "fastmcp_auth", None) is not None:
            return auth.fastmcp_auth.server
    raise AssertionError("no MCP auth found")


def test_config_needs_issuer_url_and_key(tmp_path):
    with pytest.raises(ConfigError, match=r"VOEBB_OIDC_ISSUER.*VOEBB_PUBLIC_URL.*SIGNING_KEY"):
        Settings(_env_file=None, api_token=TOKEN, data_dir=tmp_path, mcp_oidc_client_id="x")


def test_metadata_endpoints(http):
    prm = http.get("/.well-known/oauth-protected-resource/mcp")
    assert prm.status_code == 200
    assert prm.json()["resource"] == f"{BASE}/mcp"
    assert prm.json()["authorization_servers"] == [f"{BASE}/"]

    asm = http.get("/.well-known/oauth-authorization-server").json()
    assert asm["issuer"] == f"{BASE}/"
    assert asm["registration_endpoint"] == f"{BASE}/register"
    assert asm["authorization_endpoint"] == f"{BASE}/authorize"
    assert asm["token_endpoint"] == f"{BASE}/token"
    assert "S256" in asm["code_challenge_methods_supported"]
    assert "groups" in asm["scopes_supported"]


def test_unauthenticated_mcp_points_to_resource_metadata(http):
    r = http.post("/mcp", headers=MCP_HEADERS, json=INIT)
    assert r.status_code == 401
    challenge = r.headers["www-authenticate"]
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in challenge


def test_static_token_still_works(http):
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert http.get("/api/v1/status", headers=auth).status_code == 200
    assert http.get("/api/v1/status").status_code == 401
    assert http.get("/docs").status_code == 401  # only the MCP app's paths are passed through
    r = http.post("/mcp", headers={**MCP_HEADERS, **auth}, json=INIT)
    assert r.status_code == 200, r.text
    bad = http.post("/mcp", headers={**MCP_HEADERS, "Authorization": "Bearer nope"}, json=INIT)
    assert bad.status_code == 401


def test_host_guard_still_active(http):
    r = http.post(
        "/mcp",
        headers={**MCP_HEADERS, "Authorization": f"Bearer {TOKEN}", "Host": "evil.example.com"},
        json=INIT,
    )
    assert r.status_code == 421


def test_proxy_state_lives_in_data_dir(http, settings):
    r = http.post(
        "/register",
        json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"},
    )
    assert r.status_code == 201, r.text
    assert any(p.is_file() for p in settings.mcp_oauth_dir.rglob("*"))


def _code_for(app, http, groups: list[str] | None) -> tuple[str, str, str]:
    """Register a client and store a code as the Pocket ID callback would."""
    client_id = http.post(
        "/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"}
    ).json()["client_id"]
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    code = "code-" + str(groups)
    tokens = {
        "access_token": "upstream-access",
        "id_token": id_token(groups),
        "token_type": "Bearer",
        "expires_in": 3600,
    }
    proxy = proxy_of(app)
    http.portal.call(  # run on the app's event loop
        lambda: proxy._code_store.put(
            key=code,
            value=ClientCode(
                code=code,
                client_id=client_id,
                redirect_uri=REDIRECT,
                code_challenge=challenge.decode().rstrip("="),
                code_challenge_method="S256",
                scopes=[],
                idp_tokens=tokens,
                expires_at=time.time() + 300,
                created_at=time.time(),
            ),
        )
    )
    return client_id, code, verifier


def _token(http, client_id: str, code: str, verifier: str):
    return http.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "code_verifier": verifier,
            "client_id": client_id,
        },
    )


def test_group_member_gets_a_working_token(app, http):
    r = _token(http, *_code_for(app, http, ["voebb", "family"]))
    assert r.status_code == 200, r.text
    access = r.json()["access_token"]
    assert "upstream-access" not in access  # Claude gets the proxy's token, not Pocket ID's
    ok = http.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"}, json=INIT)
    assert ok.status_code == 200, ok.text
    assert (
        json.loads(
            [line[5:] for line in ok.text.splitlines() if line.startswith("data:")][-1]
            if ok.headers["content-type"].startswith("text/event-stream")
            else ok.text
        )["result"]["serverInfo"]["name"]
        == "voebb"
    )


@pytest.mark.parametrize("groups", [["family"], None])
def test_user_without_group_gets_no_token(app, http, groups):
    r = _token(http, *_code_for(app, http, groups))
    assert r.status_code in (400, 401), r.text  # the MCP SDK answers invalid_grant with 401
    assert r.json()["error"] == "invalid_grant"
    assert "voebb" in r.json()["error_description"]


async def test_group_verifier_rejects_wrong_audience_and_group():
    v = GroupJWTVerifier(
        allowed_group="voebb", public_key=KEY.public_key, issuer=ISSUER, audience=CLIENT_ID
    )
    assert await v.verify_token(id_token(["voebb"])) is not None
    assert await v.verify_token(id_token(["other"])) is None
    assert await v.verify_token(id_token(["voebb"], audience="web-client")) is None


async def test_static_token_verifier():
    v = StaticTokenAuth(TOKEN)
    assert (await v.verify_token(TOKEN)) is not None
    assert await v.verify_token(TOKEN[:-1]) is None


def test_authorize_shows_consent_without_token(http):
    client_id = http.post(
        "/register", json={"redirect_uris": [REDIRECT], "token_endpoint_auth_method": "none"}
    ).json()["client_id"]
    r = http.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
            "state": "s",
        },
        follow_redirects=True,
    )
    assert r.status_code == 200, r.text  # FastMCP's consent page, then on to Pocket ID
    assert "/consent" in str(r.url)
