"""Video game covers from IGDB (api.igdb.com v4, docs/COVERS.md "Game covers").

IGDB authenticates with a Twitch *app access token* (OAuth client credentials):

* ``POST https://id.twitch.tv/oauth2/token`` (client_id, client_secret,
  grant_type=client_credentials) -> ``{"access_token", "expires_in", "token_type"}``.
  The token lives ~60 days; it is kept in memory and renewed a day before it expires.
  The secret goes in the form body, never in a URL (httpx logs URLs).
* ``POST https://api.igdb.com/v4/games`` with headers ``Client-ID`` and
  ``Authorization: Bearer <token>`` and an Apicalypse body
  (``search "…"; fields …; limit …;``).
* Images: ``https://images.igdb.com/igdb/image/upload/t_cover_big/<image_id>.jpg``
  (264 x 374).

IGDB allows 4 requests/s; callers pass a slower RateLimiter. One request per lookup,
no retries: errors raise ProviderError and the caller decides when to try again.

Matching is conservative - a wrong cover is worse than none: the game must be on the
wanted platform and its (alternative) name must equal the wanted title after
normalisation. Ties between different covers are rejected.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from .covers import MAX_BYTES, MIN_BYTES, Cover
from .providers import ProviderError
from .ratelimit import RateLimiter

TOKEN_URL = "https://id.twitch.tv/oauth2/token"
GAMES_URL = "https://api.igdb.com/v4/games"
IMAGE_URL = "https://images.igdb.com/igdb/image/upload/t_cover_big/{image_id}.jpg"
IMAGE_ID = re.compile(r"^[a-z0-9]{2,40}$")
TOKEN_MARGIN = 24 * 3600  # renew this long before the token expires
SEARCH_LIMIT = 20

# Platform codes (voebb.parsers.split_platform) -> IGDB platform ids and names. A game
# counts as "on the platform" if one of its platforms has one of the ids or exactly one
# of the names (casefolded). Ids from the IGDB docs (Switch 130, PS4 48, Xbox One 49) and
# the platforms endpoint (PS5 167, Xbox Series X|S 169); Switch 2 by name only.
PLATFORMS: dict[str, tuple[tuple[int, ...], tuple[str, ...]]] = {
    "switch": ((130,), ("nintendo switch",)),
    "switch2": ((), ("nintendo switch 2",)),
    "ps4": ((48,), ("playstation 4",)),
    "ps5": ((167,), ("playstation 5",)),
    "xbox_one": ((49,), ("xbox one",)),
    "xbox_series": ((169,), ("xbox series x|s", "xbox series x", "xbox series s")),
}

_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_SUBTITLE = re.compile(r"\s+[:;/=]\s+")
_MARKS = re.compile(r"[™®©]")


def clean_title(title: str) -> str:
    """'¬Die¬ Legende : [Nintendo Switch]' -> 'Die Legende'; keeps ' : ' subtitles."""
    title = unicodedata.normalize("NFC", title).replace("¬", "")
    title = _BRACKETS.sub(" ", _MARKS.sub("", title))
    title = re.sub(r"\s*[:;/=]\s*$", "", " ".join(title.split()))
    return title.strip(" .:;")


def main_title(title: str) -> str:
    """The part before the first ' : ' subtitle."""
    return _SUBTITLE.split(clean_title(title))[0].strip(" .")


def normalize(text: str) -> str:
    """Casefolded, accents and punctuation removed: 'Pokémon: Karmesin' -> 'pokemon karmesin'."""
    text = unicodedata.normalize("NFKD", _MARKS.sub("", text).casefold().replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", text))


@dataclass(frozen=True, slots=True)
class GameMatch:
    game_id: int
    name: str
    image_id: str


def _on_platform(game: dict, code: str) -> bool:
    ids, names = PLATFORMS[code]
    for p in game.get("platforms") or ():
        if isinstance(p, dict):
            if p.get("id") in ids or str(p.get("name", "")).casefold() in names:
                return True
        elif p in ids:
            return True
    return False


def pick_match(games: list[dict], title: str, code: str) -> GameMatch | None:
    """The one game that is on the platform and has the title, else None.

    Score 3 = name equals the full title (with subtitle), 2 = an alternative name does,
    1 = name equals the main title (VÖBB added a subtitle IGDB does not have).
    """
    if code not in PLATFORMS:
        return None
    full, short = normalize(clean_title(title)), normalize(main_title(title))
    if not full:
        return None
    scored: list[tuple[int, GameMatch]] = []
    for game in games:
        image_id = str((game.get("cover") or {}).get("image_id") or "")
        if not (IMAGE_ID.match(image_id) and _on_platform(game, code)):
            continue
        name = normalize(str(game.get("name", "")))
        alternatives = {
            normalize(str(a.get("name", "")))
            for a in game.get("alternative_names") or ()
            if isinstance(a, dict)
        }
        if name == full:
            score = 3
        elif full in alternatives:
            score = 2
        elif short and short != full and name == short:
            score = 1
        else:
            continue
        scored.append((score, GameMatch(int(game.get("id") or 0), game.get("name", ""), image_id)))
    if not scored:
        return None
    best = max(s for s, _ in scored)
    top = {m.image_id: m for s, m in scored if s == best}
    return next(iter(top.values())) if len(top) == 1 else None  # tie: rather no cover


def _quote(text: str) -> str:
    """A string literal for an Apicalypse query (quotes and backslashes dropped)."""
    return '"' + re.sub(r'["\\;]', " ", text).strip() + '"'


class Igdb:
    """Cover lookups on IGDB. ``enabled`` is False without credentials."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        user_agent: str,
        limiter: RateLimiter,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.client_id = client_id
        self._secret = client_secret
        self.limiter = limiter
        self._clock = clock
        self._token = ""
        self._expires = 0.0
        self._token_lock = asyncio.Lock()
        self.http = httpx.AsyncClient(
            timeout=timeout, transport=transport, headers={"User-Agent": user_agent}
        )

    def __repr__(self) -> str:  # never show the secret or token
        return f"Igdb(client_id={self.client_id!r}, enabled={self.enabled})"

    @property
    def enabled(self) -> bool:
        return bool(self.client_id and self._secret)

    async def aclose(self) -> None:
        await self.http.aclose()

    # --------------------------------------------------------------------- token

    async def token(self) -> str:
        """The app access token, fetched on first use and renewed before it expires."""
        if not self.enabled:
            raise ProviderError("igdb: no credentials")
        async with self._token_lock:
            if self._token and self._clock() < self._expires - TOKEN_MARGIN:
                return self._token
            async with self.limiter.slot():
                try:
                    response = await self.http.post(
                        TOKEN_URL,
                        data={
                            "client_id": self.client_id,
                            "client_secret": self._secret,
                            "grant_type": "client_credentials",
                        },
                    )
                except httpx.HTTPError as err:
                    raise ProviderError(f"igdb token: {type(err).__name__}") from None
            if response.status_code != 200:
                raise ProviderError(f"igdb token: HTTP {response.status_code}")
            try:
                payload = response.json()
                token, expires_in = str(payload["access_token"]), float(payload["expires_in"])
            except (ValueError, KeyError, TypeError):
                raise ProviderError("igdb token: unexpected answer") from None
            self._token, self._expires = token, self._clock() + expires_in
            return token

    # ------------------------------------------------------------------- lookups

    async def find_cover(self, title: str, platform: str) -> GameMatch | None:
        """The cover of ``title`` on ``platform`` (a split_platform code), or None.

        One API request (plus the token request now and then). Raises ProviderError /
        RateLimited on failures, which callers must not cache as "no cover".
        """
        query_title = clean_title(title)
        if platform not in PLATFORMS or not normalize(query_title):
            return None
        token = await self.token()
        body = (
            f"search {_quote(query_title)}; "
            "fields name,alternative_names.name,cover.image_id,platforms.name; "
            f"limit {SEARCH_LIMIT};"
        )
        async with self.limiter.slot():
            try:
                response = await self.http.post(
                    GAMES_URL,
                    content=body.encode(),
                    headers={
                        "Client-ID": self.client_id,
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                    },
                )
            except httpx.HTTPError as err:
                raise ProviderError(f"igdb: {type(err).__name__}") from None
        if response.status_code == 401:
            self._token = ""  # revoked or expired early: a new one next time
            raise ProviderError("igdb: token refused")
        if response.status_code != 200:
            raise ProviderError(f"igdb: HTTP {response.status_code}")
        try:
            games = response.json()
        except ValueError:
            raise ProviderError("igdb: unexpected answer") from None
        if not isinstance(games, list):
            raise ProviderError("igdb: unexpected answer")
        return pick_match([g for g in games if isinstance(g, dict)], title, platform)

    async def fetch_image(self, image_id: str) -> Cover | None:
        """The t_cover_big image, None if IGDB has none; ProviderError on network trouble."""
        if not IMAGE_ID.match(image_id):
            return None
        async with self.limiter.slot():
            try:
                response = await self.http.get(IMAGE_URL.format(image_id=image_id))
            except httpx.HTTPError as err:
                raise ProviderError(f"igdb image: {type(err).__name__}") from None
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise ProviderError(f"igdb image: HTTP {response.status_code}")
        content_type = response.headers.get("content-type", "").split(";")[0].strip()
        if content_type.startswith("image/") and MIN_BYTES <= len(response.content) <= MAX_BYTES:
            return Cover(response.content, content_type, "igdb")
        return None
