"""HTML -> models. Every VÖBB-specific selector lives in this module.

Rules:
* Look up table columns by header text, never by position.
* Raise ParseError when a page is clearly the right screen but its content
  is unreadable - that is our "VÖBB changed the HTML" alarm.
* Every parser has a test against a saved page in tests/fixtures/adis/.

Selectors derived from voebb-sync (MIT) and home-assistant-voebb (Apache-2.0).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date

from bs4 import BeautifulSoup, Tag

from .errors import ParseError
from .models import AccountSummary, Format, ItemDetail, Loan, SearchResult
from .session import attr

_DATE_RE = re.compile(r"(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{4})")
_RENEWALS_RE = re.compile(r"(?P<n>\d+)\s+Verlängerung")
# Notes on rows that cannot be renewed (yet); also never twice on the same day
_RENEWAL_BLOCKED = ("nicht möglich", "nicht verlängerbar", "Heute verlängert")
_FACET_COUNT = re.compile(r"\s*\(\d+\)$")
_COVER_ISBN = re.compile(r"/cover/(97[89]\d{10})(?:/|$)")
_FORMAT_FACET_LABELS = {Format.BOOK: "Buch (Print)", Format.DEVICE: "Gerät (Laptop u.a.)"}


def parse_date(text: str) -> date | None:
    if m := _DATE_RE.search(text or ""):
        return date(int(m["y"]), int(m["m"]), int(m["d"]))
    return None


def _text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ", strip=True).replace("\xa0", " ").split()) if node else ""


def _cell_lines(cell: Tag) -> list[str]:
    """Split a <td> on <br> into its logical lines (without mutating the soup)."""
    lines: list[str] = []
    current: list[str] = []

    def flush() -> None:
        if joined := " ".join(" ".join(current).split()):
            lines.append(joined.replace("\xa0", " "))
        current.clear()

    for child in cell.children:
        if getattr(child, "name", None) == "br":
            flush()
        elif isinstance(child, Tag):
            current.append(child.get_text(" ", strip=True))
        else:
            current.append(str(child))
    flush()
    return lines


# --------------------------------------------------------------------- loans


def _split_title_cell(cell: Tag) -> tuple[str, str, str, str, str]:
    """(media_type, title, author, shelf_mark, barcode) from the Titel cell.

    The cell packs up to four lines: optional "[Medienart]", "Title / Author",
    shelf mark, barcode. "¬" marks leading articles ignored for sorting.
    """
    lines = [line.replace("¬", "") for line in _cell_lines(cell)]
    barcode = lines.pop() if len(lines) > 1 and lines[-1].isdigit() else ""
    shelf_mark = lines.pop() if len(lines) > 1 else ""
    media_type = ""
    if len(lines) > 1 and lines[0].startswith("[") and lines[0].endswith("]"):
        media_type = lines.pop(0)[1:-1]
    title, _, author = " ".join(lines).partition(" / ")
    return media_type, title.strip(), author.strip(), shelf_mark, barcode


def parse_loans(soup: BeautifulSoup) -> list[Loan]:
    """Parse the 'Meine Ausleihen' table, sorted by due date."""
    table = soup.find(id="resptable-1") or soup.select_one("table.rTable_table")
    if not isinstance(table, Tag):
        if re.search(r"keine\s+(Ausleihen|Medien)", soup.get_text(" ", strip=True), re.I):
            return []
        raise ParseError("no loans table on the Ausleihen page")

    headers = [_text(th).lower() for th in table.find_all("th")]
    if not headers:
        raise ParseError("loans table has no header row")

    def col(*names: str) -> int | None:
        return next((i for i, h in enumerate(headers) if any(n in h for n in names)), None)

    i_due, i_lib, i_title, i_note = col("fällig"), col("bibliothek"), col("titel"), col("hinweis")
    if i_title is None or i_due is None:
        raise ParseError(f"loans table lacks Titel/Fällig columns; headers={headers}")

    body = table.find("tbody") or table
    loans: list[Loan] = []
    for row in body.find_all("tr", recursive=False):
        cells = row.find_all("td", recursive=False)
        if len(cells) <= max(i_title, i_due):
            continue  # header row or layout row
        media_type, title, author, shelf_mark, barcode = _split_title_cell(cells[i_title])
        if not title:
            continue  # empty accounts render one all-blank row (since Sept 2026)
        note = (
            " ".join(_cell_lines(cells[i_note]))
            if i_note is not None and i_note < len(cells)
            else ""
        )
        checkbox = row.find("input", attrs={"type": "checkbox"})
        renewals = _RENEWALS_RE.search(note)
        loans.append(
            Loan(
                title=title,
                author=author,
                due_date=parse_date(_text(cells[i_due])),
                library=_text(cells[i_lib]) if i_lib is not None and i_lib < len(cells) else "",
                media_type=media_type,
                shelf_mark=shelf_mark,
                barcode=barcode,
                renewals=int(renewals["n"]) if renewals else 0,
                renewal_blocked=any(t in note for t in _RENEWAL_BLOCKED),
                note=note,
                checkbox=attr(checkbox, "value") if isinstance(checkbox, Tag) else "",
            )
        )
    return sorted(loans, key=lambda loan: loan.due_date or date.max)


# ------------------------------------------------------------------- account


def _count(soup: BeautifulSoup, noun: str) -> int | None:
    """'5 Ausleihen' / 'Keine Vormerkungen' on the account overview."""
    if soup.find(string=re.compile(rf"Keine {noun}")):
        return 0
    pattern = re.compile(rf"(?P<n>\d+)\s+{noun}")
    if (node := soup.find(string=pattern)) and (m := pattern.search(str(node))):
        return int(m["n"])
    return None


def parse_account_summary(soup: BeautifulSoup) -> AccountSummary:
    """Parse 'Mein Konto - Übersicht'."""
    values = {
        _text(dt): _text(dd)
        for dt in soup.find_all("dt")
        if isinstance(dd := dt.find_next_sibling("dd"), Tag)
    }
    valid = values.get("Ausweis gültig bis")
    return AccountSummary(
        loans=_count(soup, "Ausleihe"),
        reservations=_count(soup, "Vormerkung"),
        ready_for_pickup=_count(soup, "Bereitstellung"),
        orders=_count(soup, "Bestellung"),
        pickup_code=values.get("Abholcode"),
        card_valid_until=parse_date(valid) if valid else None,
    )


# -------------------------------------------------------------------- search


def _availability(label: str) -> bool | None:
    low = label.casefold()
    if not low:
        return None
    if low.startswith(("nicht", "entliehen", "vorgemerkt", "bestellt")):
        return False
    if low.startswith("verfügbar"):
        return True
    return None  # unknown label - extend when you see new ones in fixtures


def parse_search_results(soup: BeautifulSoup) -> list[SearchResult]:
    """Parse a 'Trefferliste'. Returns [] for an empty result list."""
    results: list[SearchResult] = []
    for index, li in enumerate(soup.select("li.rList_li"), start=1):
        title_cell = li.select_one(".rList_titel")
        title = _text(title_cell)
        if not title:
            continue
        number = _text(li.select_one(".rList_num"))
        link = title_cell.find("a") if title_cell else None
        avail_icon = li.select_one(".rList_availability img")
        media_icon = li.select_one(".rList_medium img")
        cover = li.select_one(".rList_cover img")
        availability = attr(avail_icon, "alt") or attr(avail_icon, "title")
        cover_url = attr(cover, "data-src") or attr(cover, "src")
        isbn_match = _COVER_ISBN.search(cover_url)
        results.append(
            SearchResult(
                position=int(number) if number.isdigit() else index,
                title=title,
                item_id=attr(li, "data-ajax"),
                # the first .rList_name is a spacer; the filled one holds the author line
                author=next((t for n in li.select(".rList_name") if (t := _text(n))), ""),
                year=_text(li.select_one(".rList_jahr")),
                media_type=attr(media_icon, "alt") or attr(media_icon, "title"),
                availability=availability,
                available=_availability(availability),
                cover_url=cover_url,
                url=attr(link, "href") if isinstance(link, Tag) else "",
                isbn=isbn_match.group(1) if isbn_match else "",
            )
        )
    return results


def format_checkbox_ids(soup: BeautifulSoup, formats: Iterable[Format]) -> list[str]:
    """Checkbox ids of the given formats in the result list's 'Medienart' facet.

    Only the Medienart branch: the server ANDs across branches, ORs within one.
    Formats absent from the current result set are dropped.
    """
    branch = next(
        (
            b
            for b in soup.select("div.cbtree_div li.cbtree_branch_li")
            if _text(b.find("button")) == "Medienart"
        ),
        None,
    )
    if branch is None:
        return []
    by_label: dict[str, str] = {}
    for link in branch.select("a.cbtree_leaf_a"):
        label = _FACET_COUNT.sub("", _text(link)).casefold()
        by_label.setdefault(label, attr(link, "id").replace("lnk-", "sub-", 1))
    wanted = [_FORMAT_FACET_LABELS.get(f, f.value).casefold() for f in formats]
    return [by_label[label] for label in wanted if label in by_label]


# --------------------------------------------------------------- item detail


def parse_item_detail(soup: BeautifulSoup, item_id: str, url: str = "") -> ItemDetail:
    """Parse a title's detail page incl. per-branch copies.

    TODO(milestone 1): no fixture yet. Capture one with
        uv run python scripts/trace.py item AK03318824 --out /tmp/trace
    anonymise nothing (catalogue pages hold no personal data), save it as
    tests/fixtures/adis/item.html, then implement:
      * bibliographic block (title/author/year/ISBN) - probably a <dl>/<table>
      * the holdings table ("Exemplare"): branch, shelf mark, status text,
        due date when on loan, location; header-driven like parse_loans.
    Until then this raises, so nothing downstream mistakes "unparsed" for
    "not available anywhere".
    """
    raise ParseError(
        f"item detail parsing not implemented yet (item {item_id}); "
        "capture a fixture with scripts/trace.py and implement parse_item_detail()"
    )
