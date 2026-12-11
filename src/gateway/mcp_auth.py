"""OAuth for the MCP endpoint (ROADMAP M5, docs/DEPLOYMENT.md §6).

Claude's custom connectors speak the MCP authorization spec: protected resource
metadata, authorization server metadata, dynamic client registration (DCR) and PKCE.
Pocket ID has no DCR, so FastMCP's ``OIDCProxy`` sits in between: it *is* the
authorization server Claude talks to (DCR, /authorize, /token, consent page) and
delegates the actual login to one fixed Pocket ID client.

    Claude ──DCR/authorize/token──> OIDCProxy (this gateway) ──login──> Pocket ID
                                    └─ /auth/callback <──────────────────┘

Access rule = the web login's rule: the Pocket ID ``groups`` claim must contain
``VOEBB_OIDC_ALLOWED_GROUP``. The proxy verifies the upstream **ID token** (signature,
issuer, audience = client id, expiry) and the group on every MCP request, and refuses to
hand out tokens at all when the group is missing.

The static ``VOEBB_API_TOKEN`` keeps working on /mcp via ``MultiAuth``. Proxy state
(client registrations, encrypted upstream tokens) lives in ``<data_dir>/mcp-oauth`` so
connectors survive restarts.
"""

from __future__ import annotations

import hmac
import logging
from typing import Any

from fastmcp.server.auth import AccessToken, AuthProvider, MultiAuth, TokenVerifier
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from fastmcp.server.auth.providers.jwt import JWTVerifier
from mcp.server.auth.provider import TokenError

from .config import Settings

log = logging.getLogger(__name__)

CALLBACK_PATH = "/auth/callback"  # Pocket ID redirect URI = <public url> + this
SCOPES = ["openid", "profile", "email", "groups"]
# Always asked from Pocket ID, whatever the MCP client requested: we need the groups claim.
UPSTREAM_SCOPE = " ".join(SCOPES)


class StaticTokenAuth(TokenVerifier):
    """The long-lived ``VOEBB_API_TOKEN`` (Claude Code, curl, scripts), constant-time."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self._expected = token.encode()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token.encode(), self._expected):
            return None
        return AccessToken(
            token=token, client_id="api-token", scopes=list(SCOPES), subject="api-token"
        )


class GroupJWTVerifier(JWTVerifier):
    """JWTVerifier for Pocket ID ID tokens that also requires the allowed group."""

    def __init__(self, *, allowed_group: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.allowed_group = allowed_group

    async def load_access_token(self, token: str) -> AccessToken | None:
        result = await super().load_access_token(token)
        if result is None or not self.allowed_group:
            return result
        claims = result.claims or {}
        if self.allowed_group not in (claims.get("groups") or []):
            log.warning("MCP OAuth refused for %s: not in group", claims.get("sub"))
            return None
        return result


class PocketIdProxy(OIDCProxy):
    """OIDCProxy that checks the group claim on every request and at token issue."""

    def __init__(self, *, allowed_group: str, **kwargs: Any) -> None:
        self._allowed_group = allowed_group  # read by get_token_verifier during __init__
        super().__init__(verify_id_token=True, **kwargs)

    def get_token_verifier(
        self,
        *,
        algorithm: str | None = None,
        audience: str | None = None,
        required_scopes: list[str] | None = None,
        timeout_seconds: int | None = None,
    ) -> TokenVerifier:
        algs = self.oidc_config.id_token_signing_alg_values_supported or ["RS256"]
        return GroupJWTVerifier(
            allowed_group=self._allowed_group,
            jwks_uri=str(self.oidc_config.jwks_uri),
            issuer=str(self.oidc_config.issuer),
            audience=audience,  # = the Pocket ID client id (ID token audience)
            algorithm=algorithm or algs[0],
            required_scopes=required_scopes,
        )

    async def _extract_upstream_claims(self, idp_tokens: dict[str, Any]) -> dict[str, Any]:
        """Runs on code exchange and refresh: no FastMCP token without the group."""
        id_token = idp_tokens.get("id_token")
        validated = await self._token_validator.verify_token(id_token) if id_token else None
        if validated is None:
            raise TokenError(
                "invalid_grant",
                f"login refused: account is not in the '{self._allowed_group}' group "
                "(or the identity provider sent no valid ID token)",
            )
        claims = validated.claims or {}
        return {k: claims[k] for k in ("sub", "name", "email", "preferred_username") if k in claims}


def _storage(settings: Settings, key: str) -> Any:
    """Encrypted file store in the data dir (same layout FastMCP uses by default)."""
    from cryptography.fernet import Fernet
    from key_value.aio.stores.filetree import (
        FileTreeStore,
        FileTreeV1CollectionSanitizationStrategy,
        FileTreeV1KeySanitizationStrategy,
    )
    from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

    directory = settings.mcp_oauth_dir
    directory.mkdir(parents=True, exist_ok=True)
    store = FileTreeStore(
        data_directory=directory,
        key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(directory),
        collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(directory),
    )
    fernet = Fernet(derive_jwt_key(high_entropy_material=key, salt="voebb-mcp-oauth-storage"))
    # A changed key makes old entries unreadable -> treated as missing (re-connect).
    return FernetEncryptionWrapper(key_value=store, fernet=fernet, raise_on_decryption_error=False)


def build_mcp_auth(settings: Settings) -> AuthProvider | None:
    """``None`` when MCP OAuth is off (then BearerAuthMiddleware guards /mcp alone)."""
    if not settings.mcp_oauth_enabled:
        return None
    secret = settings.mcp_oidc_client_secret.get_secret_value()
    key = settings.mcp_oauth_signing_key.get_secret_value() or secret
    proxy = PocketIdProxy(
        allowed_group=settings.oidc_allowed_group,
        config_url=settings.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration",
        client_id=settings.mcp_oidc_client_id,
        client_secret=secret or None,
        base_url=settings.public_base_url,
        redirect_path=CALLBACK_PATH,
        valid_scopes=SCOPES,
        extra_authorize_params={"scope": UPSTREAM_SCOPE},
        forward_resource=False,  # Pocket ID does not know RFC 8707 resource indicators
        # bytes = used as-is (a str would go through 1M PBKDF2 rounds at every start)
        jwt_signing_key=derive_jwt_key(high_entropy_material=key, salt="voebb-mcp-oauth-jwt"),
        client_storage=_storage(settings, key),
    )
    return MultiAuth(
        server=proxy,
        verifiers={"api-token": StaticTokenAuth(settings.api_token.get_secret_value())},
    )
