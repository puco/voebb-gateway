"""MCP tools. Thin adapters over VoebbService - no VÖBB logic in here.

Design rules for tools (keep them when adding new ones):
* Every read returns ``as_of`` so the model can tell the user how fresh it is.
* ``refresh`` exists, but the service ignores it within 2 minutes of a live
  fetch - a model cannot hammer voebb.de by looping.
* Write tools default to a dry run and say so in their description.
* Errors are ToolErrors with plain-language messages that tell the model what
  to do next (use cached data, ask the user to check the password, ...).
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from pydantic_core import to_jsonable_python

from voebb import (
    AuthError,
    Format,
    Loan,
    ParseError,
    TrafficLimited,
    UnknownItem,
    VoebbError,
)

from .service import ActionNotAllowed, VoebbService

INSTRUCTIONS = """\
Gateway to one person's VÖBB account (Verbund der Öffentlichen Bibliotheken Berlins,
the Berlin public libraries) and the public VÖBB catalogue.

How to use it well:
- Answers come from a cache; every result has `as_of` saying how old it is. Mention
  the age when it matters (e.g. availability older than an hour).
- Do NOT call tools repeatedly to "check again". Use refresh=true at most once, and only
  when the user explicitly wants up-to-date data. Live requests to voebb.de are
  rate-limited and have a daily budget; if a tool says live lookups are paused, answer
  from the cached data and tell the user.
- Typical flow: search_catalog -> get_item(item_id) for per-branch availability ->
  optionally wishlist_add to be alerted when it becomes available.
- renew_loans changes the real library account. Always call it with dry_run=true first,
  show the user which items can be renewed, and only call dry_run=false after the user
  confirms.
"""

FormatName = Literal[tuple(f.name.lower() for f in Format)]  # type: ignore[valid-type]

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True, idempotentHint=True)
LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, openWorldHint=False, idempotentHint=True
)


def _friendly[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Translate library errors into actionable ToolErrors."""

    @functools.wraps(fn)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await fn(*args, **kwargs)
        except TrafficLimited as err:
            when = f" Live lookups resume around {err.retry_at:%H:%M}." if err.retry_at else ""
            raise ToolError(f"{err}. No cached data is available for this request.{when}") from err
        except AuthError as err:
            raise ToolError(
                f"VÖBB login failed: {err}. Ask the user to check the card number/password "
                "configured in the gateway. Do not retry."
            ) from err
        except UnknownItem as err:
            raise ToolError(f"These barcodes are not among the current loans: {err}") from err
        except ParseError as err:
            raise ToolError(
                f"VÖBB returned a page the gateway could not read ({err}). The site may have "
                "changed; the gateway owner has been notified."
            ) from err
        except ActionNotAllowed as err:
            raise ToolError(str(err)) from err
        except VoebbError as err:
            raise ToolError(f"VÖBB request failed: {err}") from err

    return wrapper


def _dump(value: Any) -> Any:
    return to_jsonable_python(value)


def _loan(loan: Loan) -> dict:
    data = {k: v for k, v in asdict(loan).items() if k != "checkbox"}  # internal form value
    return {**_dump(data), "days_left": loan.days_left}


def build_mcp(service: VoebbService) -> FastMCP:
    mcp = FastMCP("voebb", instructions=INSTRUCTIONS, version="0.1.0")

    # ---------------------------------------------------------------- catalogue

    @mcp.tool(annotations=READ)
    @_friendly
    async def search_catalog(
        query: Annotated[str, Field(description="Title, author, keywords or ISBN", min_length=2)],
        formats: Annotated[
            list[FormatName] | None,
            Field(description="Only these media formats, e.g. ['book', 'e_book', 'dvd']"),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=30)] = 10,
        refresh: bool = False,
    ) -> dict:
        """Search the VÖBB catalogue (all Berlin public libraries). Returns titles with
        item_id, author, year, format and a coarse availability flag. For per-branch
        availability call get_item with the item_id."""
        fmts = [Format[name.upper()] for name in formats or []]
        fetched = await service.search(query, fmts, limit, refresh=refresh)
        return {"as_of": fetched.describe(), "results": _dump(fetched.data)}

    @mcp.tool(annotations=READ)
    @_friendly
    async def get_item(
        item_id: Annotated[
            str, Field(description="Catalogue id from search_catalog, e.g. 'AK03318824'")
        ],
        refresh: bool = False,
    ) -> dict:
        """Details of one title incl. every copy: branch, shelf mark, status, due date."""
        fetched = await service.item(item_id, refresh=refresh)
        data = _dump(fetched.data)
        data["available_branches"] = fetched.data.available_branches
        return {"as_of": fetched.describe(), "item": data}

    # ------------------------------------------------------------------ account

    @mcp.tool(annotations=READ)
    @_friendly
    async def get_account(refresh: bool = False) -> dict:
        """The user's library account: current loans (title, due date, branch, barcode,
        renewals, whether renewal is blocked), reservations, items ready for pickup,
        pickup code and card expiry. Loans are sorted by due date."""
        fetched = await service.account(refresh=refresh)
        account = fetched.data
        return {
            "as_of": fetched.describe(),
            "summary": _dump(account.summary),
            "next_due": _dump(account.next_due),
            "loans": [_loan(loan) for loan in account.loans],
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
        )
    )
    @_friendly
    async def renew_loans(
        barcodes: Annotated[
            list[str] | None,
            Field(description="Barcodes from get_account. Omit to renew ALL loans."),
        ] = None,
        dry_run: Annotated[
            bool,
            Field(description="true = only ask VÖBB whether renewal is possible (default)"),
        ] = True,
    ) -> dict:
        """Renew borrowed items. With dry_run=true (default) VÖBB is only asked whether
        they can be renewed - nothing changes. Only use dry_run=false after the user
        explicitly confirmed. Renewals can fail when an item is reserved by someone else
        or the renewal limit is reached; the per-item message says why."""
        results = await service.renew(barcodes, dry_run=dry_run)
        return {"dry_run": dry_run, "results": _dump(results)}

    # ----------------------------------------------------------------- wishlist

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    @_friendly
    async def wishlist_list() -> dict:
        """Titles the user wants to be alerted about when they become available, with the
        last known availability per entry. Checked in the background; no live request."""
        return {"wishlist": _dump(await service.wishlist())}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def wishlist_add(
        item_id: Annotated[str, Field(description="Catalogue id from search_catalog")],
        title: str = "",
        author: str = "",
        note: str = "",
        branches: Annotated[
            list[str] | None,
            Field(
                description="Only alert for these branches (substring match, e.g. 'Pankow'). Omit = any."
            ),
        ] = None,
    ) -> dict:
        """Watch a title; the gateway checks it in the background during opening hours
        and notifies the user (Home Assistant / push) when a copy becomes available."""
        entry = await service.wishlist_add(
            item_id, title=title, author=author, note=note, branches=branches
        )
        return {"added": _dump(entry)}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def wishlist_remove(item_id: str) -> dict:
        """Stop watching a title."""
        return {"removed": await service.wishlist_remove(item_id)}

    # ------------------------------------------------------------------- status

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def gateway_status() -> dict:
        """Health of the gateway: requests sent to voebb.de today vs. budget, whether live
        lookups are paused, cache age, recent events (errors, renewals, alerts)."""
        return _dump(await service.status())

    return mcp
