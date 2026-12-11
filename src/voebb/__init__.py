"""Async client for the VÖBB (Verbund der Öffentlichen Bibliotheken Berlins) web catalogue.

Dependency-light on purpose (httpx, bs4, lxml) so it can be reused outside the gateway,
e.g. in a Home Assistant integration.
"""

from .client import Credentials, VoebbClient
from .errors import (
    AdisError,
    AuthError,
    BudgetExhausted,
    CircuitOpen,
    NetworkError,
    ParseError,
    SessionExpired,
    TrafficLimited,
    UnknownItem,
    VoebbError,
)
from .models import (
    Account,
    AccountSummary,
    Copy,
    Format,
    ItemDetail,
    Loan,
    RenewResult,
    SearchResult,
)
from .session import BACKGROUND
from .throttle import Throttle, ThrottleStats

__all__ = [
    "BACKGROUND",
    "Account",
    "AccountSummary",
    "AdisError",
    "AuthError",
    "BudgetExhausted",
    "CircuitOpen",
    "Copy",
    "Credentials",
    "Format",
    "ItemDetail",
    "Loan",
    "NetworkError",
    "ParseError",
    "RenewResult",
    "SearchResult",
    "SessionExpired",
    "Throttle",
    "ThrottleStats",
    "TrafficLimited",
    "UnknownItem",
    "VoebbClient",
    "VoebbError",
]
