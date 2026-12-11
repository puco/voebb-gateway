"""Where the VÖBB branches are, and how far each is from home (docs/WEB.md "Distances").

Branch coordinates are bundled (data/branches.json, made by scripts/branch_coords.py from
OpenStreetMap). Home comes from ``VOEBB_HOME_COORDS`` ("lat,lon", no lookup) or
``VOEBB_HOME_ADDRESS``, geocoded once via OpenStreetMap Nominatim and cached for a year.
Distances are straight-line ("as the crow flies"), not travel time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from importlib import resources
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from .config import Settings
    from .store import Store

log = logging.getLogger(__name__)

NOMINATIM = "https://nominatim.openstreetmap.org/search"
GEOCODE_TTL = 365 * 86400
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _key(name: str) -> str:
    """VÖBB spells districts both ways (Neukölln / Neukoelln): compare folded."""
    return " ".join(name.casefold().translate(_FOLD).split())


def load_branches() -> dict[str, dict]:
    raw = resources.files("gateway").joinpath("data/branches.json").read_text(encoding="utf-8")
    return json.loads(raw)


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def parse_coords(text: str) -> tuple[float, float] | None:
    match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[,; ]\s*(-?\d+(?:\.\d+)?)\s*", text or "")
    if not match:
        return None
    lat, lon = float(match[1]), float(match[2])
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


class Places:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        *,
        branches: dict[str, dict] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.branches = load_branches() if branches is None else branches
        self._by_key = {_key(n): v for n, v in self.branches.items()}
        self._by_short = {_key(n.partition(": ")[2]): v for n, v in self.branches.items()}
        self._transport = transport
        self.home: tuple[float, float] | None = parse_coords(settings.home_coords)

    async def locate_home(self) -> tuple[float, float] | None:
        """Resolve VOEBB_HOME_ADDRESS once (cached); never raises."""
        if self.home or not self.settings.home_address:
            return self.home
        address = self.settings.home_address.strip()
        key = "home:geo:" + hashlib.sha256(address.encode()).hexdigest()[:16]
        cached = await self.store.cache_get(key)
        if cached and cached.fresh:
            self.home = tuple(cached.value) if cached.value else None  # type: ignore[assignment]
            return self.home
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=15,
                headers={"User-Agent": self.settings.user_agent},
            ) as http:
                response = await http.get(
                    NOMINATIM,
                    params={"q": address, "format": "jsonv2", "limit": "1", "countrycodes": "de"},
                )
                response.raise_for_status()
                hits = response.json()
        except (httpx.HTTPError, ValueError) as err:
            log.warning("home address not geocoded (distances off until restart): %s", err)
            return None
        if not hits:
            log.warning("home address not found by Nominatim - set VOEBB_HOME_COORDS instead")
            await self.store.cache_put(key, None, 7 * 86400)
            return None
        self.home = (round(float(hits[0]["lat"]), 5), round(float(hits[0]["lon"]), 5))
        await self.store.cache_put(key, list(self.home), GEOCODE_TTL)
        log.info("home located for distances")  # not logging the address or coordinates
        return self.home

    def branch(self, name: str) -> dict | None:
        folded = _key(name)
        return self._by_key.get(folded) or self._by_short.get(_key(name.partition(": ")[2]))

    def km(self, name: str) -> float | None:
        place = self.branch(name)
        if not (self.home and place):
            return None
        return haversine_km(self.home, (place["lat"], place["lon"]))

    def all_by_distance(self) -> list[tuple[str, dict, float | None]]:
        rows = [(n, p, self.km(n)) for n, p in self.branches.items()]
        return sorted(rows, key=lambda r: (r[2] is None, r[2] or 0, r[0]))
