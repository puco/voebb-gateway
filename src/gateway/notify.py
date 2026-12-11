"""Outbound notifications: Home Assistant webhook and/or ntfy. Best effort.

Home Assistant receives a JSON body ``{"kind": ..., "title": ..., "message": ..., **data}``
on its webhook trigger; automations decide what to do with it (see
deploy/homeassistant/voebb.yaml). ntfy gets title + message as a push.
"""

from __future__ import annotations

import logging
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
                await self._http.post(self.ha_webhook_url, json=body)
            except httpx.HTTPError as err:
                log.warning("HA webhook failed: %s", err)
        if self.ntfy_url:
            try:
                await self._http.post(
                    self.ntfy_url,
                    content=message.encode(),
                    headers={
                        "Title": title.encode("utf-8").decode("latin-1", "ignore"),
                        "Tags": "books",
                    },
                )
            except httpx.HTTPError as err:
                log.warning("ntfy failed: %s", err)
