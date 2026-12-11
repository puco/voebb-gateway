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
    search_scopes             0-1    (the start page's scope dropdown; 0 on a reused session)
    branch_directory          3 (m)  (start + "Kontakt" link + redirect; 2 on a reused session)
    get_item                  2 (m)  (permalink + redirect)
    account, fresh login      9 (m)  (start, *SBK, login POST, *SZA - each with redirects)
    account, reused session   4      (*SBK, *SZA)
    renew                     account + 2
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field

import httpx
from bs4 import Tag

from .errors import (
    AdisError,
    AuthError,
    NotSupportedYet,
    SessionExpired,
    UnknownItem,
    UnknownScope,
)
from .models import (
    Account,
    BranchInfo,
    Format,
    ItemDetail,
    Loan,
    OrderPreview,
    RenewResult,
    Reservation,
    SearchResult,
)
from .parsers import (
    format_checkbox_ids,
    next_page_control,
    parse_account_summary,
    parse_branch_directory,
    parse_hit_count,
    parse_item_detail,
    parse_loans,
    parse_scope_options,
    parse_search_results,
)
from .session import SCREEN_ACCOUNT, SCREEN_LOANS, AdisSession, Page, attr, cover_url, item_url
from .throttle import Throttle

log = logging.getLogger(__name__)

RENEW_BUTTON = "Markierte Medien verlängern"
CHECK_BUTTON = "Markierte Medien verlängerbar?"
SCOPE_ALL = "Überall suchen"  # the search box's default scope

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
        wanted = list(formats or [])
        max_pages = max(1, max_pages)
        async with self._public_lock:
            self.throttle.check(3 + 2 * bool(wanted) + 2 * (max_pages - 1))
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
            if max_pages > 1 and results:
                results = await self._more_pages(page, results, max_pages - 1)
            self._public_used = time.monotonic()
            return results[:limit]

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
    ) -> list[SearchResult]:
        """Follow 'nächster' up to ``pages`` times. Stops at the hit count, on the last
        page, or when a page brings nothing new - never loops."""
        total = parse_hit_count(page.soup)
        seen = {r.position for r in results}
        for _ in range(pages):
            if total is not None and len(seen) >= total:
                break
            button = next_page_control(page.soup)
            if button is None:
                break
            page = await self._public_session.submit({f"{button}.x": "1", f"{button}.y": "1"})
            fresh = [r for r in parse_search_results(page.soup) if r.position not in seen]
            if not fresh:
                break
            results.extend(fresh)
            seen.update(r.position for r in fresh)
        return results

    async def get_item(self, item_id: str) -> ItemDetail:
        """Title detail page with per-branch copies (2 requests: permalink + its redirect)."""
        async with self._public_lock:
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
            raise AdisError(f"no search box on the start page ({page.url})")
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
        """Order/reserve a title for pickup at ``pickup_branch``.

        Intended flow (to be verified with scripts/trace.py, ROADMAP M4):
          1. GET item permalink -> click 'Bestellen/Vormerken' (login if asked)
          2. choose Ausgabeort = pickup_branch in the dropdown -> 'weiter'
          3. confirmation page: parse fee + pickup -> return OrderPreview (confirm=False stops HERE)
          4. confirm=True: submit the final button ONCE with idempotent=False, then verify via
             reservations(); never retry - a duplicate order is a duplicate fee.
        """
        raise NotSupportedYet(
            "placing orders is not implemented yet - the VÖBB order pages still need to be "
            "captured (ROADMAP M4)"
        )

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
            raise AdisError(f"expected the login form after 'Mein Konto', got {page.url}")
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
            raise AdisError(f"unexpected page after login: {page.screen_name or page.url}")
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
