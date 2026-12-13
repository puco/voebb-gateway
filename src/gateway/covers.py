"""Cover images for loans (docs/COVERS.md).

The loans page carries title, responsibility, branch, shelf mark and barcode - no ISBN,
no link, no image - so the edition has to be found. Two stages per loan (keyed by the
copy's barcode, cache key ``cover:<barcode>``):

1. **Metadata (free):** DNB / Open Library search by title + author surname (cached 30 days,
   own limiters, no VÖBB request). Gives *a* cover of the work - maybe another edition.
2. **Exact (VÖBB, background only):** one catalogue search for the title, then item pages
   of the matching records until one has a copy at the loan's branch with the loan's
   shelf mark. That record's ISBN is the exact edition. Capped by
   ``covers_voebb_daily_requests``; each loan is tried at most every
   ``covers_recheck_days`` days. Runs only from the poller (BACKGROUND budget).

Images are fetched by ISBN from DNB's MVB cover service / Open Library (never voebb.de)
and kept on disk in ``<data_dir>/covers``; the browser only ever talks to the gateway.

**Console games** have no ISBN. With IGDB credentials, a game's cover is looked up on
IGDB by title + platform (cache key ``gamecover:<platform>:<title>``) when a page shows
the game - never from the poller, at most ``igdb_lookups_per_page`` new titles per page
view, in the background. Its cover key is ``igdb-<image_id>``, served by the same image
route and disk cache as the ISBN covers. Board games stay on their tiles.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from books import Igdb, ProviderError, RateLimited
from books.covers import CoverFetcher
from books.igdb import PLATFORMS as IGDB_PLATFORMS
from books.igdb import clean_title
from books.igdb import normalize as normalize_game
from books.models import nfc
from voebb import BACKGROUND, Loan, TrafficLimited, VoebbError
from voebb.parsers import split_platform
from voebb.throttle import today_berlin

from .config import Settings
from .discovery import DiscoveryService
from .service import VoebbService

log = logging.getLogger(__name__)

ISBN13 = re.compile(r"^97[89]\d{10}$")
ENTRY_TTL = 400 * 24 * 3600  # entries are kept, staleness is decided per stage
META_RETRY = 14 * 24 * 3600  # "no ISBN found" via metadata is retried after this
IMAGE_RETRY = 14 * 24 * 3600  # "no image for this ISBN" is retried after this
SEARCH_COST, ITEM_COST = 3, 2
MAX_ITEMS_PER_LOAN = 3
GAME_KEY = re.compile(r"^igdb-([a-z0-9]{2,40})$")  # cover key of an IGDB game cover
GAME_HIT_TTL = 400 * 24 * 3600
GAME_MISS_TTL = 30 * 24 * 3600  # "no cover on IGDB" is retried after this


def game_of(title: str) -> tuple[str, str] | None:
    """(title, platform code) of a console game IGDB can know, else None (books, board
    games, platforms without a mapping): 'Pikmin 4 : [Nintendo Switch]' -> ('Pikmin 4',
    'switch')."""
    clean, code = split_platform(title or "")
    return (clean, code) if code in IGDB_PLATFORMS and normalize_game(clean) else None


def game_cache_key(title: str, code: str) -> str:
    return f"gamecover:{code}:{normalize_game(clean_title(title))}"


# ------------------------------------------------------------------ loan parsing

_SUBTITLE = re.compile(r"\s[:/;=]\s")
_VOLUME = re.compile(r"^\[?(?:band|bd\.?|teil|folge|vol\.?)?\s*[\dIVX]+\]?\.?\s*", re.I)
_NOT_AUTHOR = re.compile(
    r"^\s*(?:ill|bilder|gestalt|übers|aus dem|hrsg|herausg|fotos?|zeichn|mit illustr|sprecher)",
    re.I,
)
_AUTHOR_ROLE = re.compile(r"^(?:text|von|by|erzählt von|geschrieben von)\b[\s:.]*", re.I)
SKIP_MEDIA = re.compile(r"spiel|game|konsole", re.I)  # no ISBN, nothing to look up


@dataclass(frozen=True)
class LoanTitle:
    title: str  # volume title if the loan is part of a series, else the main title
    series: str = ""
    author: str = ""  # surname, casefolded; "" = unknown

    @property
    def query(self) -> str:
        return " ".join(p for p in (self.series, self.title, self.author) if p)


def parse_loan_title(title: str) -> tuple[str, str]:
    """(series, title): 'Pfeffer & Minze. - 1. Zusammen sind wir …' -> both parts.

    '¬Der¬ lange Wintertag : sieben kleine Mäuse' -> ('', 'Der lange Wintertag').
    """
    title = nfc(title).replace("¬", "")
    series = ""
    if ". - " in title:  # 'Series : sub-series. - 2. Volume title : subtitle'
        series, rest = title.split(". - ", 1)
        series = _SUBTITLE.split(series)[0]
        title = _VOLUME.sub("", _SUBTITLE.split(rest)[0]).strip() or series
    else:
        title = _SUBTITLE.split(title)[0]
    title = re.split(r"\s[-–]\s", title)[0]  # 'Tiere im Wald - Hunde und Katzen'
    return series.strip(" ."), title.strip(" .")


def main_title(title: str) -> str:
    return parse_loan_title(title)[1]


def author_surname(responsibility: str) -> str:
    """Surname of the first *author* in a responsibility statement ("" if unsure).

    'Erika Beispiel ; Max Muster. Aus dem Japan. übers. von …' -> 'beispiel'
    'Illustration: Katja Senner ; Text: Sandra Grimm' -> 'grimm'; 'X' -> ''.
    """
    for part in re.split(r"\s;\s|\s/\s", nfc(responsibility)):
        part = re.sub(r"\[.*?(?:\]|$)|\(.*?\)", "", part).strip()
        if not part or _NOT_AUTHOR.match(part):
            continue
        part = _AUTHOR_ROLE.sub("", part)
        part = re.split(r"\.\s", part)[0]
        if "," in part:
            part = part.split(",", 1)[0]
        words = re.findall(r"[^\W\d_][\w'’-]*", part)
        if words and len(words[-1]) > 1:
            return words[-1].casefold()
        return ""
    return ""


def loan_title(loan: Loan) -> LoanTitle | None:
    """What to look for, or None for media without ISBN (games)."""
    if SKIP_MEDIA.search(loan.media_type):
        return None
    series, title = parse_loan_title(loan.title)
    if not _words(title):
        return None
    return LoanTitle(title, series, author_surname(loan.author))


def _words(text: str) -> str:
    text = nfc(text).replace("¬", "").casefold()
    return " ".join(re.findall(r"\w+", text))


def _contains(haystack: str, needle: str) -> bool:
    return bool(needle) and f" {needle} " in f" {haystack} "


def title_matches(want: LoanTitle, *texts: str) -> int:
    """0 = no match, 2 = same title, 1 = title found inside the record's text.

    Without author and series, only an identical title counts (too ambiguous otherwise).
    """
    combined = _words(" ".join(texts))
    title = _words(want.title)
    if want.series and not _contains(combined, _words(want.series)):
        return 0
    if _words(texts[0]) == title:
        return 2
    if (want.author or want.series) and _contains(combined, title):
        return 1
    return 0


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", nfc(text).replace("¬", "")).strip().casefold()


# --------------------------------------------------------------------- entries


@dataclass
class CoverEntry:
    isbn: str = ""
    item_id: str = ""
    exact: bool = False
    meta_at: float = 0.0
    exact_tried_at: float = 0.0

    @classmethod
    def from_json(cls, value: Any) -> CoverEntry:
        fields = cls.__dataclass_fields__
        return cls(**{k: v for k, v in (value or {}).items() if k in fields})


class CoverService:
    def __init__(
        self,
        settings: Settings,
        voebb: VoebbService,
        discovery: DiscoveryService,
        fetcher: CoverFetcher,
        igdb: Igdb | None = None,
    ) -> None:
        self.settings = settings
        self.voebb = voebb
        self.discovery = discovery
        self.fetcher = fetcher
        self.igdb = igdb
        self._game_task: asyncio.Task | None = None
        self.store = voebb.store
        self.dir = Path(settings.data_dir) / "covers"
        self._lock = asyncio.Lock()  # one resolver at a time
        self._image_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._task: asyncio.Task | None = None

    async def aclose(self) -> None:
        for task in (self._task, self._game_task):
            if task and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await self.fetcher.aclose()
        if self.igdb:
            await self.igdb.aclose()

    # ------------------------------------------------------------ lookups (read)

    async def entry(self, barcode: str) -> CoverEntry | None:
        cached = await self.store.cache_get(f"cover:{barcode}")
        return CoverEntry.from_json(cached.value) if cached else None

    async def isbns_for(self, loans: Iterable[Loan]) -> dict[str, str]:
        """barcode -> ISBN for every loan whose cover is known (no network)."""
        found = {}
        for loan in loans:
            if loan.barcode and (e := await self.entry(loan.barcode)) and e.isbn:
                found[loan.barcode] = e.isbn
        return found

    async def cover_keys(self, loans: Iterable[Loan]) -> dict[str, str]:
        """barcode -> cover key (an ISBN, or ``igdb-<id>`` for games) for the cover route.
        No network; unknown game covers are looked up in the background."""
        loans = list(loans)
        found = await self.isbns_for(loans)
        if self.games_enabled:
            games = {
                loan.barcode: game
                for loan in loans
                if loan.barcode and (game := game_of(loan.title))
            }
            keys = await self.game_keys(games.values())
            found |= {b: keys[g] for b, g in games.items() if g in keys}
        return found

    async def _save(self, barcode: str, entry: CoverEntry) -> None:
        await self.store.cache_put(f"cover:{barcode}", entry.__dict__, ENTRY_TTL)
        if entry.isbn or entry.item_id:  # keep the link on the loan history (read notices)
            await self.store.history_link(barcode, entry.isbn, entry.item_id)

    # --------------------------------------------------------- stage 1: metadata

    def kick(self, loans: list[Loan]) -> None:
        """Resolve missing covers via metadata in the background (web dashboard)."""
        if not self.settings.covers_enabled or (self._task and not self._task.done()):
            return
        self._task = asyncio.create_task(self._kicked(list(loans)))

    async def _kicked(self, loans: list[Loan]) -> None:
        try:
            await self.resolve_metadata(loans)
            await self.prefetch_images(loans)
        except Exception:
            log.exception("cover resolution crashed")

    async def resolve_metadata(self, loans: Iterable[Loan]) -> int:
        """Find an ISBN for loans that have none yet. Returns how many got one."""
        found = 0
        async with self._lock:
            for loan in loans:
                if not loan.barcode:
                    continue
                entry = await self.entry(loan.barcode) or CoverEntry()
                if entry.isbn or time.time() - entry.meta_at < META_RETRY:
                    continue
                try:
                    isbn = await self._isbn_from_metadata(loan)
                except (ProviderError, RateLimited) as err:
                    log.info("cover metadata lookup stopped: %s", err)
                    break  # outage or cap: try again later, cache nothing
                entry.isbn, entry.meta_at = isbn, time.time()
                await self._save(loan.barcode, entry)
                found += bool(isbn)
        return found

    async def _isbn_from_metadata(self, loan: Loan) -> str:
        want = loan_title(loan)
        if want is None:
            return ""
        books = await self.discovery.search_books(title=want.title, author=want.author, limit=10)
        if not books and want.series:
            books = await self.discovery.search_books(
                title=want.series, author=want.author, limit=10
            )
        best: tuple[int, str] = (0, "")
        for book in books:
            if want.author and want.author not in nfc(" ".join(book.authors)).casefold():
                continue
            score = title_matches(want, book.title, book.subtitle, book.series)
            isbn = book.isbn or (book.isbns[0] if book.isbns else "")
            if score > best[0] and isbn:
                best = (score, isbn)
        return best[1]

    # ------------------------------------------------------------ stage 2: exact

    async def resolve_exact(self, loans: Iterable[Loan], *, max_requests: int | None = None) -> int:
        """Background only: pin loans to their exact VÖBB record. Returns how many."""
        allowance = await self._voebb_allowance(max_requests)
        if allowance <= 0:
            return 0
        pinned = 0
        async with self._lock:
            for loan in loans:
                if allowance < SEARCH_COST + ITEM_COST:
                    break
                if not (loan.barcode and loan.library and loan.shelf_mark and loan_title(loan)):
                    continue
                entry = await self.entry(loan.barcode) or CoverEntry()
                recheck = self.settings.covers_recheck_days * 86400
                if entry.exact or time.time() - entry.exact_tried_at < recheck:
                    continue
                before = self.voebb.throttle.stats().used
                try:
                    hit = await self._exact_record(loan, allowance)
                except TrafficLimited as err:
                    log.info("exact cover lookup stopped: %s", err)
                    break
                except VoebbError as err:
                    log.info("exact cover lookup for one loan failed: %s", err)
                    hit = None
                finally:
                    spent = self.voebb.throttle.stats().used - before
                    allowance -= spent
                    await self._spend(spent)
                entry.exact_tried_at = time.time()
                if hit:
                    entry.item_id, isbn = hit
                    entry.exact = True
                    entry.isbn = isbn or entry.isbn  # no ISBN on record: keep the metadata one
                    pinned += 1
                await self._save(loan.barcode, entry)
        return pinned

    async def _exact_record(self, loan: Loan, allowance: int) -> tuple[str, str] | None:
        want = loan_title(loan)
        if want is None:
            return None
        self.voebb.throttle.check(SEARCH_COST, background=BACKGROUND.get())
        fetched = await self.voebb.search(want.query, limit=20)
        allowance -= SEARCH_COST
        candidates = sorted(
            (r for r in fetched.data if r.item_id and title_matches(want, r.title)),
            key=lambda r: -title_matches(want, r.title),
        )
        branch, shelf = _norm(loan.library), _norm(loan.shelf_mark)
        for result in candidates[:MAX_ITEMS_PER_LOAN]:
            if allowance < ITEM_COST:
                break
            self.voebb.throttle.check(ITEM_COST, background=BACKGROUND.get())
            item = (await self.voebb.item(result.item_id)).data
            allowance -= ITEM_COST
            if any(_norm(c.branch) == branch and _norm(c.shelf_mark) == shelf for c in item.copies):
                return result.item_id, item.isbn or result.isbn
        return None

    async def _voebb_allowance(self, max_requests: int | None) -> int:
        daily = self.settings.covers_voebb_daily_requests
        used = await self.store.cache_get(f"covers:voebb:{today_berlin()}")
        left = daily - (used.value if used else 0)
        return max(0, left if max_requests is None else min(left, max_requests))

    async def _spend(self, n: int) -> None:
        if n <= 0:
            return
        key = f"covers:voebb:{today_berlin()}"
        used = await self.store.cache_get(key)
        await self.store.cache_put(key, (used.value if used else 0) + n, 2 * 86400)

    # --------------------------------------------------------------- game covers

    @property
    def games_enabled(self) -> bool:
        return bool(self.settings.covers_enabled and self.igdb and self.igdb.enabled)

    async def game_keys(self, games: Iterable[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """(title, platform) -> ``igdb-<image_id>`` for games whose cover is known (no
        network). Games not looked up yet are resolved in the background (``kick_games``)."""
        if not self.games_enabled:
            return {}
        found: dict[tuple[str, str], str] = {}
        unknown: list[tuple[str, str]] = []
        for game in dict.fromkeys(games):
            if game[1] not in IGDB_PLATFORMS:
                continue
            cached = await self.store.cache_get(game_cache_key(*game))
            image_id = (cached.value or {}).get("image_id") if cached else ""
            if image_id:
                found[game] = f"igdb-{image_id}"
            if cached is None or not cached.fresh:
                unknown.append(game)
        if unknown:
            self.kick_games(unknown)
        return found

    def kick_games(self, games: list[tuple[str, str]]) -> None:
        """Look up a page's unknown games in the background (one batch at a time)."""
        if not self.games_enabled or (self._game_task and not self._game_task.done()):
            return
        limit = self.settings.igdb_lookups_per_page
        self._game_task = asyncio.create_task(self._kicked_games(list(games), limit))

    async def _kicked_games(self, games: list[tuple[str, str]], limit: int) -> None:
        try:
            await self.resolve_games(games, limit=limit)
        except Exception:
            log.exception("game cover lookup crashed")

    async def resolve_games(self, games: Iterable[tuple[str, str]], *, limit: int) -> int:
        """Look up at most ``limit`` games on IGDB and fetch their images. Returns how many
        got a cover. An outage or our own cap stops the batch and caches nothing."""
        if not (self.games_enabled and self.igdb):
            return 0
        found = tried = 0
        for title, code in dict.fromkeys(games):
            if tried >= limit:
                break
            key = game_cache_key(title, code)
            cached = await self.store.cache_get(key)
            if cached is not None and cached.fresh:
                continue
            tried += 1
            try:
                match = await self.igdb.find_cover(title, code)
            except (ProviderError, RateLimited) as err:
                log.info("game cover lookup stopped: %s", err)
                break
            if match is None:
                await self.store.cache_put(key, {"image_id": ""}, GAME_MISS_TTL)
                continue
            value = {"image_id": match.image_id, "igdb_id": match.game_id, "name": match.name}
            await self.store.cache_put(key, value, GAME_HIT_TTL)
            found += 1
            await self.image(f"igdb-{match.image_id}")  # the next page view is instant
        return found

    # -------------------------------------------------------------------- images

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self.dir / f"{key}.img", self.dir / f"{key}.none"

    async def image(self, isbn: str) -> tuple[bytes, str] | None:
        """Cover bytes + content type for a cover key: an ISBN-13 (disk cache, then DNB /
        Open Library) or ``igdb-<image_id>`` (disk cache, then IGDB's image server)."""
        game = GAME_KEY.match(isbn)
        if not (ISBN13.match(isbn) or game):
            return None
        img, none = self._paths(isbn)
        lock = self._image_locks.setdefault(isbn, asyncio.Lock())
        async with lock:
            if img.exists():
                data = img.read_bytes()
                return data, _sniff(data)
            if none.exists() and time.time() - none.stat().st_mtime < IMAGE_RETRY:
                return None
            if game and not (self.games_enabled and self.igdb):
                return None
            try:
                if game and self.igdb:
                    cover = await self.igdb.fetch_image(game[1])
                else:
                    cover = await self.fetcher.fetch(isbn)
            except (ProviderError, RateLimited) as err:
                log.info("cover image %s not fetched: %s", isbn, err)
                return None  # temporary: no negative marker
            self.dir.mkdir(parents=True, exist_ok=True)
            if cover is None:
                none.touch()
                return None
            tmp = img.with_suffix(".tmp")
            tmp.write_bytes(cover.data)
            tmp.replace(img)
            none.unlink(missing_ok=True)
            return cover.data, cover.content_type

    async def prefetch_images(self, loans: Iterable[Loan]) -> None:
        for isbn in (await self.isbns_for(loans)).values():
            await self.image(isbn)


def _sniff(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"  # only images are ever stored
