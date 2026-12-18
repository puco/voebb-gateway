"""Console games index (docs/GAMES.md): "which Switch games can we borrow at our branches?"

VÖBB cannot list a branch's games in one request, so the index is built slowly in the
background: per branch, a *scoped* catalogue search ("Nintendo Switch", Medienart =
Konsolenspiel) whose result list is read page by page (22 titles a page, 2 requests each).
The result list's availability label refers to the chosen branch, so one scan gives
"on the shelf / lent" per title for that branch - no item pages needed.

* ``list_games`` reads only the SQLite index (0 requests).
* the poller scans one due branch per tick (weekly per branch, background budget).
* ``refresh`` rescans one branch on request, at most once a day per branch.
* covers: the catalogue's own images (``/vlb/cover/<ean>``), fetched once per title through
  the throttle, capped per day (off by default: VÖBB refuses them); DNB / Open Library
  have no game covers. The covers people see come from IGDB (``covers.CoverService``).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from datetime import UTC, date, datetime
from typing import Any

from pydantic import TypeAdapter

from voebb import BACKGROUND, Copy, Format, TrafficLimited, VoebbError
from voebb.parsers import split_platform
from voebb.session import item_url
from voebb.throttle import today_berlin

from .places import _key, short_name
from .service import ITEM, ActionNotAllowed, VoebbService

log = logging.getLogger(__name__)

PAGE_SIZE = 22  # titles per result page (measured 2026-12-11)
SEARCH_COST = 5  # start + search + Medienart filter (each POST with its redirect)
PAGE_COST = 2
SCOPES_TTL = 30 * 24 * 3600
MANUAL_REFRESH_SECONDS = 24 * 3600  # refresh_games: once a day per branch
RETRY_FAILED_SECONDS = 24 * 3600  # background: a failed scan is retried after a day
COVER_RETRY = 30 * 24 * 3600

PLATFORM_LABELS = {
    "switch": "Nintendo Switch",
    "switch2": "Nintendo Switch 2",
    "ps4": "PlayStation 4",
    "ps5": "PlayStation 5",
    "xbox_one": "Xbox One",
    "xbox_series": "Xbox Series",
    "wii": "Wii",
    "wii_u": "Wii U",
    "3ds": "Nintendo 3DS",
}

SCOPES = TypeAdapter(list[str])
_GENERIC = {
    "bibliothek",
    "stadtteilbibliothek",
    "mittelpunktbibliothek",
    "bezirkszentralbibliothek",
    "hauptbibliothek",
    "familienbibliothek",
    "fahrbibliothek",
    "zentral",
    "landesbibliothek",
}


def _tokens(name: str) -> set[str]:
    rest = name.rpartition(":")[2]
    words = re.findall(r"\w+", _key(rest))
    return {w for w in words if len(w) > 3 and w not in _GENERIC}


def match_scopes(wanted: list[str], scopes: list[str]) -> list[str]:
    """VÖBB search scopes for branch names as people write them (preferred branches).

    Per entry, the first rule that matches wins: same name (umlauts folded) / same short
    name ('KiJuBi') / the entry is part of a scope name ('Wasserturm', 'Pankow' = every
    Pankow branch) / most shared significant words / a ZLB house -> the ZLB scope.
    """
    branches = [s for s in scopes if ":" in s or s.startswith("ZLB")]
    found: list[str] = []
    for entry in wanted:
        key = _key(entry)
        if not key:
            continue
        rules = (
            [s for s in branches if _key(s) == key],
            [s for s in branches if _key(short_name(s)) == _key(short_name(entry))],
            [s for s in branches if key in _key(s)],
        )
        hits = next((r for r in rules if r), [])
        if not hits and (mine := _tokens(entry)):
            scored = [(len(mine & _tokens(s)), s) for s in branches]
            best = max((n for n, _ in scored), default=0)
            hits = [s for n, s in scored if best and n == best]
        if not hits and key.startswith("zlb"):
            # the ZLB houses (AGB, Berliner Stadtbibliothek) are one scope in the dropdown;
            # only KiJuBi has its own
            hits = [s for s in branches if "landesbibliothek" in _key(s)]
        found += [h for h in hits if h not in found]
    return found


def platform_label(code: str) -> str:
    return PLATFORM_LABELS.get(code, code)


def fold(text: str) -> str:
    """Case- and accent-insensitive form for the title filter ('Pokémon' == 'pokemon')."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).split())


def in_scope(branch: str, scope: str) -> bool:
    """Does a copy's branch ('ZLB: Amerika-Gedenkbibliothek') belong to a search scope
    ('Zentral- und Landesbibliothek Berlin')? Same rules as the scope matching."""
    return bool(match_scopes([branch], [scope]))


def group_titles(games: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per title + platform: VÖBB often has several records of the same game
    (one per library or section). Each place keeps its record, so nothing is merged away."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for game in games:
        key = (fold(game["title"]), game["platform"])
        group = groups.setdefault(
            key,
            {
                **{k: game[k] for k in ("title", "platform", "platform_label", "year", "ean")},
                "item_id": game["item_id"],
                "item_ids": [],
                "places": [],
                "available_at": [],
            },
        )
        group["item_ids"].append(game["item_id"])
        group["ean"] = group["ean"] or game["ean"]
        for place in game["branches"]:
            group["places"].append({**place, "item_id": game["item_id"], "copies": []})
        group["available_at"] += [b for b in game["available_at"] if b not in group["available_at"]]
        if game["available_at"] and not any(
            p["available"] for p in group["places"] if p["item_id"] == group["item_id"]
        ):
            group["item_id"] = game["item_id"]  # link / wish the record that is on a shelf
    out = list(groups.values())
    for group in out:
        group["places"].sort(key=lambda p: (not p["available"], p["short"].casefold()))
    out.sort(key=lambda g: (not g["available_at"], g["title"].casefold()))
    return out


class GamesService:
    def __init__(self, service: VoebbService) -> None:
        self.service = service
        self.settings = service.settings
        self.store = service.store
        self._lock = asyncio.Lock()  # one scan at a time
        self.covers_dir = self.settings.data_dir / "game-covers"

    # ----------------------------------------------------------- branches

    def wanted_branches(self) -> list[str]:
        """VOEBB_GAME_BRANCHES, else every card's preferred branches (household order)."""
        if self.settings.game_branches:
            return list(self.settings.game_branches)
        out: list[str] = []
        for name in self.service.account_names:
            out += [b for b in self.settings.branches_for(name) if b not in out]
        return out

    async def scopes(self) -> list[str]:
        """VÖBB's search scopes (cached 30 days; 0-1 requests on a miss)."""
        fetched = await self.service._cached(
            "search_scopes", SCOPES_TTL, self.service.client.search_scopes, SCOPES
        )
        return fetched.data

    async def branches(self) -> list[str]:
        """The search scopes the index covers (may ask VÖBB once a month for the list)."""
        found = match_scopes(self.wanted_branches(), await self.scopes())
        return found[: self.settings.game_max_branches]

    async def known_branches(self) -> list[str]:
        """Branches of the index without any request: cached scope list or past scans."""
        entry = await self.store.cache_get("search_scopes")
        if entry is not None:
            found = match_scopes(self.wanted_branches(), SCOPES.validate_python(entry.value))
            return found[: self.settings.game_max_branches]
        return sorted(await self.store.game_scans())

    async def resolve_branch(self, branch: str) -> str:
        """One indexed branch for a user's text ('Wasserturm'); any VÖBB branch if the text
        names exactly one that is not in the index (yet)."""
        mine = await self.branches()
        hits = match_scopes([branch], mine) or match_scopes([branch], await self.scopes())
        if not hits:
            raise ValueError(f"no VÖBB branch matches {branch!r}")
        if len(hits) > 1 and not set(hits) & set(mine):
            raise ValueError(f"{branch!r} matches several branches: {', '.join(hits[:6])}")
        return next((h for h in hits if h in mine), hits[0])

    # --------------------------------------------------------------- scans

    def scan_cost(self) -> int:
        pages = self.settings.game_max_pages
        return len(self.settings.game_seed_queries) * (SEARCH_COST + PAGE_COST * (pages - 1))

    async def scan(self, branch: str, *, manual: bool = False) -> dict[str, Any]:
        """Read every seed query's result list for ``branch`` and update the index.

        The budget is checked for the worst case first, so a scan never stops halfway
        because of it. Only a complete scan removes titles that are gone."""
        s = self.settings
        async with self._lock:
            if manual:
                last = (await self.store.game_scans()).get(branch)
                if last and time.time() - last["started_at"] < MANUAL_REFRESH_SECONDS:
                    when = datetime.fromtimestamp(last["started_at"]).strftime("%Y-%m-%d %H:%M")
                    raise ActionNotAllowed(
                        f"{branch} was already scanned at {when}; games are rescanned at most once "
                        "a day per branch - use list_games"
                    )
            self.service.throttle.check(self.scan_cost(), background=BACKGROUND.get())
            started = time.time()
            await self.store.game_scan_started(branch, started)
            found: dict[str, dict[str, Any]] = {}
            complete = bool(s.game_seed_queries)
            advertised: int | None = 0  # VÖBB's hit counts, summed; None = one unknown
            truncated = False
            try:
                for query in s.game_seed_queries:
                    results, total = await self.service.client.search_counted(
                        query,
                        [Format.CONSOLE_GAME],
                        limit=s.game_max_pages * PAGE_SIZE,
                        scope=branch,
                        max_pages=s.game_max_pages,
                    )
                    # The site can return an empty list when the format tree changes.
                    complete &= 0 < len(results) < s.game_max_pages * PAGE_SIZE
                    advertised = None if advertised is None or total is None else advertised + total
                    truncated |= total is not None and len(results) < total
                    for r in results:
                        title, platform = split_platform(r.title)
                        if not (r.item_id and platform):
                            continue  # devices, collection records ('Konsolenspiele für …')
                        found[r.item_id] = {
                            "item_id": r.item_id,
                            "title": title,
                            "platform": platform,
                            "year": r.year,
                            "ean": r.ean or r.isbn,
                            "available": r.available,
                            "availability": r.availability,
                        }
            except VoebbError as err:
                await self.store.game_scan_finished(branch, error=f"{type(err).__name__}: {err}")
                raise
            await self.store.games_upsert(branch, list(found.values()), started)
            removed = await self.store.games_prune(branch, started) if complete else 0
            await self.store.game_scan_finished(
                branch,
                hits=len(found),
                complete=complete,
                advertised=advertised,
                truncated=truncated,
            )
            await self.store.event(
                "games_scanned", branch=branch, games=len(found), removed=removed
            )
            log.info(
                "games: %s scanned, %d titles (%d gone; VÖBB lists %s%s)",
                branch,
                len(found),
                removed,
                advertised if advertised is not None else "?",
                ", truncated" if truncated else "",
            )
            return {
                "branch": branch,
                "games": len(found),
                "removed": removed,
                "complete": complete,
                "advertised": advertised,
                "truncated": truncated,
            }

    async def refresh(self, branch: str = "") -> dict[str, Any]:
        """User-triggered rescan of one branch (the stalest one when empty), max 1/day."""
        target = await self.resolve_branch(branch) if branch else await self._stalest()
        if target is None:
            raise ValueError("no game branches configured (VOEBB_GAME_BRANCHES / preferred)")
        return await self.scan(target, manual=True)

    async def _stalest(self) -> str | None:
        scans = await self.store.game_scans()
        branches = await self.branches()
        if not branches:
            return None
        return min(branches, key=lambda b: (scans.get(b) or {}).get("started_at") or 0.0)

    async def due_branch(self) -> str | None:
        """The branch the background job should scan next, or None."""
        scans = await self.store.game_scans()
        now = time.time()
        due = []
        for branch in await self.branches():
            scan = scans.get(branch)
            if scan is None:
                due.append((0.0, branch))
                continue
            finished = scan["finished_at"] or 0.0
            if now - finished < self.settings.game_refresh_days * 86400:
                continue
            if now - scan["started_at"] < RETRY_FAILED_SECONDS:
                continue  # tried recently (failed or still running)
            due.append((finished, branch))
        return min(due)[1] if due else None

    async def background_tick(self) -> dict[str, Any] | None:
        """Poller: scan one due branch, then fetch a few covers. Never raises."""
        try:
            if not (branch := await self.due_branch()):
                return None
            return await self.scan(branch)
        except TrafficLimited as err:
            log.info("games scan postponed: %s", err)
        except (VoebbError, ValueError) as err:
            log.warning("games scan failed: %s", err)
        finally:
            try:
                await self.fetch_covers()
            except TrafficLimited as err:
                log.info("game covers postponed: %s", err)
            except Exception:
                log.exception("game covers failed")
        return None

    # ---------------------------------------------------------------- read

    async def list_games(
        self,
        platform: str = "",
        *,
        available_only: bool = False,
        branch: str = "",
        query: str = "",
    ) -> dict[str, Any]:
        """The index, one entry per title with its availability per branch. 0 requests.

        ``platform``: '' = the configured platforms, 'all' = any, else one code.
        ``query``: only titles containing these words (case and accents ignored)."""
        if platform in ("", None):
            platforms: list[str] | None = list(self.settings.game_platforms)
        elif platform == "all":
            platforms = None
        else:
            platforms = [platform]
        branches = await self.known_branches()
        scans = await self.store.game_scans()
        indexed = [b for b in branches if b in scans] or sorted(scans)
        if branch:
            chosen = match_scopes([branch], indexed)
            if not chosen:
                raise ValueError(
                    f"no indexed branch matches {branch!r}; indexed: {', '.join(indexed) or '-'}"
                )
            indexed = chosen
        rows = await self.store.games(platforms, indexed)
        games: dict[str, dict[str, Any]] = {}
        for row in rows:
            game = games.setdefault(
                row["item_id"],
                {
                    "item_id": row["item_id"],
                    "title": row["title"],
                    "platform": row["platform"],
                    "platform_label": platform_label(row["platform"]),
                    "year": row["year"],
                    "ean": row["ean"],
                    "url": item_url(row["item_id"]),
                    "branches": [],
                    "available_at": [],
                },
            )
            game["branches"].append(
                {
                    "branch": row["branch"],
                    "short": short_name(row["branch"]),
                    "available": row["available"],
                    "availability": row["availability"],
                }
            )
            if row["available"]:
                game["available_at"].append(row["branch"])
        items = list(games.values())
        if words := fold(query).split():
            items = [g for g in items if all(w in fold(g["title"]) for w in words)]
        if available_only:
            items = [g for g in items if g["available_at"]]
        items.sort(key=lambda g: (not g["available_at"], g["title"].casefold()))
        finished = [scans[b]["finished_at"] for b in indexed if scans.get(b, {}).get("finished_at")]
        return {
            "games": items,
            "platforms": platforms or ["all"],
            "branches": [
                {
                    "branch": b,
                    "short": short_name(b),
                    "scanned_at": _iso((scans.get(b) or {}).get("finished_at")),
                    "scanned_ts": (scans.get(b) or {}).get("finished_at"),
                    "games": (scans.get(b) or {}).get("hits", 0),
                    "complete": bool((scans.get(b) or {}).get("complete")),
                    # VÖBB's hit count for the scan's searches (devices etc. included) and
                    # whether the scan stopped before the end (game_max_pages)
                    "advertised": (scans.get(b) or {}).get("advertised"),
                    "truncated": bool((scans.get(b) or {}).get("truncated")),
                    "error": (scans.get(b) or {}).get("error"),
                }
                for b in indexed
            ],
            "as_of": _iso(min(finished)) if finished else None,
        }

    async def add_copies(self, groups: list[dict[str, Any]]) -> None:
        """Section, shelf mark and due date per place from item pages already in the cache
        (old ones too: where a game stands does not change). 0 requests; places without a
        cached page keep an empty ``copies`` list.

        The result list a scan reads only says "lent", so a due date needs the item page:
        it is shown while that page is fresh, or from an older page while the date is
        still ahead (a copy returned since then shows the scan's state on the next visit
        of its item page)."""
        pages: dict[str, tuple[Any, bool]] = {}
        today = today_berlin()
        for group in groups:
            for place in group["places"]:
                item_id = place["item_id"]
                if item_id not in pages:
                    entry = await self.store.cache_get(f"item:{item_id}")
                    try:
                        item = ITEM.validate_python(entry.value) if entry else None
                    except ValueError:
                        item = None
                    pages[item_id] = (item, bool(entry and entry.fresh))
                item, fresh = pages[item_id]
                if item is None:
                    continue
                place["copies"] = [
                    copy_view(c, fresh=fresh, today=today)
                    for c in item.copies
                    if in_scope(c.branch, place["branch"])
                ]

    # -------------------------------------------------------------- covers

    def _cover_paths(self, ean: str):
        return self.covers_dir / f"{ean}.img", self.covers_dir / f"{ean}.none"

    def has_cover(self, ean: str) -> bool:
        return ean.isdigit() and len(ean) == 13 and self._cover_paths(ean)[0].exists()

    def cover(self, ean: str) -> bytes | None:
        """A cached cover image (never fetched here)."""
        if not (ean.isdigit() and len(ean) == 13):
            return None
        img, _ = self._cover_paths(ean)
        return img.read_bytes() if img.exists() else None

    async def fetch_covers(self) -> int:
        """Fetch missing covers through the throttle, at most
        ``game_covers_daily_requests`` a day (background budget)."""
        cap = self.settings.game_covers_daily_requests
        key = f"game_covers_used:{today_berlin().isoformat()}"
        entry = await self.store.cache_get(key)
        used = int(entry.value) if entry else 0
        if used >= cap:
            return 0
        fetched = 0
        now = time.time()
        for row in await self.store.games(list(self.settings.game_platforms)):
            if used >= cap:
                break
            ean = row["ean"]
            if not (ean.isdigit() and len(ean) == 13):
                continue
            img, none = self._cover_paths(ean)
            if img.exists() or (none.exists() and now - none.stat().st_mtime < COVER_RETRY):
                continue
            self.service.throttle.check(1, background=BACKGROUND.get())
            used += 1
            await self.store.cache_put(key, used, 2 * 86400)
            self.covers_dir.mkdir(parents=True, exist_ok=True)
            found = await self.service.client.cover_image(ean)
            if found is None:
                none.touch()
                continue
            tmp = img.with_suffix(".tmp")
            tmp.write_bytes(found[0])
            tmp.replace(img)
            none.unlink(missing_ok=True)
            fetched += 1
        return fetched


def copy_view(copy: Copy, *, fresh: bool = True, today: date | None = None) -> dict[str, Any]:
    """A copy as the games page shows it. ``due``: when a lent copy is due back (from the
    item page; None if VÖBB gives none, or the page is old and the date has passed)."""
    due = copy.due_date if not copy.available else None
    if due and not fresh and due < (today or today_berlin()):
        due = None
    return {
        "branch": copy.branch,
        "short": short_name(copy.branch),
        "location": copy.location,
        "shelf_mark": copy.shelf_mark,
        "available": copy.available,
        "due": due,
    }


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds") if ts else None
