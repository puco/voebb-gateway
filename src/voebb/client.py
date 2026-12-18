"""High-level async client for the VÖBB catalogue and one library account.

Two independent aDIS sessions share one Throttle:

* a *public* session for catalogue search / item pages (no login), and
* an *account* session that logs in lazily and is reused while it is fresh,
  so a burst of account calls costs one login, not one per call.

Each session has its own lock: aDIS is a state machine, two flows must never
interleave on the same session.

Request cost of the main flows (budget planning, see docs/TRAFFIC_POLICY.md).
Opening a session costs 1, every form step 2 (POST + its redirect); measured with
``pytest -m live -s`` on 2026-12-11 where marked (m):

    search                    3 (m)  (start + submit; 2 on a reused session; +2 with format filter;
                                     +2 (m) per further result page, 22 hits a page)
    search_page               2      (the next page while the session still shows the page
                                     before it of the same search; otherwise the search is
                                     run again and walked: search + 2 per page)
    search_scopes             0-1    (the start page's scope dropdown; 0 on a reused session)
    branch_directory          3 (m)  (start + "Kontakt" link + redirect; 2 on a reused session)
    get_item                  2 (m)  (permalink + redirect)
    account, fresh login      9 (m)  (start, *SBK, login POST, *SZA - each with redirects)
    account, reused session   4      (*SBK, *SZA)
    renew                     account + 2
    order, dry run            8 (m)  (item permalink, Bestellen/Vormerken -> OIDC login form,
                                     login POST + redirects back to 'Bestellvorgang')
    order, placed             dry run + 2 ('Weiter') + 2 (*SBK to read the counters)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

import httpx
from bs4 import Tag

from .errors import (
    AdisError,
    AuthError,
    NetworkError,
    NotSupportedYet,
    OrderOutcomeUnknown,
    OrderRefused,
    ParseError,
    SessionExpired,
    TrafficLimited,
    UnknownItem,
    UnknownPickup,
    UnknownScope,
)
from .models import (
    Account,
    BranchInfo,
    Format,
    ItemDetail,
    Loan,
    OrderForm,
    OrderPreview,
    RenewResult,
    Reservation,
    SearchResult,
)
from .parsers import (
    ORDER_SCREEN,
    format_checkbox_ids,
    next_page_control,
    order_outcome,
    parse_account_summary,
    parse_branch_directory,
    parse_hit_count,
    parse_item_detail,
    parse_loans,
    parse_order_form,
    parse_scope_options,
    parse_search_results,
)
from .session import SCREEN_ACCOUNT, SCREEN_LOANS, AdisSession, Page, attr, cover_url, item_url
from .throttle import Throttle

log = logging.getLogger(__name__)

RENEW_BUTTON = "Markierte Medien verlängern"
CHECK_BUTTON = "Markierte Medien verlängerbar?"
ORDER_BUTTON = "Bestellen/Vormerken"  # on every item page ('Weg zum Medium')
SCOPE_ALL = "Überall suchen"  # the search box's default scope
PAGE_SIZE = 22  # hits per result page

DEFAULT_USER_AGENT = "voebb-gateway/0.1 (personal use; +https://github.com/puco/voebb-gateway)"


@dataclass(frozen=True)
class Credentials:
    card_number: str
    password: str = field(repr=False)


class VoebbClient:
    def __init__(
        self,
        throttle: Throttle,
        credentials: Credentials | None = None,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
        session_reuse_seconds: float = 300.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.throttle = throttle
        self.credentials = credentials
        self._session_kwargs = {
            "user_agent": user_agent,
            "timeout": timeout,
            "transport": transport,
        }
        self.session_reuse_seconds = session_reuse_seconds

        self._public: AdisSession | None = None
        self._public_used = 0.0
        self._public_lock = asyncio.Lock()
        # which result list the public session shows: (search key, page number, Page)
        self._public_list: tuple[tuple[str, ...], int, Page] | None = None

        self._account: AdisSession | None = None
        self._account_used = 0.0
        self._logged_in = False
        self._account_lock = asyncio.Lock()

    async def __aenter__(self) -> VoebbClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        async with self._account_lock:
            await self._drop_account(logout=True)
        async with self._public_lock:
            if self._public:
                await self._public.aclose()
                self._public = None

    def _new_session(self) -> AdisSession:
        return AdisSession(self.throttle, **self._session_kwargs)

    def _fresh(self, last_used: float) -> bool:
        return time.monotonic() - last_used < self.session_reuse_seconds

    # ================================================================ catalogue

    async def search(
        self,
        query: str,
        formats: Iterable[Format] | None = None,
        limit: int = 20,
        *,
        scope: str = "",
        max_pages: int = 1,
    ) -> list[SearchResult]:
        """Catalogue search. No login required.

        ``scope`` limits it to one branch (a value of :meth:`search_scopes`); the result
        list's availability then refers to that branch. ``max_pages`` > 1 follows the
        list's 'nächster' image button (22 hits a page, 2 requests each, works without
        JS) until the hit count is reached.
        """
        results, _total = await self.search_counted(
            query, formats, limit, scope=scope, max_pages=max_pages
        )
        return results

    async def search_counted(
        self,
        query: str,
        formats: Iterable[Format] | None = None,
        limit: int = 20,
        *,
        scope: str = "",
        max_pages: int = 1,
    ) -> tuple[list[SearchResult], int | None]:
        """:meth:`search` plus VÖBB's advertised hit count ('Treffer: 2131'; None when the
        page shows none). Same requests: the count is on the first result page."""
        wanted = list(formats or [])
        max_pages = max(1, max_pages)
        async with self._public_lock:
            self.throttle.check(3 + 2 * bool(wanted) + 2 * (max_pages - 1))
            page, results = await self._run_search(query, wanted, scope)
            total = parse_hit_count(page.soup) if results else 0
            number = 1
            if max_pages > 1 and results:
                page, results, number = await self._more_pages(page, results, max_pages - 1)
            self._remember_list(query, wanted, scope, number, page)
            return results[:limit], total

    async def search_page(
        self,
        query: str,
        formats: Iterable[Format] | None = None,
        number: int = 2,
        *,
        scope: str = "",
    ) -> list[SearchResult]:
        """Only the hits of result page ``number`` (22 a page) of a search.

        2 requests ('nächster') when the public session still shows page ``number - 1`` of
        the same search - the usual case when pages are read one after another. Otherwise
        the search is run again and walked: like :meth:`search` with ``max_pages=number``.
        Returns [] past the last page. Never loops: at most ``number - 1`` page steps.
        """
        if number <= 1:
            return await self.search(query, formats, PAGE_SIZE, scope=scope)
        wanted = list(formats or [])
        async with self._public_lock:
            page = self._list_page(query, wanted, scope, number - 1)
            at = number - 1
            if page is not None:
                self.throttle.check(2)
            else:
                self.throttle.check(3 + 2 * bool(wanted) + 2 * (number - 1))
                page, results = await self._run_search(query, wanted, scope)
                at = 1
                if not results:
                    self._remember_list(query, wanted, scope, at, page)
                    return []
            fresh: list[SearchResult] = []
            while at < number:  # bounded: one step per missing page
                step = await self._next_page(page)
                if step is None:
                    break
                page, fresh = step
                at += 1
            self._remember_list(query, wanted, scope, at, page)
            if at < number:
                return []  # the list ended before that page
            low = (number - 1) * PAGE_SIZE
            return [r for r in fresh if r.position > low]

    def search_page_cost(
        self,
        query: str,
        formats: Iterable[Format] | None = None,
        number: int = 2,
        *,
        scope: str = "",
    ) -> int:
        """Worst-case requests of :meth:`search_page` right now (for budget checks)."""
        wanted = list(formats or [])
        if number > 1 and self._list_page(query, wanted, scope, number - 1) is not None:
            return 2
        return 3 + 2 * bool(wanted) + 2 * (max(1, number) - 1)

    @staticmethod
    def _list_key(query: str, formats: list[Format], scope: str) -> tuple[str, ...]:
        return (" ".join(query.split()).casefold(), *sorted(f.name for f in formats), "@" + scope)

    def _remember_list(
        self, query: str, formats: list[Format], scope: str, number: int, page: Page
    ) -> None:
        self._public_used = time.monotonic()
        self._public_list = (self._list_key(query, formats, scope), number, page)

    def _list_page(self, query: str, formats: list[Format], scope: str, number: int) -> Page | None:
        """The open result page if the public session still shows page ``number`` of this
        search (nothing else was opened since and the session is fresh), else None."""
        if self._public_list is None or self._public is None:
            return None
        key, at, page = self._public_list
        if (
            key == self._list_key(query, formats, scope)
            and at == number
            and self._public.page is page
            and self._fresh(self._public_used)
        ):
            return page
        return None

    async def _run_search(
        self, query: str, wanted: list[Format], scope: str
    ) -> tuple[Page, list[SearchResult]]:
        """Submit the search box (+ the format filter): the first result page. The caller
        holds the public lock and has checked the budget."""
        controls = {"$Autosuggest": query, "$Button": "Suchen"}
        for attempt in (1, 2):
            page = await self._ensure_search_box()
            if scope and scope not in parse_scope_options(page.soup):
                self._public_used = time.monotonic()  # the open page stays reusable
                raise UnknownScope(f"unknown search scope {scope!r}")
            form = self._public_session.form
            if scope or (form is not None and "$Select" in form.fields):
                # a reused result page keeps the previous search's scope selected
                controls["$Select"] = scope or SCOPE_ALL
            page = await self._public_session.submit(controls)
            results = parse_search_results(page.soup)
            if not results and page.is_start_page and attempt == 1:
                await self._reset_public()  # expired session bounced us home
                continue
            break
        if wanted and results:
            page, results = await self._filter_formats(page, wanted)
        return page, results

    async def search_scopes(self) -> list[str]:
        """The search scopes VÖBB offers ('Überall suchen', 'Bibliotheksbestand', one per
        branch such as 'Pankow: Bibliothek am Wasserturm'). 0-1 requests."""
        async with self._public_lock:
            page = await self._ensure_search_box()
            self._public_used = time.monotonic()
            return parse_scope_options(page.soup)

    async def branch_directory(self) -> list[BranchInfo]:
        """'Kontakt und Standorte': every branch with address, contacts, notices, opening
        hours incl. announced special hours and service-desk notes, features and map
        coordinates. 2-3 requests (start page if needed, then the menu link + redirect)."""
        async with self._public_lock:
            self.throttle.check(3)
            page = await self._ensure_search_box()
            link = page.find_link("Kontakt")
            if link is None:
                raise AdisError("no 'Kontakt' link on the start page")
            page = await self._public_session.click(link)
            self._public_used = time.monotonic()
            if "Standorte" not in (page.screen_name or ""):
                raise AdisError(f"expected 'Kontakt und Standorte', got {page.screen_name!r}")
            return parse_branch_directory(page.soup)

    async def cover_image(self, code: str) -> tuple[bytes, str] | None:
        """The catalogue's cover image for an EAN/ISBN-13 (``/vlb/cover/<code>/s``), 1 request.
        For media without an ISBN (games) - books get theirs from DNB/Open Library."""
        if not (code.isdigit() and len(code) == 13):
            raise ValueError(f"not an EAN-13: {code!r}")
        async with self._public_lock:
            if self._public is None:
                self._public = self._new_session()
            return await self._public.fetch_image(cover_url(code))

    async def _more_pages(
        self, page: Page, results: list[SearchResult], pages: int
    ) -> tuple[Page, list[SearchResult], int]:
        """Follow 'nächster' up to ``pages`` times, stopping at the advertised hit count.
        Never loops: a list that ends early, or a page that brings nothing new, raises
        ParseError instead of returning a short list that looks complete (the games scan
        prunes titles missing from a complete scan). Returns the last page read, all
        results and that page's number. "Show more" uses :meth:`search_page`, which ends
        quietly instead."""
        total = parse_hit_count(page.soup)
        seen = {r.position for r in results}
        number = 1
        for _ in range(pages):
            if total is not None and len(seen) >= total:
                break
            step = await self._next_page(page)
            if step is None:
                if total is not None and len(seen) < total:
                    raise ParseError("catalogue pagination stopped before the advertised hit count")
                break
            page, hits = step
            number += 1
            fresh = [r for r in hits if r.position not in seen]
            if not fresh:
                raise ParseError("catalogue pagination returned no new results")
            results.extend(fresh)
            seen.update(r.position for r in fresh)
        return page, results, number

    async def _next_page(self, page: Page) -> tuple[Page, list[SearchResult]] | None:
        """One click on 'nächster' (2 requests); None on the last page."""
        button = next_page_control(page.soup)
        if button is None:
            return None
        page = await self._public_session.submit({f"{button}.x": "1", f"{button}.y": "1"})
        return page, parse_search_results(page.soup)

    async def get_item(self, item_id: str) -> ItemDetail:
        """Title detail page with per-branch copies (2 requests: permalink + its redirect)."""
        async with self._public_lock:
            self.throttle.check(2)
            if self._public is None:
                self._public = self._new_session()
            url = item_url(item_id)
            page = await self._public.get(url)
            self._public_used = time.monotonic()
            return parse_item_detail(page.soup, item_id, url)

    @property
    def _public_session(self) -> AdisSession:
        if self._public is None:
            raise AdisError("public session not started")
        return self._public

    async def _ensure_search_box(self) -> Page:
        reusable = (
            self._public is not None
            and self._public.page is not None
            and self._public.form is not None
            and "$Autosuggest" in self._public.form.fields
            and self._fresh(self._public_used)
        )
        if reusable and self._public and self._public.page:
            return self._public.page
        await self._reset_public()
        page = await self._public_session.start()
        if (
            self._public_session.form is None
            or "$Autosuggest" not in self._public_session.form.fields
        ):
            raise AdisError("no search box on the start page")
        return page

    async def _reset_public(self) -> None:
        if self._public:
            await self._public.aclose()
        self._public = self._new_session()

    async def _filter_formats(
        self, page: Page, formats: list[Format]
    ) -> tuple[Page, list[SearchResult]]:
        boxes = format_checkbox_ids(page.soup, formats)
        if not boxes:
            return page, []
        button = page.soup.find("input", attrs={"value": "Filtern"})
        if not isinstance(button, Tag):
            raise AdisError("result list has a filter tree but no 'Filtern' button")
        page = await self._public_session.submit(
            {"$CbTree_text": boxes, attr(button, "name"): "Filtern"}
        )
        return page, parse_search_results(page.soup)

    # ================================================================== account

    async def account(self) -> Account:
        """Account summary + current loans. Retries once on an expired session."""
        async with self._account_lock:
            self.throttle.check(4)  # overview and loans when logged in; login checks separately
            try:
                return await self._read_account()
            except SessionExpired:
                log.info("account session expired, logging in again")
                await self._drop_account(logout=False)
                return await self._read_account()

    async def renew(
        self, barcodes: list[str] | None = None, *, check_only: bool = False
    ) -> list[RenewResult]:
        """Renew loans by barcode (all when None). ``check_only`` asks VÖBB
        whether they *could* be renewed, without renewing.

        The renew POST is never auto-retried (not idempotent).
        """
        async with self._account_lock:
            try:
                _, loans_page = await self._open_loans()
            except SessionExpired:
                await self._drop_account(logout=False)
                _, loans_page = await self._open_loans()
            if loans_page is None:
                if barcodes:
                    raise UnknownItem(", ".join(barcodes))
                return []
            before = {loan.barcode: loan for loan in parse_loans(loans_page.soup)}
            wanted = list(before) if barcodes is None else barcodes
            if unknown := [b for b in wanted if b not in before]:
                raise UnknownItem(", ".join(unknown))
            if not wanted:
                return []

            label = CHECK_BUTTON if check_only else RENEW_BUTTON
            button = loans_page.find_submit(label)
            if button is None:
                raise AdisError(f"'{label}' button not found on the loans page")
            self.throttle.check(2)  # POST + redirect
            # What a click submits, see mjsInitButtonForElement() in aDISMain.js
            controls = [
                *(("$RTable_checkbox[]", before[b].checkbox) for b in wanted),
                (attr(button, "name"), "pressed"),
                ("source", "$B"),
                ("focus", attr(button, "data-fld")),
            ]
            page = await self._account_session.submit(controls, idempotent=False)
            self._account_used = time.monotonic()

        after = {loan.barcode: loan for loan in parse_loans(page.soup)}
        results = []
        for barcode in wanted:
            old, new = before[barcode], after.get(barcode, before[barcode])
            if check_only:
                success = not new.renewal_blocked
            else:  # a successful renewal moves the due date
                success = bool(old.due_date and new.due_date and new.due_date > old.due_date)
            results.append(
                RenewResult(
                    barcode=barcode,
                    title=new.title,
                    due_date=new.due_date,
                    success=success,
                    message=new.note,
                    checked_only=check_only,
                )
            )
        return results

    # ============================================================ orders (M4)

    async def reservations(self) -> list[Reservation]:
        """Open reservations/orders ('Vormerkungen'/'Bestellungen') of the account.

        TODO(M4): trace.py account -> click the 'Vormerkungen' entry on the overview
        (page.find_link("Vormerkung")), save + anonymise the page, write
        parsers.parse_reservations() header-driven like parse_loans().
        """
        raise NotSupportedYet("reading reservations is not implemented yet (ROADMAP M4)")

    async def order(
        self, item_id: str, pickup_branch: str, *, confirm: bool = False
    ) -> OrderPreview:
        """Order/reserve a title for pickup at ``pickup_branch`` (an 'Ausgabeort' entry;
        exact, else the one entry containing it, case-insensitive).

        Live flow [2026-12-12]: item page -> 'Bestellen/Vormerken' -> OIDC login (always
        asked, ``prompt=login``) -> 'Bestellvorgang': Ausgabeort dropdown, notification
        (Ja), 'Expressbestellung', 'Auch Lesesaalbestellung', 'Weiter' / 'Zurück'. The form
        shows **no fee**. One form per title: VÖBB picks the copy. ZLB pickup places are
        'ZLB: Amerika-Gedenkbibliothek (AGB)', 'ZLB: Berlin-Sammlungen', 'ZLB: Berliner
        Stadtbibliothek (BStB)' - there is no separate KiJuBi entry.

        ``confirm=False`` (dry run) stops on that form and returns what it offers.
        ``confirm=True`` picks the pickup place, never ticks 'Expressbestellung' (it can
        cause transport fees), clicks 'Weiter' ONCE (``idempotent=False``, never retried)
        and reads the account counters. What 'Weiter' leads to has not been seen yet
        (ROADMAP M4): if VÖBB shows a further step instead of a result, this raises
        AdisError and clicks nothing else.
        """
        async with self._account_lock:
            self.throttle.check(13 if confirm else 9)  # don't start what can't finish
            page = await self._open_order_form(item_id)
            form = parse_order_form(page.soup)
            pickup = _pick_pickup(form, pickup_branch)
            preview = OrderPreview(
                item_id=item_id,
                title=form.title,
                pickup_branch=pickup,
                pickup_options=form.pickup_options,
                message=form.hint,
            )
            if not confirm:
                return preview
            session = self._account_session
            if session.form is not None:  # never express / reading room, whatever is preset
                for name in (form.express_field, form.reading_room_field):
                    session.form.fields.pop(name, None)
            try:
                page = await session.submit(
                    {form.pickup_field: pickup, form.next_button: "Weiter"}, idempotent=False
                )
            except (NetworkError, TrafficLimited) as err:
                raise OrderOutcomeUnknown(
                    f"VÖBB did not confirm the submitted order: {err}"
                ) from err
            self._account_used = time.monotonic()
            if page.has_login_form or page.is_start_page:
                raise OrderOutcomeUnknown("VÖBB left the order flow without confirming the order")
            if page.screen_name == ORDER_SCREEN:  # still in the order process
                if page.soup.find("select", attrs={"name": form.pickup_field}):
                    raise OrderRefused(page.error_message or "VÖBB showed the order form again")
                buttons = [
                    attr(b, "value")
                    for b in page.soup.select("input[type=submit]")
                    if attr(b, "value") not in ("Suchen", "Erweiterte Suche")
                ]
                raise OrderOutcomeUnknown(
                    f"VÖBB showed a further order step (buttons {buttons}); nothing more was "
                    "clicked - check the account whether an order exists, then capture this "
                    "step (ROADMAP M4)"
                )
            placed, message = order_outcome(page.soup)
            if not placed and page.error_message:
                raise OrderOutcomeUnknown(message)
            summary = None
            try:
                overview = await session.navigate(SCREEN_ACCOUNT)
                if overview.is_logged_in:
                    summary = parse_account_summary(overview.soup)
            except (AdisError, NetworkError, TrafficLimited) as err:
                log.info("could not read account counters after order submission: %s", err)
            return replace(preview, placed=placed, message=message, summary=summary)

    async def _open_order_form(self, item_id: str) -> Page:
        """A fresh account session on the item's 'Bestellvorgang' form (login on the way).
        Call with _account_lock held; the session stays the account session afterwards."""
        if self.credentials is None:
            raise AuthError("no VÖBB credentials configured")
        await self._drop_account(logout=False)  # VÖBB asks for the password again anyway
        self._account = session = self._new_session()
        page = await session.get(item_url(item_id))
        button = page.find_submit(ORDER_BUTTON)
        if button is None:
            raise UnknownItem(f"{item_id}: no '{ORDER_BUTTON}' button on the item page")
        page = await session.submit({attr(button, "name"): ORDER_BUTTON})
        if page.has_login_form:
            page = await session.submit(
                {
                    "L#AUSW": self.credentials.card_number,
                    "LPASSW": self.credentials.password,
                    "LLOGIN": "Anmelden",
                },
                idempotent=False,  # never replay a login: failed logins can lock the card
            )
            if page.has_login_form:
                raise AuthError(
                    page.error_message or "login rejected - check card number / password"
                )
        if page.screen_name != ORDER_SCREEN:
            raise AdisError(
                f"expected the order form, got {page.screen_name or 'unknown screen'!r}"
            )
        self._logged_in = True
        self._account_used = time.monotonic()
        return page

    async def logout_if_idle(self, max_idle: float | None = None) -> bool:
        """Politely end an idle account session (call from a periodic task)."""
        max_idle = self.session_reuse_seconds if max_idle is None else max_idle
        async with self._account_lock:
            if self._account and time.monotonic() - self._account_used >= max_idle:
                await self._drop_account(logout=True)
                return True
        return False

    # -- internals (call with _account_lock held) --------------------------

    @property
    def _account_session(self) -> AdisSession:
        if self._account is None:
            raise AdisError("account session not started")
        return self._account

    async def _read_account(self) -> Account:
        overview, loans_page = await self._open_loans()
        summary = parse_account_summary(overview.soup)
        loans: list[Loan] = parse_loans(loans_page.soup) if loans_page else []
        return Account(summary=summary, loans=tuple(loans))

    async def _open_loans(self) -> tuple[Page, Page | None]:
        """Log in if needed, then return (overview page, loans page or None)."""
        overview = await self._login_or_reuse()
        if not overview.screen_name.startswith("Mein Konto"):
            overview = await self._account_session.navigate(SCREEN_ACCOUNT)
            self._assert_alive(overview)
        if overview.soup.find(string=lambda s: s and "Keine Ausleihen" in s):
            return overview, None
        loans = await self._account_session.navigate(SCREEN_LOANS)
        self._assert_alive(loans)
        if not loans.screen_name.endswith("Ausleihen"):
            raise AdisError(f"expected the loans page, got {loans.screen_name or loans.title!r}")
        self._account_used = time.monotonic()
        return overview, loans

    async def _login_or_reuse(self) -> Page:
        if self._account and self._logged_in and self._fresh(self._account_used):
            page = await self._account.navigate(SCREEN_ACCOUNT)
            self._assert_alive(page)
            return page
        # A stale session has most likely expired server-side: don't spend a request on logout.
        await self._drop_account(logout=False)
        if self.credentials is None:
            raise AuthError("no VÖBB credentials configured")
        self.throttle.check(9)  # login + loans page: don't start what we can't finish
        self._account = self._new_session()
        await self._account.start()
        page = await self._account.navigate(SCREEN_ACCOUNT)
        if not page.has_login_form:
            if page.is_start_page:
                raise SessionExpired("bounced to the start page instead of the login form")
            raise AdisError("expected the login form after 'Mein Konto'")
        page = await self._account.submit(
            {
                "L#AUSW": self.credentials.card_number,
                "LPASSW": self.credentials.password,
                "LLOGIN": "Anmelden",
            },
            idempotent=False,  # never replay a login: failed logins can lock the card
        )
        if page.has_login_form:
            raise AuthError(page.error_message or "login rejected - check card number / password")
        if not (page.is_logged_in or page.screen_name.startswith("Mein Konto")):
            raise AdisError(f"unexpected page after login: {page.screen_name or 'unknown screen'}")
        self._logged_in = True
        self._account_used = time.monotonic()
        return page

    def _assert_alive(self, page: Page) -> None:
        if (page.is_start_page and not page.is_logged_in) or page.has_login_form:
            self._logged_in = False
            raise SessionExpired("aDIS session expired")

    async def _drop_account(self, *, logout: bool) -> None:
        if self._account is None:
            return
        if logout and self._logged_in and self._account.page:
            link = self._account.page.find_link("Sitzung beenden")
            with contextlib.suppress(Exception):  # best effort, never mask the real error
                if link is not None:
                    await self._account.click(link)
        await self._account.aclose()
        self._account = None
        self._logged_in = False


def _pick_pickup(form: OrderForm, wanted: str) -> str:
    """The Ausgabeort entry for ``wanted``: exact, else the single entry containing it."""
    folded = " ".join(wanted.split()).casefold()
    if not folded:
        raise UnknownPickup("no pickup place given")
    for option in form.pickup_options:
        if " ".join(option.split()).casefold() == folded:
            return option
    hits = [o for o in form.pickup_options if folded in " ".join(o.split()).casefold()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise UnknownPickup(f"{wanted!r} matches several pickup places: {', '.join(hits)}")
    raise UnknownPickup(f"{wanted!r} is not a pickup place VÖBB offers for this title")
