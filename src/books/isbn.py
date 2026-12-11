"""ISBN helpers: normalise, validate, convert, extract. Pure functions, no IO."""

from __future__ import annotations

import re
from collections.abc import Iterable

_CANDIDATE = re.compile(r"(?<![\dXx])(97[89][\d\- ]{10,14}|[\d][\d\- ]{8,11}[\dXx])(?![\dXx])")


def normalize(raw: str) -> str | None:
    """Return a valid ISBN-13 for any ISBN-10/13 spelling, else None.

    >>> normalize("3-630-87487-8")  # ISBN-10 -> ISBN-13
    '9783630874876'
    """
    digits = re.sub(r"[^0-9Xx]", "", raw or "").upper()
    if len(digits) == 10 and is_valid_isbn10(digits):
        return isbn10_to_13(digits)
    if len(digits) == 13 and is_valid_isbn13(digits):
        return digits
    return None


def is_valid_isbn10(isbn: str) -> bool:
    if not re.fullmatch(r"\d{9}[\dX]", isbn):
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(isbn))
    return total % 11 == 0


def is_valid_isbn13(isbn: str) -> bool:
    if not re.fullmatch(r"97[89]\d{10}", isbn):
        return False
    total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(isbn))
    return total % 10 == 0


def isbn10_to_13(isbn10: str) -> str:
    core = "978" + isbn10[:9]
    check = (10 - sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(core)) % 10) % 10
    return core + str(check)


def extract(text: str) -> list[str]:
    """All valid ISBNs (as ISBN-13) found in free text, URLs or MARC subfields."""
    found: list[str] = []
    for match in _CANDIDATE.finditer(text or ""):
        if (isbn := normalize(match.group(0))) and isbn not in found:
            found.append(isbn)
    return found


def normalize_all(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        if (isbn := normalize(value)) and isbn not in out:
            out.append(isbn)
    return out
