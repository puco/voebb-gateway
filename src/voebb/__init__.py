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
    NotSupportedYet,
    OrderRefused,
    ParseError,
    SessionExpired,
    TrafficLimited,
    UnknownItem,
    UnknownPickup,
    UnknownScope,
    VoebbError,
)
from .models import (
    Account,
    AccountSummary,
    BranchInfo,
    Copy,
    Format,
    HoursBlock,
    ItemDetail,
    Loan,
    OrderForm,
    OrderPreview,
    RenewResult,
    Reservation,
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
    "BranchInfo",
    "BudgetExhausted",
    "CircuitOpen",
    "Copy",
    "Credentials",
    "Format",
    "HoursBlock",
    "ItemDetail",
    "Loan",
    "NetworkError",
    "NotSupportedYet",
    "OrderForm",
    "OrderPreview",
    "OrderRefused",
    "ParseError",
    "RenewResult",
    "Reservation",
    "SearchResult",
    "SessionExpired",
    "Throttle",
    "ThrottleStats",
    "TrafficLimited",
    "UnknownItem",
    "UnknownPickup",
    "UnknownScope",
    "VoebbClient",
    "VoebbError",
]
