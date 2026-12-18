"""Metadata providers: DNB (SRU, MARC21-xml), Open Library (search.json), Google Books.

Each provider has its own RateLimiter and never raises on "not found" (returns None / []).
Network or format problems raise ProviderError; BookLookup logs and moves on.

Formats implemented from the providers' documentation and a sample DNB record; the
fixtures in tests/fixtures/books/ are hand-made in those formats. Capture real
responses when running live for the first time (ROADMAP M6).
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Any, Protocol

import httpx
from lxml import etree

from . import isbn as isbnlib
from .models import BookInfo
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)


class ProviderError(Exception):
    pass


class Provider(Protocol):
    name: str

    async def by_isbn(self, isbn: str) -> BookInfo | None: ...

    async def search(
        self,
        *,
        query: str = "",
        title: str = "",
        author: str = "",
        subject: str = "",
        year_from: int | None = None,
        limit: int = 10,
        language: str = "",  # ISO 639-2 (bibliographic), e.g. "ger", "eng"; "" = any
    ) -> list[BookInfo]: ...


class _HttpProvider:
    name = "base"

    def __init__(
        self,
        *,
        user_agent: str,
        limiter: RateLimiter,
        timeout: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.limiter = limiter
        self.http = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": user_agent},
            follow_redirects=True,
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _get(self, url: str, params: dict[str, Any]) -> httpx.Response:
        async with self.limiter.slot():
            try:
                response = await self.http.get(url, params=params)
            except httpx.HTTPError as err:
                raise ProviderError(f"{self.name}: {type(err).__name__}") from None
        if response.status_code == 404:
            return response
        if response.status_code >= 400:
            raise ProviderError(f"{self.name}: HTTP {response.status_code}")
        return response

    def _json_object(self, response: httpx.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError:
            raise ProviderError(f"{self.name}: invalid JSON response") from None
        if not isinstance(data, dict):
            raise ProviderError(f"{self.name}: expected a JSON object")
        return data


# =============================================================================== DNB

MARC = "http://www.loc.gov/MARC21/slim"
NS = {"m": MARC}
_NONSORT = str.maketrans("", "", "\x98\x9c¬")


def _cql_quote(value: str) -> str:
    return '"' + value.replace('"', " ").strip() + '"'


class DnbSru(_HttpProvider):
    """Deutsche Nationalbibliothek SRU 1.1, CQL, MARC21-xml. Free, CC0 metadata.

    CQL indexes used (checked against ``operation=explain`` on 2026-12-11): num = ISBN,
    tit = title, per = person, sw = subject heading, woe = all words, jhr = year,
    spr = language code, partof = records that are part of a given record (series volumes).
    """

    name = "dnb"
    URL = "https://services.dnb.de/sru/dnb"

    async def by_isbn(self, isbn: str) -> BookInfo | None:
        records = await self._query(f"num={isbn}", limit=3)
        return next((r for r in records if isbn in r.isbns), records[0] if records else None)

    async def search(
        self, *, query="", title="", author="", subject="", year_from=None, limit=10, language=""
    ):
        clauses = []
        if query:
            clauses.append(f"woe={_cql_quote(query)}")
        if title:
            clauses.append(f"tit={_cql_quote(title)}")
        if author:
            clauses.append(f"per={_cql_quote(author)}")
        if subject:
            clauses.append(f"sw={_cql_quote(subject)}")
        if year_from:
            years = " or ".join(f"jhr={y}" for y in range(year_from, year_from + 3))
            clauses.append(f"({years})")
        if not clauses:
            return []
        if language:
            clauses.append(f"spr={_cql_quote(language)}")  # DNB language index (MARC 041)
        return await self._query(" and ".join(clauses), limit=limit)

    async def part_of(self, record_id: str, *, limit: int = 100) -> list[BookInfo]:
        """The volumes DNB links to a series record (``partof=<id>``, id from 800/830 $w)."""
        if not record_id.isalnum():
            return []
        return await self._query(f"partof={record_id}", limit=limit)

    async def _query(self, cql: str, *, limit: int) -> list[BookInfo]:
        response = await self._get(
            self.URL,
            {
                "version": "1.1",
                "operation": "searchRetrieve",
                "query": cql,
                "recordSchema": "MARC21-xml",
                "maximumRecords": str(min(limit, 100)),
            },
        )
        return parse_dnb_marcxml(response.content)


def _subfields(field: etree._Element, *codes: str) -> list[str]:
    return [
        (sf.text or "").translate(_NONSORT).strip()
        for sf in field.findall("m:subfield", NS)
        if not codes or sf.get("code") in codes
    ]


def _first(record: etree._Element, tag: str, *codes: str) -> str:
    for field in record.findall(f"m:datafield[@tag='{tag}']", NS):
        values = [v for v in _subfields(field, *codes) if v]
        if values:
            return " ".join(values)
    return ""


def _clean_sort_marks(text: str) -> str:
    """DNB wraps non-sorting articles in C1 control characters: '\x98Die\x9c Schule'."""
    return text.replace("\x98", "").replace("\x9c", "")


def _clean_name(name: str) -> str:
    """'Zeh, Juli' -> 'Juli Zeh' (display order, like the other providers)."""
    name = re.sub(r"[\s,.]+$", "", name)
    if name.count(",") == 1:
        last, first = (part.strip() for part in name.split(","))
        return f"{first} {last}" if first else last
    return name


def parse_dnb_marcxml(content: bytes) -> list[BookInfo]:
    try:
        root = etree.fromstring(content)
    except etree.XMLSyntaxError as err:
        raise ProviderError(f"dnb: invalid XML ({err})") from err
    books: list[BookInfo] = []
    for record in root.iter(f"{{{MARC}}}record"):
        control = {cf.get("tag"): cf.text or "" for cf in record.findall("m:controlfield", NS)}
        isbns: list[str] = []
        for tag in ("020", "776", "787"):  # own ISBNs, other physical forms, related items
            for field in record.findall(f"m:datafield[@tag='{tag}']", NS):
                isbns += isbnlib.extract(" ".join(_subfields(field)))
        isbns = list(dict.fromkeys(isbns))

        authors = [_clean_name(_first(record, "100", "a"))] if _first(record, "100", "a") else []
        for field in record.findall("m:datafield[@tag='700']", NS):
            roles = " ".join(_subfields(field, "4", "e")).casefold()
            if "aut" in roles or "verfasser" in roles:
                authors.append(_clean_name(" ".join(_subfields(field, "a"))))

        year_text = _first(record, "264", "c") or _first(record, "260", "c")
        year_match = re.search(r"\d{4}", year_text) or re.search(
            r"\d{4}", control.get("008", "")[7:11]
        )
        pages = re.search(r"(\d+)\s*(Seiten|S\.)", _first(record, "300", "a"))
        title = _clean_sort_marks(_first(record, "245", "a")).rstrip(" /:;")
        if not title:
            continue
        # series: 490 = statement as printed; 800/830 = linked series entry (+ its DNB id)
        series, series_number, series_ids = _first(record, "490", "a"), "", []
        series_number = _first(record, "490", "v")
        for tag in ("800", "830"):
            for field in record.findall(f"m:datafield[@tag='{tag}']", NS):
                name = " ".join(_subfields(field, "t" if tag == "800" else "a"))
                series = series or name
                series_number = series_number or " ".join(_subfields(field, "v"))
                for link in _subfields(field, "w"):
                    if link.startswith("(DE-101)"):
                        series_ids.append(link.removeprefix("(DE-101)"))
        subjects = []
        for tag in ("689", "650", "655"):
            for field in record.findall(f"m:datafield[@tag='{tag}']", NS):
                if (value := " ".join(_subfields(field, "a"))) and value not in subjects:
                    subjects.append(value)
        books.append(
            BookInfo(
                title=title,
                subtitle=_first(record, "245", "b").rstrip(" /:;"),
                authors=tuple(dict.fromkeys(a for a in authors if a)),
                isbn=isbns[0] if isbns else "",
                isbns=tuple(isbns),
                year=int(year_match.group(0)) if year_match else None,
                publisher=_first(record, "264", "b")
                or _first(record, "260", "b")
                or _first(record, "710", "a"),
                language=_first(record, "041", "a")[:3] or control.get("008", "")[35:38].strip(),
                series=_clean_sort_marks(series),
                series_number=series_number,
                series_ids=tuple(dict.fromkeys(series_ids)),
                subjects=tuple(subjects[:15]),
                description=_first(record, "520", "a"),
                page_count=int(pages.group(1)) if pages else None,
                work_id=control.get("001", ""),
                sources=("dnb",),
            )
        )
    return books


# ======================================================================= Open Library

OL_FIELDS = (
    "key,title,subtitle,author_name,first_publish_year,isbn,subject,cover_i,language,"
    "number_of_pages_median,publisher,edition_count"
)


class OpenLibrary(_HttpProvider):
    """search.json - one request returns a work with all its editions' ISBNs.

    Etiquette (openlibrary.org/developers/api): identify via User-Agent with contact,
    cache, no bulk single-book loops. Identified: 3 req/s; we use far less.
    """

    name = "openlibrary"
    BASE = "https://openlibrary.org"

    async def by_isbn(self, isbn: str) -> BookInfo | None:
        books = await self._search({"q": f"isbn:{isbn}"}, limit=1)
        if not books:
            return None
        return books[0] if books[0].isbn == isbn else _with_primary(books[0], isbn)

    async def search(
        self, *, query="", title="", author="", subject="", year_from=None, limit=10, language=""
    ):
        params: dict[str, str] = {}
        if query:
            params["q"] = query
        if title:
            params["title"] = title
        if author:
            params["author"] = author
        if subject:
            params["subject"] = subject
        if year_from:
            params["q"] = f"{params.get('q', '')} first_publish_year:[{year_from} TO *]".strip()
        if not params:
            return []
        if language:
            params["language"] = language  # works that have an edition in this language
        books = await self._search(params, limit=limit)
        return [replace(b, language=language) for b in books] if language else books

    async def description(self, work_id: str) -> str:
        """Work description (1 extra request) - only call for a single chosen book."""
        response = await self._get(f"{self.BASE}/works/{work_id}.json", {})
        if response.status_code == 404:
            return ""
        desc = self._json_object(response).get("description", "")
        if isinstance(desc, dict):
            desc = desc.get("value", "")
        return desc if isinstance(desc, str) else ""

    async def _search(self, params: dict[str, str], *, limit: int) -> list[BookInfo]:
        response = await self._get(
            f"{self.BASE}/search.json",
            {**params, "fields": OL_FIELDS, "limit": str(min(limit, 50))},
        )
        if response.status_code == 404:
            return []
        data = self._json_object(response)
        if not isinstance(data.get("docs"), list):
            raise ProviderError(f"{self.name}: missing search results")
        try:
            return parse_openlibrary_search(data)
        except (AttributeError, TypeError, ValueError):
            raise ProviderError(f"{self.name}: invalid search results") from None


def _with_primary(book: BookInfo, isbn: str) -> BookInfo:
    from dataclasses import replace

    isbns = (isbn, *[i for i in book.isbns if i != isbn])
    return replace(book, isbn=isbn, isbns=isbns)


def parse_openlibrary_search(data: dict[str, Any]) -> list[BookInfo]:
    books = []
    for doc in data.get("docs", []):
        if not doc.get("title"):
            continue
        isbns = isbnlib.normalize_all(doc.get("isbn", [])[:200])
        cover = doc.get("cover_i")
        languages = doc.get("language") or []
        books.append(
            BookInfo(
                title=doc["title"],
                subtitle=doc.get("subtitle", ""),
                authors=tuple(doc.get("author_name", [])[:5]),
                isbn=isbns[0] if isbns else "",
                isbns=tuple(isbns),
                year=doc.get("first_publish_year"),
                publisher=(doc.get("publisher") or [""])[0],
                language="ger" if "ger" in languages else (languages[0] if languages else ""),
                subjects=tuple(doc.get("subject", [])[:15]),
                page_count=doc.get("number_of_pages_median"),
                cover_url=f"https://covers.openlibrary.org/b/id/{cover}-M.jpg" if cover else "",
                work_id=str(doc.get("key", "")).removeprefix("/works/"),
                openlibrary_work=str(doc.get("key", "")).removeprefix("/works/"),
                sources=("openlibrary",),
            )
        )
    return books


# ====================================================================== Google Books


class GoogleBooks(_HttpProvider):
    """Optional (needs an API key). Default quota ~1000 requests/day per project.
    Used mainly to fill in descriptions."""

    name = "googlebooks"
    URL = "https://www.googleapis.com/books/v1/volumes"

    def __init__(self, *, api_key: str, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.api_key = api_key

    async def by_isbn(self, isbn: str) -> BookInfo | None:
        books = await self._query(f"isbn:{isbn}", limit=1)
        return books[0] if books else None

    async def search(
        self, *, query="", title="", author="", subject="", year_from=None, limit=10, language=""
    ):
        parts = [query] if query else []
        parts += [f"intitle:{title}"] if title else []
        parts += [f"inauthor:{author}"] if author else []
        parts += [f"subject:{subject}"] if subject else []
        if not parts:
            return []
        restrict = next((one for one, two in _ISO1_TO_2.items() if two == language), "")
        if language and not restrict:
            return []  # cannot filter by this language: return nothing rather than noise
        return await self._query(" ".join(parts), limit=limit, lang=restrict)

    async def _query(self, q: str, *, limit: int, lang: str = "") -> list[BookInfo]:
        params = {"q": q, "maxResults": str(min(limit, 40)), "key": self.api_key}
        if lang:
            params["langRestrict"] = lang
        response = await self._get(self.URL, params)
        if response.status_code == 404:
            return []
        data = self._json_object(response)
        if not isinstance(data.get("items", []), list):
            raise ProviderError(f"{self.name}: invalid search results")
        try:
            return parse_google_books(data)
        except (AttributeError, TypeError, ValueError):
            raise ProviderError(f"{self.name}: invalid search results") from None


_ISO1_TO_2 = {
    "de": "ger", "en": "eng", "fr": "fre", "es": "spa", "it": "ita", "tr": "tur",
    "sk": "slo", "cs": "cze", "pl": "pol", "uk": "ukr", "ru": "rus", "ar": "ara",
}  # fmt: skip


def parse_google_books(data: dict[str, Any]) -> list[BookInfo]:
    books = []
    for item in data.get("items", []):
        info = item.get("volumeInfo", {})
        if not info.get("title"):
            continue
        isbns = isbnlib.normalize_all(
            i.get("identifier", "") for i in info.get("industryIdentifiers", [])
        )
        year = re.match(r"\d{4}", info.get("publishedDate", ""))
        books.append(
            BookInfo(
                title=info["title"],
                subtitle=info.get("subtitle", ""),
                authors=tuple(info.get("authors", [])),
                isbn=isbns[0] if isbns else "",
                isbns=tuple(isbns),
                year=int(year.group(0)) if year else None,
                publisher=info.get("publisher", ""),
                language=_ISO1_TO_2.get(info.get("language", ""), info.get("language", "")),
                subjects=tuple(info.get("categories", [])),
                description=info.get("description", ""),
                page_count=info.get("pageCount"),
                cover_url=info.get("imageLinks", {})
                .get("thumbnail", "")
                .replace("http://", "https://"),
                work_id=item.get("id", ""),
                sources=("googlebooks",),
            )
        )
    return books
