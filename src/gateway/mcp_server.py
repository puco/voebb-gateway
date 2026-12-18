"""MCP tools. Thin adapters over VoebbService - no VÖBB logic in here.

Design rules for tools (keep them when adding new ones):
* Every read returns ``as_of`` so the model can tell the user how fresh it is.
* ``refresh`` exists, but the service ignores it within 2 minutes of a live
  fetch - a model cannot hammer voebb.de by looping.
* Write tools default to a dry run and say so in their description.
* Errors are ToolErrors with plain-language messages that tell the model what
  to do next (use cached data, ask the user to check the password, ...).
"""

# No `from __future__ import annotations`: the tools' `account` types are built per
# server in build_mcp(), and FastMCP must resolve them from the enclosing scope.

import functools
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from books import ProviderError
from voebb import (
    AuthError,
    Format,
    Loan,
    NotSupportedYet,
    ParseError,
    TrafficLimited,
    UnknownItem,
    VoebbError,
)

from .discovery import Discovered, DiscoveryService
from .games import GamesService
from .readlog import check_read_on, mark_key
from .service import ActionNotAllowed, VoebbService
from .version import build_info

INSTRUCTIONS = """\
Gateway to VÖBB library cards (Verbund der Öffentlichen Bibliotheken Berlins, the Berlin
public libraries) and the public VÖBB catalogue.

How to use it well:
- Answers come from a cache; every result has `as_of` saying how old it is. Mention
  the age when it matters (e.g. availability older than an hour).
- Do NOT call tools repeatedly to "check again". Use refresh=true at most once, and only
  when the user explicitly wants up-to-date data. Live requests to voebb.de are
  rate-limited and have a daily budget; if a tool says live lookups are paused, answer
  from the cached data and tell the user.
- Typical flow: search_catalog -> get_item(item_id) for per-branch availability ->
  optionally wishlist_add to be alerted when it becomes available.
- Series ("which of the remaining volumes are at my library?"): call series_overview ONCE
  with the volumes you know (number + title, from the user's photo or your own knowledge)
  and the person's account - it marks what they have on loan, what is on the shelf at their
  libraries, elsewhere, all lent, or not in VÖBB. Then wishlist_add the missing ones
  (item_id from the overview; or isbn/title if VÖBB has no record yet).
- For an ongoing series subscription, use follow_series with the reader's preferences.
  Preview the change first and set dry_run=false only after the user confirms.
- Discovery: book_info / discover_books / new_releases use open bibliographic data
  (German National Library, Open Library) and cost nothing at VÖBB; only the top few
  results are checked against the VÖBB catalogue. Use your own book knowledge for
  recommendations, then ground them with these tools (reading_history shows what the
  user borrowed before).
- Getting a book: plan_pickup(item_id) lists options (walk in, hold, order to a preferred
  branch, reserve, home delivery) with VÖBB fees. Fees are charged even if the book is
  never collected - always show the fee and get an explicit yes before
  order_item(dry_run=false).
- To track a specific console or board game, find its record with search_catalog and use
  watch_game. Read its branch availability with list_watched_games. For browsing, list_games
  reads the console games index (0 requests). refresh_games only on explicit request.
- renew_loans changes the real library account. Always call it with dry_run=true first,
  show the user which items can be renewed, and only call dry_run=false after the user
  confirms.
- Several people may share this gateway, one card each (list_accounts). Account tools take
  `account` (empty = the default card). When the user says "my"/"mine", use the default
  account unless the conversation established who is speaking; ask when unclear before
  renewing or ordering. account="all" gives family views (get_account, renew_loans,
  wishlist_list).
"""

FormatName = Literal[tuple(f.name.lower() for f in Format)]  # type: ignore[valid-type]

ReadOn = Annotated[
    str,
    Field(
        description="when it was read: YYYY-MM-DD, or YYYY-MM / YYYY if that is all that is known"
    ),
]


class ReadBook(BaseModel):
    title: str = ""
    author: str = ""
    isbn: str = ""
    read_on: ReadOn = ""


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
        except ProviderError as err:
            raise ToolError(f"Book metadata services are unreachable right now ({err}).") from err
        except NotSupportedYet as err:
            raise ToolError(f"{err}. Tell the user this feature is still being built.") from err
        except ValueError as err:
            raise ToolError(str(err)) from err
        except VoebbError as err:
            raise ToolError(f"VÖBB request failed: {err}") from err

    return wrapper


def _dump(value: Any) -> Any:
    return to_jsonable_python(value)


def _loan(loan: Loan) -> dict:
    data = {k: v for k, v in asdict(loan).items() if k != "checkbox"}  # internal form value
    return {**_dump(data), "days_left": loan.days_left}


def _discovered(d: Discovered) -> dict:
    book = _dump(d.book)
    book.pop("sources", None)
    if len(book.get("isbns", [])) > 8:
        book["isbns"] = book["isbns"][:8]
    if len(book.get("description", "")) > 600:
        book["description"] = book["description"][:600] + "…"
    return {
        "book": book,
        "voebb": {
            "checked": d.voebb.checked,
            "in_catalogue": d.voebb.in_catalogue,
            "available_now": d.voebb.available_now,
            "matches": _dump(d.voebb.matches[:5]),
            "as_of": d.voebb.as_of,
            "note": d.voebb.note,
        },
    }


def _login_sub() -> str:
    """Pocket ID subject of the signed-in connector (MCP OAuth), or "" (static token)."""
    try:
        from fastmcp.server.dependencies import get_access_token

        token = get_access_token()
    except Exception:
        return ""
    claims = (token.claims if token else None) or {}
    upstream = claims.get("upstream_claims") or {}
    return str(upstream.get("sub") or claims.get("sub") or "")


def build_mcp(
    service: VoebbService,
    discovery: DiscoveryService | None = None,
    games: GamesService | None = None,
) -> FastMCP:
    mcp = FastMCP("voebb", instructions=INSTRUCTIONS, version=build_info()["version"])
    names = service.account_names
    default = service.settings.default_account
    # Generated from the settings so the model sees the valid values as an enum.
    Account = Annotated[
        Literal[("", *names)],  # type: ignore[valid-type]
        Field(description=f"Whose card: {', '.join(names)}. Empty = {default}."),
    ]
    AccountOrAll = Annotated[
        Literal[("", *names, "all")],  # type: ignore[valid-type]
        Field(
            description=f"Whose card: {', '.join(names)}, or 'all' for everyone. Empty = {default}."
        ),
    ]

    # Readers (docs/READERS.md) can be added at runtime, so they are plain strings.
    Reader = Annotated[
        str,
        Field(
            description="Whose (a reader id or name from list_accounts -> readers). Empty = "
            "you when the connector is signed in, else the default reader."
        ),
    ]

    def reader_of(value: str) -> str:
        """A single reader id: the given one, the signed-in user's, or the default."""
        if value.strip().casefold() == "all":
            raise ValueError("choose a single reader")
        if value.strip():
            return service.resolve_reader(value)
        return service.reader_for_sub(_login_sub()) or service.resolve_reader("")

    def _account_view(fetched) -> dict:
        account = fetched.data
        return {
            "as_of": fetched.describe(),
            "summary": _dump(account.summary),
            "next_due": _dump(account.next_due),
            "loans": [_loan(loan) for loan in account.loans],
        }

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

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def list_accounts() -> dict:
        """The library cards this gateway knows, with display names and what the cache
        knows about each (loan count, next due date, card validity), and the readers: the
        people whose wishes and reading are tracked (`reader` in the wishlist, reading and
        author tools), with the cards they borrow with and `you` for the signed-in user.
        No live request."""
        me = service.reader_for_sub(_login_sub())
        return {
            "accounts": _dump(await service.accounts_info()),
            "readers": [
                {"id": r.id, "name": r.name, "cards": list(r.cards), "you": r.id == me}
                for r in service.readers
            ],
        }

    @mcp.tool(annotations=READ)
    @_friendly
    async def get_account(account: AccountOrAll = "", refresh: bool = False) -> dict:
        """A library account: current loans (title, due date, branch, barcode, renewals,
        whether renewal is blocked), reservations, items ready for pickup, pickup code and
        card expiry. Loans are sorted by due date. account="all" returns every person's
        account, grouped by name."""
        if account == "all":
            out: dict[str, Any] = {}
            for name, fetched in (await service.all_accounts(refresh=refresh)).items():
                if isinstance(fetched, VoebbError):
                    out[name] = {"error": f"{type(fetched).__name__}: {fetched}"}
                else:
                    out[name] = {
                        "display_name": service.display_name(name),
                        **_account_view(fetched),
                    }
            return {"accounts": out}
        fetched = await service.account(account, refresh=refresh)
        return {"account": service.resolve(account), **_account_view(fetched)}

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
        account: AccountOrAll = "",
        dry_run: Annotated[
            bool,
            Field(description="true = only ask VÖBB whether renewal is possible (default)"),
        ] = True,
    ) -> dict:
        """Renew borrowed items on one card (or account="all": every card, all loans -
        barcodes must then be omitted). With dry_run=true (default) VÖBB is only asked
        whether they can be renewed - nothing changes. Only use dry_run=false after the user
        explicitly confirmed. Renewals can fail when an item is reserved by someone else
        or the renewal limit is reached; the per-item message says why."""
        if account == "all":
            if barcodes is not None:
                raise ValueError("with account='all' omit barcodes (barcodes belong to one card)")
            grouped: dict[str, Any] = {}
            for name in service.settings.account_configs:
                try:
                    grouped[name] = _dump(await service.renew(None, name, dry_run=dry_run))
                except (ActionNotAllowed, VoebbError) as err:
                    grouped[name] = {"error": f"{type(err).__name__}: {err}"}
            return {"dry_run": dry_run, "accounts": grouped}
        results = await service.renew(barcodes, account, dry_run=dry_run)
        return {"dry_run": dry_run, "account": service.resolve(account), "results": _dump(results)}

    # ----------------------------------------------------------------- wishlist

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    @_friendly
    async def wishlist_list(reader: Reader = "") -> dict:
        """Titles a person wants to be alerted about when they become available, with the
        last known availability per entry (reader="all": everyone's, each entry names its
        reader in `account`). Checked in the background; no live request."""
        name = "all" if reader.strip().casefold() == "all" else reader_of(reader)
        return {"wishlist": _dump(await service.wishlist(name))}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def wishlist_add(
        item_id: Annotated[
            str, Field(description="Catalogue id (search_catalog / series_overview)")
        ] = "",
        isbn: Annotated[
            str, Field(description="Without item_id: wish by ISBN/title, looked up later")
        ] = "",
        title: str = "",
        author: str = "",
        note: str = "",
        branches: Annotated[
            list[str] | None,
            Field(
                description="Only alert for these branches (substring match, e.g. 'Pankow'). Omit = any."
            ),
        ] = None,
        series: Annotated[
            str, Field(description="Series it belongs to (series_overview), shown and sorted by")
        ] = "",
        series_number: Annotated[int | None, Field(description="Its volume number")] = None,
        reader: Reader = "",
    ) -> dict:
        """Watch a title for a person; the gateway checks it in the background during
        opening hours and notifies them (Home Assistant / push) when a copy is available.
        Without item_id (book not in VÖBB yet, or not looked up) give isbn and/or title: the
        VÖBB record is found in the background."""
        account = reader_of(reader)
        if branches is None:  # alert for the reader's own libraries, like the web app
            branches = service.reader_branches(account)
        if not item_id:
            if not (isbn or title):
                raise ValueError("give an item_id, or an isbn / title")
            entry = await service.wishlist_add_book(
                account,
                isbn=isbn,
                title=title,
                author=author,
                note=note,
                branches=branches,
                series=series,
                series_number=series_number,
            )
            return {"added": _dump(entry), "pending": "VÖBB record is looked up in the background"}
        entry = await service.wishlist_add(
            item_id,
            account,
            title=title,
            author=author,
            note=note,
            branches=branches,
            series=series,
            series_number=series_number,
        )
        return {"added": _dump(entry)}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def wishlist_remove(item_id: str, reader: Reader = "") -> dict:
        """Stop watching a title."""
        return {"removed": await service.wishlist_remove(item_id, reader_of(reader))}

    # ---------------------------------------------------------- pickup & orders

    @mcp.tool(annotations=READ)
    @_friendly
    async def plan_pickup(
        item_id: Annotated[
            str, Field(description="Catalogue id from search_catalog / find_in_voebb")
        ],
        account: Account = "",
        refresh: bool = False,
    ) -> dict:
        """Best ways to get a title given the person's preferred branches: walk in (free),
        have it held, order it to a preferred branch, reserve it, or home delivery -
        each with VÖBB's fee and timing. Best option first."""
        fetched, options = await service.pickup_plan(item_id, account, refresh=refresh)
        return {
            "as_of": fetched.describe(),
            "title": fetched.data.title,
            "preferred_branches": service.settings.branches_for(service.resolve(account)),
            "options": [{**_dump(o), "summary": o.summary} for o in options],
            "fees_note": "VÖBB charges these fees even if the item is never collected.",
        }

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
        )
    )
    @_friendly
    async def order_item(
        item_id: str,
        pickup_branch: Annotated[
            str,
            Field(
                description="Branch to collect at (substring ok). Empty = first preferred branch."
            ),
        ] = "",
        account: Account = "",
        dry_run: Annotated[
            bool, Field(description="true = only preview the order and fee (default)")
        ] = True,
    ) -> dict:
        """Order or reserve a title for pickup at a branch. COSTS MONEY (usually 1-2 €, charged
        even if never collected). Call with dry_run=true first, show the fee and pickup branch,
        and use dry_run=false only after the user explicitly agreed to that fee."""
        return _dump(await service.order_item(item_id, pickup_branch, account, dry_run=dry_run))

    @mcp.tool(annotations=READ)
    @_friendly
    async def list_reservations(account: Account = "", refresh: bool = False) -> dict:
        """Open reservations/orders of a card and whether they are ready for pickup."""
        fetched = await service.reservations(account, refresh=refresh)
        return {"as_of": fetched.describe(), "reservations": _dump(fetched.data)}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    @_friendly
    async def reading_history(
        limit: Annotated[int, Field(ge=1, le=300)] = 50, reader: Reader = ""
    ) -> dict:
        """What a person read: books marked as read (read anywhere, or confirmed after a
        loan was returned) plus everything borrowed on their cards (recorded since the
        gateway runs; a shared card's loans may be someone else's). Newest first. Use it to
        ground recommendations in their taste and to avoid suggesting what they read."""
        name = reader_of(reader)
        cards = service.readers_by_id[name].cards
        return {
            "reader": name,
            "marked_read": [
                {k: m[k] for k in ("title", "author", "isbn", "item_id", "read_on", "marked_at")}
                for m in (await service.store.read_marks(name))[:limit]
            ],
            "borrowed_on_their_cards": {
                card: await service.reading_history(limit, card) for card in cards
            },
        }

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def mark_read(
        title: str = "",
        author: str = "",
        isbn: str = "",
        item_id: Annotated[str, Field(description="VÖBB catalogue id, if known")] = "",
        read_on: ReadOn = "",
        undo: bool = False,
        reader: Reader = "",
    ) -> dict:
        """Mark a book as read by a person (read anywhere, not only borrowed), or undo it.
        The web app then shows "<person> read it" wherever the book turns up. No VÖBB
        request. Give an ISBN when known; title + author also match other editions.
        read_on dates it (also dates a book that was marked before)."""
        if not (title or isbn or item_id):
            raise ValueError("give a title, isbn or item_id")
        name = reader_of(reader)
        book = {"title": title[:300], "author": author[:200], "isbn": isbn, "item_id": item_id}
        key = mark_key(**book)
        if undo:
            return {"reader": name, "unmarked": await service.store.read_unmark(name, key)}
        read_on = check_read_on(read_on)
        marked = await service.store.read_mark(
            name, key, marked_by="Claude", read_on=read_on, **book
        )
        dated = not marked and bool(read_on) and await service.store.set_read_on(name, key, read_on)
        return {"reader": name, "marked": marked, "dated": dated}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def mark_read_bulk(
        books: Annotated[
            list[ReadBook],
            Field(min_length=1, max_length=200, description="one entry per book read"),
        ],
        reader: Reader = "",
        dry_run: Annotated[
            bool,
            Field(description="true (default): only report what would be saved"),
        ] = True,
    ) -> dict:
        """Save many read books at once, e.g. transcribed from a photo of a paper reading log
        (Leseausweis / Lesepass: title and the date it was read). One reader per call. No VÖBB
        request. Call with dry_run=true first and show the user the list as understood
        (titles, dates, what is new / already marked) - handwriting is easy to misread - and
        save with dry_run=false only after they confirmed it. Books marked before get the date
        if they had none or a different one; nothing is ever removed."""
        name = reader_of(reader)
        existing = {m["key"]: m for m in await service.store.read_marks(name)}
        seen: set[str] = set()
        rows = []
        for entry in books:
            book = {
                "title": entry.title.strip()[:300],
                "author": entry.author.strip()[:200],
                "isbn": entry.isbn.strip(),
                "item_id": "",
            }
            if not (book["title"] or book["isbn"]):
                rows.append({**book, "result": "skipped: no title or isbn"})
                continue
            read_on = check_read_on(entry.read_on)
            key = mark_key(**book)
            row = {"title": book["title"], "author": book["author"], "read_on": read_on}
            if key in seen:
                rows.append({**row, "result": "duplicate in this list"})
                continue
            seen.add(key)
            old = existing.get(key)
            if old is None:
                result = "new"
            elif read_on and old.get("read_on") != read_on:
                result = "date added" if not old.get("read_on") else "date changed"
            else:
                result = "already marked"
            if not dry_run and result == "new":
                await service.store.read_mark(
                    name, key, marked_by="Claude", read_on=read_on, **book
                )
            elif not dry_run and result.startswith("date"):
                await service.store.set_read_on(name, key, read_on)
            rows.append({**row, "result": result})
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["result"]] = counts.get(row["result"], 0) + 1
        return {
            "reader": name,
            "dry_run": dry_run,
            "saved": not dry_run,
            "counts": counts,
            "books": rows,
        }

    # ---------------------------------------------------------------- discovery

    if discovery is not None:
        _register_discovery(mcp, discovery, Reader, reader_of)

    # -------------------------------------------------------------------- games

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    @_friendly
    async def list_watched_games(reader: Reader = "", refresh: bool = False) -> dict:
        """A reader's watched console and board games, with shelf marks, due dates and
        check times. Reads cached item pages by default. Refresh is capped per round."""
        return _dump(await service.list_watched_games(reader_of(reader), refresh=refresh))

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True
        )
    )
    @_friendly
    async def watch_game(
        record_id: str, reader: Reader = "", notify: bool = True, dry_run: bool = True
    ) -> dict:
        """Watch a game by its catalogue id from search_catalog. Dry run reads the item
        and previews the watch. Notifications report new shelf availability at the reader's branches."""
        result = await service.watch_game(
            record_id, reader_of(reader), notify=notify, dry_run=dry_run
        )
        return _dump({**result, "as_of": result["checked_at"]})

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
        )
    )
    @_friendly
    async def unwatch_game(record_id: str, reader: Reader = "", dry_run: bool = True) -> dict:
        """Remove a game from a reader's watch list. Dry run reports whether it is watched."""
        return await service.unwatch_game(record_id, reader_of(reader), dry_run=dry_run)

    _register_games(mcp, games or GamesService(service))

    # ------------------------------------------------------------------- status

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    async def gateway_status() -> dict:
        """Health of the gateway: requests sent to voebb.de today vs. budget, whether live
        lookups are paused, cache age, recent events (errors, renewals, alerts)."""
        return _dump(await service.status())

    return mcp


def _games_as_of(index: dict) -> str:
    if not index["as_of"]:
        return "games index is empty - no branch scanned yet (refresh_games starts one)"
    when = datetime.fromisoformat(index["as_of"])
    minutes = int((datetime.now(UTC) - when).total_seconds() // 60)
    local = when.astimezone().strftime("%Y-%m-%d %H:%M")
    return f"games index as of {local} (oldest branch scan, {minutes // 60} h old)"


def _register_games(mcp: FastMCP, games: GamesService) -> None:
    Platform = Annotated[
        str,
        Field(
            description="switch (Switch 1 / OLED / Lite), switch2, ps5, ps4, …; "
            "'' = the household's configured platforms, 'all' = any"
        ),
    ]

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    @_friendly
    async def list_games(
        platform: Platform = "",
        available_only: bool = True,
        branch: Annotated[
            str, Field(description="Only this branch (name or part of it); '' = all indexed")
        ] = "",
        query: Annotated[
            str, Field(description="Only titles containing these words (accents ignored)")
        ] = "",
        limit: Annotated[int, Field(ge=1, le=200)] = 60,
    ) -> dict:
        """Console games (Nintendo Switch by default) at the household's preferred
        branches, from the gateway's games index: title, platform, and per branch whether
        it is on the shelf. No live request - the index is rescanned weekly in the
        background; say how old it is (as_of). Games are lent for 4 weeks at the service
        desk; most can be ordered to another branch (plan_pickup)."""
        index = await games.list_games(
            platform, available_only=available_only, branch=branch, query=query
        )
        items = [
            {
                "item_id": g["item_id"],
                "title": g["title"],
                "platform": g["platform"],
                "year": g["year"],
                "available_at": [b["short"] for b in g["branches"] if b["available"]],
                "lent_at": [b["short"] for b in g["branches"] if b["available"] is False],
            }
            for g in index["games"]
        ]
        out = {
            "as_of": _games_as_of(index),
            "count": len(items),
            "games": items[:limit],
            "truncated": len(items) > limit,
            "branches": index["branches"],
        }
        if cut := [b for b in index["branches"] if b["truncated"]]:
            out["warning"] = "index incomplete: " + "; ".join(
                f"{b['short']}: VÖBB lists {b['advertised']}, index has {b['games']}" for b in cut
            )
        return out

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, openWorldHint=True, idempotentHint=True
        )
    )
    @_friendly
    async def refresh_games(
        branch: Annotated[
            str, Field(description="Branch to rescan (name or part of it); '' = the stalest")
        ] = "",
    ) -> dict:
        """Rescan one branch's games live (~5-25 VÖBB requests, at most once a day per
        branch). Only when the user explicitly wants fresher data than list_games has."""
        return await games.refresh(branch)


def _register_discovery(
    mcp: FastMCP, discovery: DiscoveryService, Reader: Any, reader_of: Callable[[str], str]
) -> None:
    @mcp.tool(annotations=READ)
    @_friendly
    async def book_info(isbn: str = "", title: str = "", author: str = "") -> dict:
        """Bibliographic details (all edition ISBNs, subjects, series, description, cover)
        from the German National Library / Open Library. No VÖBB request."""
        if not (isbn or title):
            raise ValueError("give an isbn or a title")
        book = await discovery.book_info(isbn=isbn, title=title, author=author)
        return {"book": _dump(book) if book else None}

    @mcp.tool(annotations=READ)
    @_friendly
    async def find_in_voebb(
        isbn: str = "", title: str = "", author: str = "", refresh: bool = False
    ) -> dict:
        """Is this book (any edition/format) in the VÖBB catalogue and on a shelf? Resolves
        all ISBNs of the work, then runs ONE VÖBB search and matches editions. Use the
        item_id of a match with plan_pickup."""
        if not (isbn or title):
            raise ValueError("give an isbn or a title")
        found = await discovery.find_in_voebb(
            isbn=isbn, title=title, author=author, refresh=refresh
        )
        return _discovered(found) if found else {"book": None}

    @mcp.tool(annotations=READ)
    @_friendly
    async def discover_books(
        query: Annotated[str, Field(description="Free text, e.g. 'Brandenburg Dorfroman'")] = "",
        author: str = "",
        subject: str = "",
        similar_to_isbn: Annotated[
            str, Field(description="Find books sharing this book's main subject")
        ] = "",
        limit: Annotated[int, Field(ge=1, le=20)] = 8,
        check_voebb: bool = True,
        language: Annotated[
            str, Field(description="Only books in this language, ISO 639-2: ger, eng, slo, …")
        ] = "",
    ) -> dict:
        """Find books via open bibliographic data and show VÖBB availability for the top
        few (the rest say 'not checked' to protect the VÖBB request budget)."""
        if not (query or author or subject or similar_to_isbn):
            raise ValueError("give at least one of query, author, subject, similar_to_isbn")
        found = await discovery.discover(
            query=query,
            author=author,
            subject=subject,
            similar_to_isbn=similar_to_isbn,
            limit=limit,
            check_voebb=check_voebb,
            language=language.strip().lower()[:3],
        )
        return {"results": [_discovered(d) for d in found]}

    @mcp.tool(annotations=READ)
    @_friendly
    async def series_overview(
        series: Annotated[str, Field(description="Series name, e.g. 'Die drei !!!'")] = "",
        volumes: Annotated[
            list[dict] | None,
            Field(
                description="Known volumes [{number, title, isbn?, author?}] - preferred; "
                "without it the volumes come from library metadata (may have gaps)"
            ),
        ] = None,
        author: str = "",
        reader: Reader = "",
        branches: Annotated[
            list[str] | None,
            Field(description="Branches that count as 'yours'. Omit = the person's favourites"),
        ] = None,
        max_checks: Annotated[int, Field(ge=0, le=20)] = 12,
    ) -> dict:
        """Each volume of a series and its state for one person: on_loan (by whom, due),
        at_your_libraries (branches with a copy on the shelf), elsewhere, all_lent
        (earliest due), not_in_voebb. Loans cost nothing; each other volume ~5 VÖBB
        requests (cached), at most max_checks per call - the rest say not_checked."""
        overview = await discovery.series_overview(
            series=series,
            author=author,
            volumes=volumes,
            account=reader_of(reader),
            branches=branches,
            max_checks=max_checks,
        )
        counts: dict[str, int] = {}
        for v in overview.volumes:
            counts[v.status] = counts.get(v.status, 0) + 1
        return {
            "series": overview.series,
            "account": overview.account,
            "your_libraries": overview.preferred,
            "summary": counts,
            "volumes": [
                {
                    "number": v.number,
                    "series": v.series or overview.series,  # a continuation has its own numbers
                    "title": v.book.title,
                    "isbn": v.book.isbn,
                    "status": v.status,
                    "item_id": v.item_id,
                    "branches_on_shelf": v.branches,
                    "due": v.earliest_due.isoformat() if v.earliest_due else None,
                    "on_loan_by": v.on_loan_by,
                    "note": v.note,
                }
                for v in overview.volumes
            ],
            "voebb_checked": overview.checked,
        }

    @mcp.tool(annotations=READ)
    @_friendly
    async def list_followed_series(
        reader: Reader = "", key: str = "", refresh: bool = False
    ) -> dict:
        """List subscriptions and each next volume. Give a series key for its full reading
        progress and pickup run. The list uses cached VÖBB data unless refresh is requested."""
        reader_id = reader_of(reader)
        if key:
            overview = await discovery.series_follow.followed_series_overview(
                reader_id, key, refresh=refresh
            )
            return _dump(overview.as_dict(detail=True))
        overviews = await discovery.series_follow.list_followed_series(reader_id, refresh=refresh)
        return _dump(
            {
                "reader": reader_id,
                "as_of": datetime.now(UTC).isoformat(),
                "count": len(overviews),
                "series": [overview.as_dict() for overview in overviews],
            }
        )

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def follow_series(
        series: str,
        reader: Reader = "",
        author: str | None = None,
        dnb_series_ids: list[str] | None = None,
        language: str | None = None,
        in_order: bool | None = None,
        watch_ahead: Annotated[int | None, Field(ge=0)] = None,
        notify_shelf: bool | None = None,
        notify_new: bool | None = None,
        dry_run: bool = True,
    ) -> dict:
        """Follow or update a reader's series. Language is ISO 639-2 (empty for any).
        For in-order reading, watch_ahead=1 watches the next volume, 0 watches all eligible
        unread volumes. Omitted settings keep their current values. Preview by default.
        Set dry_run=false only after the user confirms."""
        follow = await discovery.series_follow.follow_series(
            series,
            reader_of(reader),
            author=author,
            dnb_series_ids=dnb_series_ids,
            language=language,
            in_order=in_order,
            watch_ahead=watch_ahead,
            notify_shelf=notify_shelf,
            notify_new=notify_new,
            dry_run=dry_run,
        )
        return {"dry_run": dry_run, "follow": _dump(follow)}

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, openWorldHint=False, idempotentHint=True
        )
    )
    @_friendly
    async def unfollow_series(key: str, reader: Reader = "", dry_run: bool = True) -> dict:
        """Stop following a series by key. Preview by default. Set dry_run=false only after
        the user confirms."""
        followed = await discovery.series_follow.unfollow_series(
            reader_of(reader), key, dry_run=dry_run
        )
        return {"dry_run": dry_run, "would_remove" if dry_run else "removed": followed}

    @mcp.tool(annotations=READ)
    @_friendly
    async def new_releases(author: str, years_back: Annotated[int, Field(ge=0, le=5)] = 1) -> dict:
        """Recent titles by an author (from national library data). No VÖBB request;
        follow up with find_in_voebb for the ones the user cares about."""
        books = await discovery.recent_titles(author, years_back=years_back)
        return {"author": author, "titles": _dump(books)}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def follow_author(name: str, reader: Reader = "") -> dict:
        """Get a weekly alert when a new book by this author appears (and whether VÖBB has it)."""
        await discovery.follow(name, reader_of(reader))
        return {"following": [a["name"] for a in await discovery.followed(reader_of(reader))]}

    @mcp.tool(annotations=LOCAL_WRITE)
    @_friendly
    async def unfollow_author(name: str, reader: Reader = "") -> dict:
        """Stop new-release alerts for an author."""
        return {"removed": await discovery.unfollow(name, reader_of(reader))}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    @_friendly
    async def list_followed_authors(reader: Reader = "") -> dict:
        """Authors with new-release alerts and when they were last checked."""
        return {"authors": await discovery.followed(reader_of(reader))}
