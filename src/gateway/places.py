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


# Short names for the branch list ("KiJuBi", "Wasserturm"); the rest follow SHORT_RULES.
SHORT = {
    "ZLB: Amerika-Gedenkbibliothek (AGB)": "AGB",
    "ZLB: Berliner Stadtbibliothek (BStB)": "BStB",
    "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum": "KiJuBi",
    "ZLB Kinder- und Jugendbibliothek": "KiJuBi",
    "ZLB Zentral- und Landesbibliothek": "ZLB",
    "ZLB: Außenmagazin": "ZLB Magazin",
    "Friedrichshain-Kreuzberg: Mittelpunktbibliothek Wilhelm Liebknecht / Namik Kemal": "Liebknecht/Kemal",
    "Friedrichshain-Kreuzberg: Schulbibliothek Blücherstr. (nicht öffentlich)": "Schulbibl. Blücherstr.",
    "Marzahn-Hellersdorf: Musikbibliothek (in der Mark-Twain-Bibliothek)": "Musikbibl. Mark Twain",
    "Neukoelln: Heimatmuseum Neukölln (kein Ausgabeort)": "Museum Neukölln",
    "Pankow: Museum Pankow - Termin nach Absprache": "Museum Pankow",
    "Reinickendorf: Bibliothek am Schäfersee  Stadtteilbibliothek Reinickendorf-Ost": "Schäfersee",
    "Reinickendorf: Bibliothek Reinickendorf - West": "Reinickendorf-West",
    "Spandau: Schulbibliothek Carlo Schmid (nicht oeffentlich)": "Schulbibl. Carlo Schmid",
    "Treptow-Koepenick: Mittelpunktbibliothek Köpenick Alter Markt": "Köpenick",
    "Treptow-Koepenick: Mittelpunktbibliothek Treptow Alte Feuerwache": "Alte Feuerwache",
    "Treptow-Koepenick: Stadtteilbibliothek Adlershof Stefan Heym": "Adlershof",
    "Treptow-Koepenick: Stadtteilbibliothek Alt-Treptow Manfred Bofinger": "Alt-Treptow",
    "Mitte: Hansabibliothek": "Hansa",
    "Marzahn-Hellersdorf: Stadtteilbibliothek Kaulsdorf - Nord": "Kaulsdorf-Nord",
    "Mitte: Fahrbibliothek Mitte Bus 1": "Bücherbus Mitte 1",
    "Mitte: Fahrbibliothek Mitte Bus 2": "Bücherbus Mitte 2",
    "Mitte: Fahrbibliothek Mitte Bus 3": "Bücherbus Mitte 3",
    "Reinickendorf: Grosser Bücherbus Reinickendorf": "Bücherbus Reinickendorf",
    "Reinickendorf: Kleiner Bücherbus Reinickendorf": "Kleiner Bücherbus Reinickendorf",
    "Spandau: Fahrbibliothek Spandau": "Bücherbus Spandau",
    "Treptow-Koepenick: Fahrbibliothek Treptow-Köpenick Kleiner Bus": "Kleiner Bücherbus Treptow-Köpenick",
}  # fmt: skip
SHORT_RULES = [
    (re.compile(r"^(Stadtteil|Mittelpunkt|Bezirkszentral|Haupt|Familien)bibliothek\s+"), ""),
    (re.compile(r"^Bibliothek\s+(am|an der|im)\s+"), ""),
    (re.compile(r"^Bibliothek\s+"), ""),
    (re.compile(r"-Bibliothek\b"), ""),
    (re.compile(r"\s+mit\s+.*$"), ""),
    (re.compile(r"^Fahrbibliothek\s+"), "Bücherbus "),
    (re.compile(r"\s+Spandau$"), ""),
]
_SHORT_FOLDED: dict[str, str] = {}


def same_branch(a: str, b: str) -> bool:
    return bool(a and b) and _key(a) == _key(b)


def short_name(name: str) -> str:
    """'Pankow: Bibliothek am Wasserturm' -> 'Wasserturm'; unknown names keep their own text."""
    if not _SHORT_FOLDED:
        _SHORT_FOLDED.update({_key(k): v for k, v in SHORT.items()})
    if found := _SHORT_FOLDED.get(_key(name)):
        return found
    short = name.partition(": ")[2] or name
    for pattern, replacement in SHORT_RULES:
        short = pattern.sub(replacement, short).strip()
    return short or name


# Branches in one building: they share the return machines, so a trip to one is a trip to
# all, and returning there costs no return-transport fee (short names, see SHORT).
SITES: dict[str, tuple[str, ...]] = {"AGB / KiJuBi": ("AGB", "KiJuBi")}


def site_of(name: str) -> str:
    """The building a branch is in: the site name ("AGB / KiJuBi") or the branch itself."""
    short = short_name(name) if name else ""
    return next((site for site, members in SITES.items() if short in members), name)


def same_site(a: str, b: str) -> bool:
    """Same building (AGB and KiJuBi) or the same branch."""
    if not (a and b):
        return False
    return same_branch(a, b) or (site_of(a) in SITES and site_of(a) == site_of(b))


def site_key(name: str) -> str:
    """Folded key for per-site state (the trip bag): AGB and KiJuBi share one."""
    site = site_of(name)
    return _key(site) if site in SITES else _key(name)


def is_site(name: str) -> bool:
    """True when the branch is part of a multi-branch building (show its section)."""
    return site_of(name) in SITES


# Media only the service desk lends and takes back (berlin.de "Was bedeutet Service?", ZLB):
# board and console games, Tonies, laptops, "Bibliothek der Dinge" items, Ozobots.
SERVICE_ONLY = re.compile(
    r"konsolen|spiel(?!film)|tonie|laptop|gegenstand|bibliothek der dinge|ozobot|\bding",
    re.IGNORECASE,
)


def needs_service(media_type: str) -> bool:
    """True for media that cannot go through the self-service machines."""
    return bool(media_type and SERVICE_ONLY.search(media_type))


def load_branches() -> dict[str, dict]:
    """Bundled branch data, with data/branch_hours.json overrides (service hours) applied."""
    data = resources.files("gateway").joinpath("data")
    branches = json.loads(data.joinpath("branches.json").read_text(encoding="utf-8"))
    overrides = json.loads(data.joinpath("branch_hours.json").read_text(encoding="utf-8"))
    for name, extra in overrides.items():
        if name in branches and isinstance(extra, dict):
            branches[name] = {**branches[name], **extra}
    return branches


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
        except httpx.HTTPStatusError as err:
            log.warning("home address not geocoded: HTTP %s", err.response.status_code)
            return None
        except (httpx.HTTPError, ValueError) as err:
            log.warning("home address not geocoded: %s", type(err).__name__)
            return None
        if not hits:
            log.warning("home address not found by Nominatim - set VOEBB_HOME_COORDS instead")
            await self.store.cache_put(key, None, 7 * 86400)
            return None
        self.home = (round(float(hits[0]["lat"]), 5), round(float(hits[0]["lon"]), 5))
        await self.store.cache_put(key, list(self.home), GEOCODE_TTL)
        log.info("home located for distances")  # not logging the address or coordinates
        return self.home

    def apply_directory(self, entries: list, checked: str) -> int:
        """Lay VÖBB's branch directory (``voebb.BranchInfo`` list) over the bundled data:
        hours, service hours, special hours, notices, contacts, features. Matched by
        '<district>: <name>' or by the name part; returns how many branches matched."""
        from .directory import overlay

        matched = 0
        for info in entries:
            place = self.branch(f"{info.district}: {info.name}") or self._by_short.get(
                _key(info.name)
            )
            if place is None:
                continue
            extra = overlay(info, checked)
            if "PH off" in place.get("hours", "") and extra.get("hours"):
                extra["hours"] += "; PH off"  # the directory does not say; OSM did
            if not place.get("address") and len(info.address) >= 2:
                extra["address"] = info.address[-2]  # street line, above postcode + city
            if place.get("lat") is None and info.lat is not None:
                extra.update(lat=info.lat, lon=info.lon)
            place.update(extra)
            matched += 1
        return matched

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

    def distance_between(self, first: str, second: str) -> float | None:
        """Straight-line distance between branches when both have coordinates."""
        coords = []
        for name in (first, second):
            place = self.branch(name) or {}
            lat, lon = place.get("lat"), place.get("lon")
            if lat is None or lon is None:
                return None
            coords.append((lat, lon))
        return haversine_km(*coords)
