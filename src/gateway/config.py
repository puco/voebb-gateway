"""Settings, from environment variables (prefix VOEBB_) or a .env file.

See .env.example for the full annotated list.
"""

from __future__ import annotations

from datetime import time
from functools import cached_property
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="VOEBB_", env_file=".env", extra="ignore")

    # --- VÖBB account -------------------------------------------------------
    card_number: str = ""  # library card number ("Ausweisnummer")
    password: SecretStr = SecretStr("")

    # --- gateway access -----------------------------------------------------
    api_token: SecretStr = SecretStr("")  # bearer token for /mcp and /api - REQUIRED
    # Public hostname(s) the gateway is reached under (Cloudflare Tunnel etc.).
    # Used for MCP DNS-rebinding protection. Localhost is always allowed.
    public_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    host: str = "0.0.0.0"
    port: int = 8080
    log_level: str = "INFO"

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
    stale_grace: int = 7 * 24 * 3600  # serve stale data this long when live is unavailable

    # --- poller ---------------------------------------------------------------
    poller_enabled: bool = True
    account_poll_times: Annotated[list[time], NoDecode] = Field(
        default_factory=lambda: [time(7, 40), time(18, 20)]
    )
    wishlist_interval_minutes: int = 20  # checks ONE item per tick
    wishlist_recheck_hours: float = 6.0  # min age before an item is checked again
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
    new_releases_enabled: bool = True
    new_releases_weekday: int = 0  # Monday
    new_releases_time: time = time(10, 10)

    @field_validator("public_hosts", "active_weekdays", "preferred_branches", mode="before")
    @classmethod
    def _split_list(cls, value: object) -> object:
        return _split(value)

    @field_validator("account_poll_times", mode="before")
    @classmethod
    def _parse_times(cls, value: object) -> object:
        return _split(value)

    @cached_property
    def user_agent(self) -> str:
        contact = f"; {self.contact}" if self.contact else ""
        return f"voebb-gateway/0.1 (personal use{contact})"

    @property
    def has_credentials(self) -> bool:
        return bool(self.card_number and self.password.get_secret_value())

    @property
    def db_path(self) -> Path:
        return self.data_dir / "gateway.sqlite3"

    @property
    def throttle_state_path(self) -> Path:
        return self.data_dir / "throttle.json"
