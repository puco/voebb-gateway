"""The aDIS/BMS form protocol, async.

www.voebb.de runs aDIS/BMS (a|S|tec). All state lives on the server:

* every page holds one ``<form name="Form0">``; every interaction (even plain
  navigation) is a POST of the *whole* form plus one control naming the click;
* ``_sid`` (in the form action path), ``identity`` and ``requestCount``
  rotate on every response, so the form is re-read after *every* request;
* JS-wired nav links are emulated by posting ``keyCode=0`` and
  ``selected="ZTEXT" padded to 12 chars + screen code`` (e.g. ``*SBK``);
* an expired session does not error - the server silently serves the start
  page again.

Protocol knowledge comes from voebb-sync (MIT) and home-assistant-voebb
(Apache-2.0); see NOTICE and docs/ADISWEB.md.

Every HTTP exchange goes through ``Throttle.slot()``. There is deliberately no
way to send a request around it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import urlencode, urljoin

import httpx
from bs4 import BeautifulSoup, Tag

from .errors import AdisError, NetworkError
from .throttle import Throttle

log = logging.getLogger(__name__)

BASE_URL = "https://www.voebb.de"
START_URL = f"{BASE_URL}/aDISWeb/app/prod00"
SELECT_PREFIX = "ZTEXT".ljust(12)  # mirrors htmlOnLink() in aDISMain.min.js

# Screen codes passed to htmlOnLink() by the site's own JS
SCREEN_ACCOUNT = "*SBK"  # Mein Konto
SCREEN_LOANS = "*SZA"  # Mein Konto - Ausleihen

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MIN_IMAGE_BYTES = 500
IMAGE_ACCEPT = "image/avif,image/webp,image/png,image/jpeg,*/*;q=0.8"

FormValue = str | list[str]
Controls = Mapping[str, FormValue] | Sequence[tuple[str, str]]


def attr(tag: Tag | None, name: str, default: str = "") -> str:
    """An attribute as plain str (bs4 returns lists for class/rel)."""
    if tag is None:
        return default
    value = tag.get(name, default)
    if isinstance(value, list):
        return " ".join(str(v) for v in value)
    return default if value is None else str(value)


def cover_url(code: str, size: str = "s") -> str:
    """Cover image the result list shows (VLB, by EAN/ISBN-13), size as on the result list."""
    return f"{BASE_URL}/vlb/cover/{code}/{size}"


def item_url(item_id: str) -> str:
    """Permalink of a title, e.g. item_id 'AK03318824'."""
    return f"{START_URL}?sp=SPROD00&sp=S{item_id}"


@dataclass
class FormState:
    action: str
    fields: dict[str, str] = field(default_factory=dict)


# aDISWeb binds clicks to tiny JS handlers, e.g.
#   function fn2(e){ e.preventDefault(); top.htmlOnLink("*SBK");}
#   document.getElementById("idfn2")?.addEventListener("click", fn2, false);
_LISTENER_RE = re.compile(
    r'getElementById\("(?P<id>[^"]+)"\)\?\.addEventListener\("click",\s*(?P<fn>\w+)'
)
_FUNCTION_RE = r"function\s+{fn}\s*\([^)]*\)\s*\{{(?P<body>[^}}]*)\}}"
_LINK_RE = re.compile(r"htmlOnLink\(\s*[\"'](?P<code>[^\"']*)[\"']")
_BUTTON_RE = re.compile(r"mjsOnScriptButtonClicked\(\s*\w+\s*,\s*'[^']*'\s*,\s*'(?P<field>[^']*)'")
_INTERNAL_LINK_RE = re.compile(r"mjsOnInternalLinkClicked\(\s*\w+\s*,\s*'(?P<field>[^']*)'")


class Page:
    """One fetched page plus the helpers to read its state."""

    def __init__(self, url: str, html: str) -> None:
        self.url = url
        self.html = html
        self.soup = BeautifulSoup(html, "lxml")

    # -- identity of the page ---------------------------------------------

    @property
    def title(self) -> str:
        return self.soup.title.get_text(strip=True) if self.soup.title else ""

    @property
    def screen_name(self) -> str:
        """'Mein Konto - Ausleihen' etc., from ``<h1>Aktuelle Seite: …</h1>``.

        More reliable than <title> (which changed in Sept 2026 per voebb-sync).
        """
        h1 = self.soup.find("h1")
        text = h1.get_text(" ", strip=True) if h1 else ""
        return " ".join(text.removeprefix("Aktuelle Seite:").split())

    @property
    def is_start_page(self) -> bool:
        return self.title.startswith("Startseite")

    @property
    def is_logged_in(self) -> bool:
        # the login/logout button's name prefix varies per screen (SUO1_, ZLO1_, S1W5_, ...);
        # 'Sitzung beenden' is only a fallback: anonymous pages have it too
        button = self.soup.find("input", attrs={"name": re.compile(r"_AUTHFU_1$")})
        if button is not None:
            return attr(button, "value") == "Abmelden"
        return self.find_link("Sitzung beenden") is not None

    @property
    def has_login_form(self) -> bool:
        return self.soup.find("input", attrs={"name": "LPASSW"}) is not None

    @property
    def error_message(self) -> str | None:
        for el in self.soup.select(".fehler, .error, [role=alert]"):
            if text := el.get_text(" ", strip=True):
                return text
        return None

    # -- form -------------------------------------------------------------

    def form(self) -> FormState | None:
        form = self.soup.find("form", attrs={"name": "Form0"}) or self.soup.find("form")
        if not isinstance(form, Tag):
            return None
        fields: dict[str, str] = {}
        for inp in form.find_all("input"):
            name = attr(inp, "name")
            if not name:
                continue
            kind = (attr(inp, "type") or "text").lower()
            if kind in ("submit", "button", "image", "reset"):
                continue  # only sent when clicked
            if kind in ("checkbox", "radio") and not inp.has_attr("checked"):
                continue
            fields[name] = attr(inp, "value")
        for sel in form.find_all("select"):
            name = attr(sel, "name")
            if not name:
                continue
            chosen = sel.find("option", selected=True) or sel.find("option")
            fields[name] = attr(chosen, "value") if isinstance(chosen, Tag) else ""
        if "scriptEnabled" in fields:  # mirrors prepareFormSubmission() in aDISMain.js
            fields["scriptEnabled"] = "true"
        return FormState(action=urljoin(self.url, attr(form, "action")), fields=fields)

    def find_link(self, text: str) -> Tag | None:
        for link in self.soup.find_all("a"):
            if text in link.get_text(" ", strip=True) or text in attr(link, "title"):
                return link
        return None

    def find_submit(self, label: str) -> Tag | None:
        return self.soup.find("input", attrs={"type": "submit", "value": label})

    def action_for(self, element: Tag) -> dict[str, str]:
        """The form controls a browser click on ``element`` would submit."""
        code = f"{attr(element, 'onclick')} {attr(element, 'href')}"
        if element_id := attr(element, "id"):
            for match in _LISTENER_RE.finditer(self.html):
                if match["id"] == element_id:
                    body = re.search(_FUNCTION_RE.format(fn=re.escape(match["fn"])), self.html)
                    if body:
                        code += " " + body["body"]
        if link := _LINK_RE.search(code):
            return {"keyCode": "0", "selected": SELECT_PREFIX + link["code"]}
        if button := _BUTTON_RE.search(code) or _INTERNAL_LINK_RE.search(code):
            return {button["field"]: "pressed"}
        if element.name == "input" and (name := attr(element, "name")):
            return {name: attr(element, "value")}
        raise AdisError(f"don't know how to click {element.name}#{element_id} on {self.url}")


class AdisSession:
    """Drives the aDIS state machine one (throttled) click at a time.

    Not safe for concurrent use - VoebbClient serialises flows with a lock.
    """

    def __init__(
        self,
        throttle: Throttle,
        *,
        user_agent: str,
        timeout: float = 30.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.throttle = throttle
        self.max_retries = max_retries
        self.http = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        self.page: Page | None = None
        self.form: FormState | None = None

    async def aclose(self) -> None:
        await self.http.aclose()

    # -- transport --------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        data: list[tuple[str, str]] | None = None,
        referer: str | None = None,
        idempotent: bool = True,
    ) -> Page:
        response = await self._exchange(
            method, url, data=data, referer=referer, idempotent=idempotent
        )
        return self._absorb(Page(str(response.url), response.text))

    async def _exchange(
        self,
        method: str,
        url: str,
        *,
        data: list[tuple[str, str]] | None = None,
        referer: str | None = None,
        idempotent: bool = True,
        missing_ok: bool = False,
        accept: str | None = None,
    ) -> httpx.Response:
        """The only HTTP call site. ``missing_ok``: a 404 is an answer, not a failure."""
        headers: dict[str, str] = {"Accept": accept} if accept else {}
        content: bytes | None = None
        if data is not None:
            # Encode ourselves: keeps repeated fields ($RTable_checkbox[]) in order.
            content = urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if referer:
            headers["Referer"] = referer
            if data is not None:  # browsers send Origin on POSTs, not on image GETs
                headers["Origin"] = BASE_URL
        attempt = 0
        while True:
            request = self.http.build_request(method, url, content=content, headers=headers)
            for hop in range(self.http.max_redirects + 1):
                async with self.throttle.slot():
                    started = time.perf_counter()
                    try:
                        response = await self.http.send(request)
                    except httpx.RequestError as err:
                        self.throttle.failure()
                        error = NetworkError(f"{request.method} failed: {type(err).__name__}")
                        break
                    self.throttle.record_latency(time.perf_counter() - started)
                    if redirect := response.next_request:
                        if hop == self.http.max_redirects:
                            self.throttle.failure()
                            raise NetworkError("VÖBB redirect limit reached")
                        if not idempotent and redirect.method not in {"GET", "HEAD"}:
                            raise NetworkError("VÖBB asked to repeat a non-idempotent request")
                        request = redirect
                        continue
                    if response.status_code in RETRY_STATUSES:
                        retry_after = _retry_after(response)
                        self.throttle.failure(retry_after=retry_after)
                        error = NetworkError(f"{request.method} -> HTTP {response.status_code}")
                        break
                    elif response.status_code == 404 and missing_ok:
                        self.throttle.success()
                        return response
                    elif response.status_code >= 400:
                        # 403 & co. may mean we are being blocked: count it, never retry
                        self.throttle.failure()
                        raise NetworkError(f"{request.method} -> HTTP {response.status_code}")
                    else:
                        self.throttle.success()
                        return response
            # Only replay requests that cannot change the account (navigation).
            if not idempotent or attempt >= self.max_retries:
                raise error
            attempt += 1
            log.info("retrying VÖBB request (%d/%d): %s", attempt, self.max_retries, error)
            await asyncio.sleep(2**attempt)

    def _absorb(self, page: Page) -> Page:
        """Make ``page`` current and re-read the rotating form state."""
        self.page = page
        self.form = page.form()
        return page

    # -- protocol ---------------------------------------------------------

    async def start(self) -> Page:
        """Open a fresh server session on the start page."""
        return await self._request("GET", START_URL)

    async def get(self, url: str) -> Page:
        return await self._request("GET", url)

    async def fetch_image(self, url: str) -> tuple[bytes, str] | None:
        """A static image (catalogue cover) on voebb.de, through the throttle like any page.
        Does not touch the form state. None when it is missing or not a real image."""
        if not url.startswith(BASE_URL + "/"):
            raise AdisError(f"not a voebb.de URL: {url}")
        # like the <img> on a result list: with the catalogue as referer (hotlink check)
        response = await self._exchange(
            "GET", url, referer=START_URL, missing_ok=True, accept=IMAGE_ACCEPT
        )
        kind = response.headers.get("content-type", "").split(";")[0].strip()
        if response.status_code != 200 or not kind.startswith("image/") or "svg" in kind:
            return None
        if len(response.content) < MIN_IMAGE_BYTES:  # 1x1 placeholders
            return None
        return response.content, kind

    async def submit(
        self,
        controls: Controls | None = None,
        *,
        idempotent: bool = True,
        include_form: bool = True,
    ) -> Page:
        """POST the current form plus the clicked control(s).

        ``controls`` may be a mapping (list values become repeated fields) or a
        sequence of pairs. Set ``idempotent=False`` for anything that changes
        the account (renew, reserve) - those are never retried automatically.
        """
        if self.form is None or self.page is None:
            raise AdisError("submit() without a current form - call start() first")
        clicked = _pairs(controls or {})
        overridden = {key for key, _ in clicked}  # a control replaces the form's own value
        pairs: list[tuple[str, str]] = (
            [(k, v) for k, v in self.form.fields.items() if k not in overridden]
            if include_form
            else []
        )
        pairs.extend(clicked)
        return await self._request(
            "POST", self.form.action, data=pairs, referer=self.page.url, idempotent=idempotent
        )

    async def navigate(self, screen_code: str) -> Page:
        """Follow a JS-wired navigation link, e.g. ``*SBK`` (Mein Konto)."""
        return await self.submit({"keyCode": "0", "selected": SELECT_PREFIX + screen_code})

    async def click(self, element: Tag) -> Page:
        if self.page is None:
            raise AdisError("click() before start()")
        return await self.submit(self.page.action_for(element))


def _pairs(controls: Controls) -> list[tuple[str, str]]:
    if isinstance(controls, Mapping):
        out: list[tuple[str, str]] = []
        for key, value in controls.items():
            if isinstance(value, list):
                out.extend((key, v) for v in value)
            else:
                out.append((key, value))
        return out
    return list(controls)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value and value.strip().isdigit():
        return float(value)
    return None
