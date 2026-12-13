"""Outbound notifications: Home Assistant webhook and/or ntfy. Best effort.

Home Assistant receives a JSON body ``{"kind": ..., "title": ..., "message": ..., **data}``
on its webhook trigger; automations decide what to do with it (see
deploy/homeassistant/voebb.yaml). ntfy gets title + message as a push.
"""

from __future__ import annotations

import logging
from base64 import b64encode
from typing import Any

import httpx
from pydantic_core import to_jsonable_python

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, *, ha_webhook_url: str = "", ntfy_url: str = "") -> None:
        self.ha_webhook_url = ha_webhook_url
        self.ntfy_url = ntfy_url
        self._http = httpx.AsyncClient(timeout=10)

    @property
    def enabled(self) -> bool:
        return bool(self.ha_webhook_url or self.ntfy_url)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def send(self, kind: str, title: str, message: str, **data: Any) -> None:
        if self.ha_webhook_url:
            body = {"kind": kind, "title": title, "message": message, **to_jsonable_python(data)}
            try:
                response = await self._http.post(self.ha_webhook_url, json=body)
                response.raise_for_status()
            except httpx.HTTPStatusError as err:
                log.warning("HA webhook failed: HTTP %s", err.response.status_code)
            except (httpx.HTTPError, httpx.InvalidURL) as err:
                log.warning("HA webhook failed: %s", type(err).__name__)
        if self.ntfy_url:
            title = " ".join(title.splitlines())
            if title and not (title.isascii() and title.isprintable()):
                # ntfy accepts RFC 2047, which keeps the HTTP header ASCII.
                title = "=?UTF-8?B?" + b64encode(title.encode()).decode("ascii") + "?="
            try:
                response = await self._http.post(
                    self.ntfy_url,
                    content=message.encode(),
                    headers={"Title": title, "Tags": "books"},
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as err:
                log.warning("ntfy failed: HTTP %s", err.response.status_code)
            except (httpx.HTTPError, httpx.InvalidURL) as err:
                log.warning("ntfy failed: %s", type(err).__name__)
