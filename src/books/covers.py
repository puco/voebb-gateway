"""Cover images by ISBN from open sources - never from voebb.de.

Sources, in order:

* DNB's MVB cover service (``portal.dnb.de/opac/mvb/cover``) - the same VLB images the
  VÖBB catalogue shows, best coverage for German titles.
* Open Library covers (``?default=false`` makes a missing cover a 404).

Both answer 404 for "no cover". Anything that is not a real image (tiny placeholder,
HTML error page) counts as "no cover". Network errors raise ProviderError so callers do
not cache a temporary failure as "no cover".
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from .providers import ProviderError
from .ratelimit import RateLimiter

SOURCES = (
    ("dnb", "https://portal.dnb.de/opac/mvb/cover", lambda isbn: {"isbn": isbn}),
    (
        "openlibrary",
        "https://covers.openlibrary.org/b/isbn/{isbn}-M.jpg",
        lambda isbn: {"default": "false"},
    ),
)
MIN_BYTES = 1000  # 1x1 placeholders and empty answers are smaller
MAX_BYTES = 2_000_000


@dataclass(frozen=True, slots=True)
class Cover:
    data: bytes
    content_type: str
    source: str


class CoverFetcher:
    def __init__(
        self,
        *,
        user_agent: str,
        limiter: RateLimiter,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.limiter = limiter
        self.http = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": user_agent},
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def fetch(self, isbn: str) -> Cover | None:
        """The first real cover image for ``isbn`` (ISBN-13), or None if no source has one."""
        failed = 0
        for name, url, params in SOURCES:
            async with self.limiter.slot():
                try:
                    response = await self.http.get(url.format(isbn=isbn), params=params(isbn))
                except httpx.HTTPError:
                    failed += 1
                    continue
            if response.status_code == 404:
                continue
            if response.status_code >= 400:
                failed += 1
                continue
            content_type = response.headers.get("content-type", "").split(";")[0].strip()
            if (
                content_type.startswith("image/")
                and MIN_BYTES <= len(response.content) <= MAX_BYTES
            ):
                return Cover(response.content, content_type, name)
        if failed == len(SOURCES):
            raise ProviderError("all cover sources failed")
        return None
