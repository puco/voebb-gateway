"""Book metadata from open sources (DNB, Open Library, optionally Google Books).

Independent of src/voebb: discovery and enrichment never cost VÖBB requests.
"""

from .covers import Cover, CoverFetcher
from .igdb import GameMatch, Igdb
from .isbn import extract, normalize
from .lookup import BookLookup
from .models import BookInfo, normalize_title, surname
from .providers import DnbSru, GoogleBooks, OpenLibrary, ProviderError
from .ratelimit import RateLimited, RateLimiter

__all__ = [
    "BookInfo",
    "BookLookup",
    "Cover",
    "CoverFetcher",
    "DnbSru",
    "GameMatch",
    "GoogleBooks",
    "Igdb",
    "OpenLibrary",
    "ProviderError",
    "RateLimited",
    "RateLimiter",
    "extract",
    "normalize",
    "normalize_title",
    "surname",
]
