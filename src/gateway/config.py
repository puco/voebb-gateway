"""Settings, from environment variables (prefix VOEBB_) or a .env file.

See .env.example for the full annotated list. Several library cards ("accounts",
docs/MULTI_ACCOUNT.md) are configured with ``VOEBB_ACCOUNTS=martin,anna`` plus
``VOEBB_ACCOUNT_<NAME>_CARD`` / ``_PASSWORD`` and optional per-person overrides.
Without ``VOEBB_ACCOUNTS``, ``VOEBB_CARD_NUMBER`` / ``VOEBB_PASSWORD`` define one
account named ``default``.
"""

from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from datetime import time
from functools import cached_property
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


ACCOUNT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
RESERVED_NAMES = frozenset({"all"})
DEFAULT_ACCOUNT = "default"


LAN_SUFFIXES = (".lan", ".local", ".home.arpa", ".internal", ".localhost")


LAN_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # loopback, RFC 1918
        "169.254.0.0/16", "100.64.0.0/10",  # link-local, CGNAT (Tailscale)
        "::1/128", "fc00::/7", "fe80::/10",  # IPv6 loopback, ULA, link-local
    )
)  # fmt: skip


def is_lan_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in net for net in LAN_NETWORKS)


def is_lan_host(host: str) -> bool:
    """localhost, a loopback/private/link-local IP, or a LAN-only DNS name."""
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(LAN_SUFFIXES):
        return True
    return is_lan_ip(host)


class ConfigError(Exception):
    """Bad account / web setup. Deliberately not a ValueError: pydantic would wrap it
    in a ValidationError that echoes the whole input - passwords included."""


AccountConfigError = ConfigError  # older name


@dataclass(frozen=True, slots=True)
class AccountConfig:
    """One library card. ``None`` overrides inherit the global setting at use time."""

    name: str
    card_number: str
    password: SecretStr
    display_name: str
    preferred_branches: tuple[str, ...] | None = None
    allow_order: bool | None = None
    allow_renew: bool | None = None


def _bool(raw: str, key: str) -> bool:
    low = raw.strip().casefold()
    if low in {"1", "true", "yes", "on"}:
        return True
    if low in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{key}: expected true/false, got {raw!r}")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VOEBB_", env_file=".env", extra="ignore")

    # --- VÖBB account(s) ----------------------------------------------------
    card_number: str = ""  # library card number ("Ausweisnummer") - single-card setup
    password: SecretStr = SecretStr("")
    # Several cards: names ([a-z0-9_-], first = default); details in VOEBB_ACCOUNT_<NAME>_*
    accounts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Source of the VOEBB_ACCOUNT_<NAME>_* variables; None = process env + .env file.
    # Tests pass a dict here.
    account_env: dict[str, str] | None = Field(default=None, exclude=True)

    # --- gateway access -----------------------------------------------------
    api_token: SecretStr = SecretStr("")  # bearer token for /mcp and /api - REQUIRED
    # Public hostname(s) the gateway is reached under (Cloudflare Tunnel etc.).
    # Used for MCP DNS-rebinding protection. Localhost is always allowed.
    public_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    host: str = "0.0.0.0"
    port: int = 8080
    log_level: str = "INFO"

    # --- web app (docs/WEB.md): enabled when OIDC issuer + client id are set ----
    oidc_issuer: str = ""  # e.g. https://id.example.org (Pocket ID's APP_URL)
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")  # empty = public client (PKCE only)
    oidc_allowed_group: str = "voebb"  # 'groups' claim must contain it; "" = any user
    web_public_url: str = ""  # e.g. https://voebb.example.org - builds the callback URL
    web_session_secret: SecretStr = SecretStr("")  # >= 32 chars: openssl rand -hex 32
    web_session_hours: int = 7 * 24
    # Trusted LAN only: requests to the LAN address skip the login (docs/WEB.md).
    web_no_login: bool = False

    # --- OAuth for /mcp (Claude connector, docs/DEPLOYMENT.md §6) ----------------
    # On when a dedicated Pocket ID client id is set; uses VOEBB_OIDC_ISSUER and
    # VOEBB_OIDC_ALLOWED_GROUP. Pocket ID callback: <public url>/auth/callback
    mcp_oidc_client_id: str = ""
    mcp_oidc_client_secret: SecretStr = SecretStr("")  # empty = public client (PKCE only)
    # Signs the gateway's own MCP tokens + encrypts the proxy state; default: client secret
    mcp_oauth_signing_key: SecretStr = SecretStr("")
    # Public base URL of the gateway (OAuth issuer, resource URL); default VOEBB_WEB_PUBLIC_URL
    public_url: str = ""

    # --- storage ------------------------------------------------------------
    data_dir: Path = Path("./data")

    # --- traffic policy (docs/TRAFFIC_POLICY.md) ----------------------------
    min_interval_seconds: float = 2.5
    jitter_seconds: float = 1.0
    daily_budget: int = 300
    background_share: float = 0.7  # poller/wishlist may use at most this share
    contact: str = ""  # e-mail or URL appended to the User-Agent
    session_reuse_seconds: float = 300.0

    # --- cache TTLs (seconds) -------------------------------------------------
    ttl_account: int = 12 * 3600
    ttl_search: int = 3600
    ttl_item: int = 30 * 60
    ttl_watched_game: int = Field(default=3 * 3600, gt=0)  # age of the shared item page
    shelf_miss_minutes: int = Field(default=120, gt=0)
    shelf_recent_return_minutes: int = Field(default=120, gt=0)
    return_check_delay_minutes: int = Field(default=15, gt=0)
    ttl_branch_directory: int = 7 * 24 * 3600  # hours, notices, special hours (~3 requests)
    stale_grace: int = 7 * 24 * 3600  # serve stale data this long when live is unavailable

    # --- poller ---------------------------------------------------------------
    poller_enabled: bool = True
    account_poll_times: Annotated[list[time], NoDecode] = Field(
        default_factory=lambda: [time(7, 40), time(18, 20)]
    )
    wishlist_interval_minutes: int = 20  # checks ONE item per tick
    wishlist_recheck_hours: float = 24.0  # min age before an item is checked again (daily)
    game_watch_interval_minutes: int = Field(default=180, gt=0)
    game_watch_max_per_round: int = Field(default=5, ge=0)  # distinct records; 0 disables polling
    # Branches are closed outside these hours; availability barely changes then.
    active_hours: tuple[int, int] = (8, 20)
    active_weekdays: Annotated[list[int], NoDecode] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4, 5]
    )  # Mon..Sat
    due_soon_days: int = 3

    # --- notifications (optional) --------------------------------------------
    ha_webhook_url: str = ""  # e.g. http://homeassistant:8123/api/webhook/voebb-gateway
    ntfy_url: str = ""  # e.g. https://ntfy.sh/your-private-topic

    # --- safety -----------------------------------------------------------------
    allow_renew: bool = True
    allow_follow_series: bool = True  # local subscription writes
    allow_order: bool = False  # orders/reservations cost money - opt in explicitly
    max_order_fee: float = 2.00  # refuse options more expensive than this
    max_orders_per_day: int = 3
    allow_home_delivery: bool = False

    # --- pickup planner (docs/PICKUP.md) -------------------------------------------
    # Ordered by preference; substring match against VÖBB branch names, e.g. "Pankow"
    preferred_branches: Annotated[list[str], NoDecode] = Field(default_factory=list)
    fee_holding: float = 1.00
    fee_transport: float = 1.00
    fee_return_transport: float = 1.00
    fee_home_delivery: float = 3.50

    # --- discovery / book metadata (docs/DISCOVERY.md) ------------------------------
    dnb_enabled: bool = True
    openlibrary_enabled: bool = True
    google_books_api_key: SecretStr = SecretStr("")  # optional; descriptions fallback
    metadata_min_interval_seconds: float = 1.0  # per provider
    metadata_daily_cap: int = 2000  # per provider, our own safety net
    ttl_metadata: int = 30 * 24 * 3600
    discovery_voebb_checks: int = 3  # max VÖBB lookups per discover call
    search_max_pages: int = 10  # web search "Show more": 22 hits a page, 2 requests each
    # "On the shelf at my libraries": one scoped search per preferred branch, at most this many
    search_shelf_branches: int = 3
    series_voebb_checks: int = (
        12  # max volumes checked in VÖBB per series overview (~5 requests each)
    )
    series_poll_voebb_checks: int = Field(default=2, ge=0)
    series_poll_daily_requests: int = Field(default=30, ge=0)
    series_shelf_recheck_minutes: int = Field(default=120, ge=1)
    series_no_match_days: int = Field(default=7, ge=1)
    new_releases_enabled: bool = True
    new_releases_weekday: int = 0  # Monday
    new_releases_time: time = time(10, 10)

    # --- daily canary (ROADMAP M5): one search + one item page, ~5 requests ---------
    canary_enabled: bool = False  # opt-in: for whoever maintains the parsers, not every install
    canary_time: time = time(6, 50)
    canary_query: str = "Kafka Der Process"  # any stable title with several editions
    canary_item: str = "AK03318824"  # a public catalogue record that should stay put

    # --- covers for loans (docs/COVERS.md) -------------------------------------------
    covers_enabled: bool = True
    covers_voebb_daily_requests: int = 20  # exact-edition matching; 0 = metadata covers only
    covers_recheck_days: int = 30
    # Game covers from IGDB (Twitch app credentials, docs/COVERS.md "Game covers").
    # Empty = off: console games keep their platform tiles.
    igdb_client_id: str = ""
    igdb_client_secret: SecretStr = SecretStr("")
    igdb_min_interval_seconds: float = 0.5  # IGDB allows 4 req/s
    igdb_daily_cap: int = 500  # our own safety net (API + image requests)
    igdb_lookups_per_page: int = 12  # new title lookups started by one page view
    # --- console games index (docs/GAMES.md) ------------------------------------------
    games_enabled: bool = True  # weekly background scan of the game branches
    # Platforms kept in the index: switch, switch2, ps4, ps5, xbox_one, xbox_series, ...
    # A Switch / Switch OLED / Lite only plays "switch"; a Switch 2 plays both.
    game_platforms: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["switch"])
    # Free-text queries per branch (with Medienart = Konsolenspiel); "Nintendo Switch" also
    # finds the Switch 2 titles. Each query costs 5 requests + 2 per further result page.
    game_seed_queries: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["Nintendo Switch"]
    )
    # Branches to index: VÖBB branch names or parts of them; empty = every card's
    # preferred branches (matched against VÖBB's search-scope list)
    game_branches: Annotated[list[str], NoDecode] = Field(default_factory=list)
    game_max_branches: int = 4
    game_max_pages: int = 10  # 22 titles a page
    game_refresh_days: float = 7.0  # background rescan of a branch after this
    game_scan_interval_minutes: int = 90  # at most one branch scan per interval
    # Cover images from voebb.de (/vlb/cover/<ean>, once per title). Off: on 2026-12-11 direct
    # requests got 404/403 even for covers the result list shows (docs/GAMES.md).
    game_covers_daily_requests: int = 0

    # --- distances to the branches (docs/WEB.md) -----------------------------------
    home_address: str = ""  # geocoded once via OpenStreetMap Nominatim
    home_coords: str = ""  # "52.52,13.40" - wins over home_address, no lookup  # retry an unmatched loan's exact lookup after this

    _account_configs: dict[str, AccountConfig] = PrivateAttr(default_factory=dict)

    @field_validator(
        "public_hosts",
        "active_weekdays",
        "preferred_branches",
        "accounts",
        "game_platforms",
        "game_seed_queries",
        "game_branches",
        mode="before",
    )
    @classmethod
    def _split_list(cls, value: object) -> object:
        return _split(value)

    @field_validator("account_poll_times", mode="before")
    @classmethod
    def _parse_times(cls, value: object) -> object:
        return _split(value)

    @model_validator(mode="after")
    def _build_accounts(self) -> Settings:
        self._account_configs = self._parse_accounts()
        if self.web_enabled:
            missing = [
                name
                for name, ok in (
                    (
                        "VOEBB_WEB_PUBLIC_URL",
                        self.web_public_url.startswith(("https://", "http://")),
                    ),
                    (
                        "VOEBB_WEB_SESSION_SECRET (>= 32 chars)",
                        len(self.web_session_secret.get_secret_value()) >= 32,
                    ),
                )
                if not ok
            ]
            if missing:
                raise ConfigError(
                    "web app (VOEBB_OIDC_ISSUER/CLIENT_ID or VOEBB_WEB_NO_LOGIN set) also needs: "
                    + ", ".join(missing)
                )
        if self.mcp_oauth_enabled:
            key = (
                self.mcp_oauth_signing_key.get_secret_value()
                or self.mcp_oidc_client_secret.get_secret_value()
            )
            missing = [
                name
                for name, ok in (
                    ("VOEBB_OIDC_ISSUER", bool(self.oidc_issuer)),
                    (
                        "VOEBB_PUBLIC_URL (or VOEBB_WEB_PUBLIC_URL)",
                        self.public_base_url.startswith(("https://", "http://")),
                    ),
                    (
                        "VOEBB_MCP_OIDC_CLIENT_SECRET or VOEBB_MCP_OAUTH_SIGNING_KEY (>= 32 chars)",
                        len(key) >= 32,
                    ),
                    ("VOEBB_API_TOKEN", bool(self.api_token.get_secret_value())),
                )
                if not ok
            ]
            if missing:
                raise ConfigError(
                    "MCP OAuth (VOEBB_MCP_OIDC_CLIENT_ID set) also needs: " + ", ".join(missing)
                )
        if self.web_no_login:
            host = (urlsplit(self.web_public_url).hostname or "").lower()
            if not is_lan_host(host) or host in {h.lower() for h in self.public_hosts}:
                raise ConfigError(
                    "VOEBB_WEB_NO_LOGIN=true is only allowed when VOEBB_WEB_PUBLIC_URL is a "
                    "localhost, private-IP or .lan/.local/.home.arpa/.internal address that is "
                    f"not in VOEBB_PUBLIC_HOSTS (got {host!r})"
                )
        return self

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id)

    @property
    def web_enabled(self) -> bool:
        return self.oidc_enabled or self.web_no_login

    @property
    def mcp_oauth_enabled(self) -> bool:
        return bool(self.mcp_oidc_client_id)

    @property
    def public_base_url(self) -> str:
        return (self.public_url or self.web_public_url).rstrip("/")

    def _parse_accounts(self) -> dict[str, AccountConfig]:
        if not self.accounts:
            if self.card_number and self.password.get_secret_value():
                return {
                    DEFAULT_ACCOUNT: AccountConfig(
                        DEFAULT_ACCOUNT, self.card_number, self.password, "Default"
                    )
                }
            return {}
        env = self.account_env
        if env is None:
            env_file = self.model_config.get("env_file")
            from_file = dotenv_values(env_file) if env_file and Path(env_file).exists() else {}
            env = {**{k: v for k, v in from_file.items() if v is not None}, **os.environ}
        env = {k.upper(): v for k, v in env.items()}
        configs: dict[str, AccountConfig] = {}
        prefixes: dict[str, str] = {}
        for name in self.accounts:
            name = name.casefold()
            if not ACCOUNT_NAME.match(name) or name in RESERVED_NAMES:
                raise ConfigError(
                    f"VOEBB_ACCOUNTS: invalid account name {name!r} "
                    "(use a-z, 0-9, _ or -; 'all' is reserved)"
                )
            if name in configs:
                raise ConfigError(f"VOEBB_ACCOUNTS: {name!r} is listed twice")
            prefix = f"VOEBB_ACCOUNT_{name.upper().replace('-', '_')}_"
            if prefix in prefixes:
                raise ConfigError(f"accounts {prefixes[prefix]!r} and {name!r} both use {prefix}")
            prefixes[prefix] = name

            def get(key: str, prefix: str = prefix) -> str | None:
                value = env.get(prefix + key)
                return value.strip() if value is not None and value.strip() else None

            card, password = get("CARD"), get("PASSWORD")
            if not card or not password:
                raise ConfigError(f"account {name!r}: set {prefix}CARD and {prefix}PASSWORD")
            branches = get("PREFERRED_BRANCHES")
            allow_order, allow_renew = get("ALLOW_ORDER"), get("ALLOW_RENEW")
            configs[name] = AccountConfig(
                name=name,
                card_number=card,
                password=SecretStr(password),
                display_name=get("DISPLAY_NAME") or name.capitalize(),
                preferred_branches=tuple(_split(branches)) if branches else None,  # type: ignore[arg-type]
                allow_order=_bool(allow_order, prefix + "ALLOW_ORDER") if allow_order else None,
                allow_renew=_bool(allow_renew, prefix + "ALLOW_RENEW") if allow_renew else None,
            )
        return configs

    @property
    def account_configs(self) -> dict[str, AccountConfig]:
        """Configured cards by name, in VOEBB_ACCOUNTS order (default first)."""
        return self._account_configs

    @property
    def default_account(self) -> str:
        return next(iter(self._account_configs), DEFAULT_ACCOUNT)

    @property
    def account_names(self) -> list[str]:
        """Configured names; ``['default']`` when no card is configured (local data only)."""
        return list(self._account_configs) or [DEFAULT_ACCOUNT]

    def branches_for(self, account: str) -> list[str]:
        cfg = self._account_configs.get(account)
        if cfg and cfg.preferred_branches is not None:
            return list(cfg.preferred_branches)
        return self.preferred_branches

    def allow_order_for(self, account: str) -> bool:
        cfg = self._account_configs.get(account)
        return self.allow_order if cfg is None or cfg.allow_order is None else cfg.allow_order

    def allow_renew_for(self, account: str) -> bool:
        cfg = self._account_configs.get(account)
        return self.allow_renew if cfg is None or cfg.allow_renew is None else cfg.allow_renew

    @cached_property
    def user_agent(self) -> str:
        contact = f"; {self.contact}" if self.contact else ""
        return f"voebb-gateway/0.1 (personal use{contact})"

    @property
    def has_credentials(self) -> bool:
        return bool(self._account_configs)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "gateway.sqlite3"

    @property
    def mcp_oauth_dir(self) -> Path:
        return self.data_dir / "mcp-oauth"

    @property
    def throttle_state_path(self) -> Path:
        return self.data_dir / "throttle.json"
