"""Exception hierarchy for the voebb library.

The gateway maps these to user-facing messages (MCP tool errors / HTTP status
codes), so keep them specific: an agent reacts very differently to "wrong
password" (stop, tell the human) than to "budget exhausted" (use cached data).
"""

from __future__ import annotations

from datetime import datetime


class VoebbError(Exception):
    """Base class for everything this library raises."""


class NetworkError(VoebbError):
    """voebb.de could not be reached, timed out, or answered 5xx/429."""


class AdisError(VoebbError):
    """The site returned a page we did not expect (flow or markup changed)."""


class ParseError(AdisError):
    """A page had the expected screen, but its content could not be parsed.

    This is the canary for "VÖBB changed its HTML". Never swallow it silently.
    """


class SessionExpired(AdisError):
    """aDIS silently bounced us back to the start page (session timed out)."""


class AuthError(VoebbError):
    """Card number / password rejected. Do NOT retry - repeated failed logins
    can lock the card."""


class UnknownItem(VoebbError):
    """A barcode passed to renew() is not among the account's current loans."""


class UnknownScope(VoebbError):
    """A search scope (branch) that is not in the start page's dropdown."""


class TrafficLimited(VoebbError):
    """Base for refusals by our own traffic guard (no request was sent)."""

    def __init__(self, message: str, retry_at: datetime | None = None) -> None:
        super().__init__(message)
        self.retry_at = retry_at


class BudgetExhausted(TrafficLimited):
    """The daily request budget is used up. Serve cached data instead."""


class CircuitOpen(TrafficLimited):
    """Too many consecutive failures; live requests are paused for a while."""


class UnknownPickup(VoebbError):
    """The pickup place is not in the order form's 'Ausgabeort' dropdown."""


class OrderRefused(VoebbError):
    """VÖBB did not accept an order (the form came back with a message). Nothing was placed."""


class OrderOutcomeUnknown(AdisError):
    """The final order step was attempted but VÖBB did not confirm the result."""


class NotSupportedYet(VoebbError):
    """A flow whose aDIS pages have not been captured/implemented yet (see ROADMAP)."""
