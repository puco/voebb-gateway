"""Shared data for the library visit."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from books.models import nfc
from voebb import Copy, Loan
from voebb.session import item_url

from .pickup import is_magazin
from .places import Places, _key, same_branch, same_site, short_name, site_key
from .series import parse_series_title

if TYPE_CHECKING:
    from .service import VoebbService
    from .store import WishlistEntry


def text_key(text: str) -> tuple[bool, str]:
    folded = nfc(text).casefold().strip()
    return (not folded or len(folded) < 2, folded)  # empty / placeholder ("X") last


def shelf_key(mark: str) -> tuple:
    """Natural order of shelf marks: "1.2 LANG" < "1.10 ABC" < "Mus 400 VIOL"; empty last."""
    parts = re.findall(r"\d+|[^\d\s.]+", nfc(mark or "").casefold())
    return (not parts, [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts])


def wish_series(e: WishlistEntry, title: str = "") -> tuple[str, int | None, str]:
    """(series, number, own title) of a wish: as stored (Series page), else read from its
    VÖBB title ("Woodwalkers. - [Band 5]. Feindliche Spuren")."""
    title = title or e.title
    part = parse_series_title(title)
    own = part.title if part else title
    if e.series:
        return e.series, e.series_number, own
    return (part.series, part.number, own) if part else ("", None, title)


@dataclass(frozen=True, slots=True)
class ShelfCopy(Copy):
    returned_recently: bool = False
    not_on_shelf: bool = False
    miss_expires_at: float | None = None


def _copy_place(copy: Copy) -> str:
    # VÖBB does not give a copy barcode in the holdings table.
    return json.dumps([copy.branch, copy.location, copy.area, copy.sub_area, copy.shelf_mark])


def miss_key(reader: str, item_id: str, branch: str) -> str:
    return f"shelf_miss:{reader}:{item_id}:{_key(branch)}"


async def shelf_branch(
    service: VoebbService, branch: str, places: Places, copies: Sequence[Copy]
) -> str:
    """Resolve a holdings branch against known names, without refreshing the directory."""
    known = {_key(name): name for name in [*places.branches, *(copy.branch for copy in copies)]}
    if name := known.get(_key(branch)):
        return name
    aliases = [name for name in known.values() if same_branch(branch, short_name(name))]
    if len(aliases) == 1:
        return aliases[0]
    if cached := await service.cached_branch_directory():
        for info in cached[0]:
            full = f"{info.district}: {info.name}" if info.district else info.name
            if same_branch(branch, full):
                return full
    raise ValueError("give a known VÖBB branch where you looked for the item")


async def record_shelf_returns(
    service: VoebbService, item_id: str, copies: tuple[Copy, ...]
) -> None:
    """Keep enough history to recognize a loaned copy that just reappeared."""
    previous = await service.cached_item(item_id)
    if previous is None:
        return
    key = f"shelf_returns:{item_id}"
    entry = await service.store.cache_get(key)
    before = entry.value if entry and entry.fresh else {}
    window = service.settings.shelf_recent_return_minutes * 60
    cutoff = time.time() - window
    available = Counter(_copy_place(c) for c in copies if c.available)
    current = {place: ts for place, ts in before.items() if place in available and ts > cutoff}
    last_seen = previous.fetched_at.timestamp()
    if last_seen > cutoff:
        was_available = Counter(_copy_place(c) for c in previous.data.copies if c.available)
        was_lent = Counter(_copy_place(c) for c in previous.data.copies if c.lent)
        still_lent = Counter(_copy_place(c) for c in copies if c.lent)
        for place, count in available.items():
            if count > was_available[place] and was_lent[place] > still_lent[place]:
                current[place] = last_seen
    if current != before:
        await service.store.cache_put(key, current, window)


async def shelf_copy_views(
    service: VoebbService, reader: str, item_id: str, copies: Sequence[Copy]
) -> list[ShelfCopy]:
    entry = await service.store.cache_get(f"shelf_returns:{item_id}")
    returns = entry.value if entry and entry.fresh else {}
    cutoff = time.time() - service.settings.shelf_recent_return_minutes * 60
    misses = {}
    for branch in dict.fromkeys(c.branch for c in copies):
        miss = await service.store.cache_get(miss_key(reader, item_id, branch))
        misses[branch] = miss.expires_at if miss and miss.fresh else None
    return [
        ShelfCopy(
            **asdict(c),
            returned_recently=bool(c.available and returns.get(_copy_place(c), 0) > cutoff),
            not_on_shelf=misses[c.branch] is not None,
            miss_expires_at=misses[c.branch],
        )
        for c in copies
    ]


async def wishes_at(service: VoebbService, branch: str, reader: str) -> dict[str, Any]:
    """Everyone's wishlist at one site, from the cached item pages (no VÖBB request):
    on the shelf (Freihand, sorted by shelf mark), in the Magazin (order ahead), lent, and
    titles never checked. Wishes for the same record are merged (who: several readers)."""
    merged: dict[str, dict[str, Any]] = {}
    for e in await service.wishlist("all"):
        if e.pending:
            continue
        series, number, own = wish_series(e)
        w = merged.setdefault(
            e.item_id,
            {
                "item_id": e.item_id,
                "title": own,
                "author": e.author,
                "who": [],
                "isbn": "",
                "series": series,
                "number": number,
                "checked_at": None,
                "url": item_url(e.item_id),
                "returned_recently": False,
                "not_on_shelf": False,
            },
        )
        w["who"].append(e.account)
    out: dict[str, Any] = {"shelf": [], "magazin": [], "lent": [], "unknown": [], "elsewhere": 0}
    checked: list[float] = []
    for w in merged.values():
        fetched = await service.cached_item(w["item_id"])
        if fetched is None:
            out["unknown"].append(w)
            continue
        detail = fetched.data
        checked_at = fetched.fetched_at.timestamp()
        checked.append(checked_at)
        if not w["title"] and (part := parse_series_title(detail.title)):
            w.update(title=part.title, series=w["series"] or part.series, number=part.number)
        w.update(
            title=w["title"] or detail.title,
            author=w["author"] or detail.author,
            isbn=detail.isbn or "",
            media=detail.media_type,
            url=detail.url or w["url"],
            checked_at=checked_at,
        )
        copies = [c for c in detail.copies if same_site(c.branch, branch)]
        if not copies:
            out["elsewhere"] += 1
            continue
        copies = await shelf_copy_views(service, reader, w["item_id"], copies)
        w.update(
            returned_recently=any(c.returned_recently for c in copies),
            not_on_shelf=any(c.not_on_shelf for c in copies),
        )
        free = [c for c in copies if c.available]
        shelf = [c for c in free if not is_magazin(c)]
        if shelf:
            out["shelf"].append({**w, "copies": shelf})
        elif free:
            out["magazin"].append({**w, "copies": free})
        else:
            dues = [c.due_date for c in copies if c.due_date]
            out["lent"].append({**w, "copies": copies, "due": min(dues) if dues else None})
    by_shelf = lambda w: (shelf_key(w["copies"][0].shelf_mark), text_key(w["title"]))  # noqa: E731
    out["shelf"].sort(key=by_shelf)
    out["magazin"].sort(key=by_shelf)
    out["lent"].sort(key=lambda w: (w["due"] or date.max, text_key(w["title"])))
    out["oldest"] = min(checked) if checked else None
    out["to_check"] = [
        w["item_id"] for k in ("shelf", "magazin", "lent", "unknown") for w in out[k]
    ]
    return out


TRIP_TTL = 3 * 86400  # a packed bag is remembered this long


def loan_key(loan: Loan) -> str:
    """Identifies a loan in the trip bag (barcode; title + due date as a fallback)."""
    return loan.barcode or f"{loan.title}|{loan.due_date}"


def trip_cache_key(branch: str) -> str:
    """Per site: AGB and KiJuBi share one bag (one building, the same return machines)."""
    return "trip:" + hashlib.sha256(site_key(branch).encode()).hexdigest()[:16]


async def trip_bag(service: VoebbService, branch: str) -> list[str]:
    entry = await service.store.cache_get(trip_cache_key(branch))
    return list(entry.value) if entry and entry.fresh and isinstance(entry.value, list) else []


async def trip_keep(service: VoebbService, branch: str) -> dict[str, Any]:
    """Loans that stay home on this trip (to be renewed) and how their renewal went:
    ``{"keep": [key, ...], "results": {key: {"ok": bool, "message": str}}}``."""
    entry = await service.store.cache_get("keep" + trip_cache_key(branch))
    value = entry.value if entry and entry.fresh and isinstance(entry.value, dict) else {}
    return {"keep": list(value.get("keep", [])), "results": dict(value.get("results", {}))}


async def trip_keep_put(service: VoebbService, branch: str, state: dict[str, Any]) -> None:
    state = {"keep": state["keep"][:300], "results": state["results"]}
    await service.store.cache_put("keep" + trip_cache_key(branch), state, TRIP_TTL)
