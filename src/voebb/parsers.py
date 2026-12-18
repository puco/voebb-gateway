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
from .models import (
    AccountSummary,
    BranchInfo,
    Copy,
    Format,
    HoursBlock,
    ItemDetail,
    Loan,
    OrderForm,
    SearchResult,
    SeriesStatement,
)
from .session import attr

_DATE_RE = re.compile(r"(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{4})")
_RENEWALS_RE = re.compile(r"(?P<n>\d+)\s+Verlängerung")
# Notes on rows that cannot be renewed (yet); also never twice on the same day
_RENEWAL_BLOCKED = ("nicht möglich", "nicht verlängerbar", "Heute verlängert")
_FACET_COUNT = re.compile(r"\s*\(\d+\)$")
_COVER_ISBN = re.compile(r"/cover/(97[89]\d{10})(?:/|$)")
_COVER_EAN = re.compile(r"/cover/(\d{13})(?:/|$)")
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
    if low.startswith(
        ("nicht", "zurzeit nicht", "entliehen", "ausgeliehen", "vorgemerkt", "bestellt")
    ):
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
        ean_match = _COVER_EAN.search(cover_url)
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
                ean=ean_match.group(1) if ean_match and not isbn_match else "",
            )
        )
    return results


_HITS = re.compile(r"Treffer:\s*(?P<n>\d+)")
_NO_SCOPE = {"bitte auswählen"}
NEXT_PAGE_TITLE = "nächster"


def parse_hit_count(soup: BeautifulSoup) -> int | None:
    """'Treffer: 132 in Pankow: …' above the result list; None when absent."""
    if (node := soup.find(string=_HITS)) and (m := _HITS.search(str(node))):
        return int(m["n"])
    return None


def parse_scope_options(soup: BeautifulSoup) -> list[str]:
    """Values of the search box's scope dropdown ('Überall suchen', 'Bibliotheksbestand',
    'Pankow: Bibliothek am Wasserturm', …), in page order."""
    box = soup.find(attrs={"name": "$Autosuggest"})
    select = box.find_next("select") if isinstance(box, Tag) else None
    if not isinstance(select, Tag):
        select = soup.find("select", attrs={"name": "$Select"})
    if not isinstance(select, Tag):
        return []
    values = []
    for option in select.find_all("option"):
        value = attr(option, "value") or _text(option)
        if value and value.casefold() not in _NO_SCOPE:
            values.append(value)
    return values


def next_page_control(soup: BeautifulSoup) -> str | None:
    """Name of the enabled 'nächster' toolbar image button of a result list, or None on
    the last page. A browser submits it as ``<name>.x`` / ``<name>.y`` - no JS needed."""
    for button in soup.select("input[type=image]"):
        label = (attr(button, "title") or attr(button, "alt")).strip().casefold()
        if label == NEXT_PAGE_TITLE:
            if button.has_attr("disabled") or "toolbar_img_dis" in (button.get("class") or []):
                return None
            return attr(button, "name") or None
    return None


# Platform marker in console game titles: "Pikmin 4 : [Nintendo Switch]",
# "Splatoon raiders : [Nintendo Switch 2]". Most specific first.
PLATFORMS: tuple[tuple[str, str], ...] = (
    ("nintendo switch 2", "switch2"),
    ("nintendo switch", "switch"),
    ("playstation 5", "ps5"),
    ("playstation 4", "ps4"),
    ("xbox series", "xbox_series"),
    ("xbox one", "xbox_one"),
    ("nintendo wii u", "wii_u"),
    ("nintendo wii", "wii"),
    ("nintendo 3ds", "3ds"),
)
_BRACKET = re.compile(r"\[(?P<label>[^\]]+)\]")
_TABLETOP_LABELS = (Format.TABLETOP_GAME.value, "Brettspiel", "Spiel")


def game_kind(media_type: str, title: str) -> str:
    """Catalogue game kind, with a platform code where the title supplies one."""
    media = " ".join(media_type.strip("[] ").casefold().split())
    if media == Format.CONSOLE_GAME.value.casefold():
        return split_platform(title)[1] or "console_game"
    if media in {label.casefold() for label in _TABLETOP_LABELS}:
        return "board_game"
    return ""


def split_platform(title: str) -> tuple[str, str]:
    """('Pikmin 4', 'switch') from 'Pikmin 4 : [Nintendo Switch]'.

    The platform is the bracketed part naming a known console; ('<title>', '') when
    there is none (e.g. collection records like 'Konsolenspiele für Nintendo Switch').
    """
    for match in _BRACKET.finditer(title):
        label = " ".join(match["label"].casefold().split())
        code = next((c for name, c in PLATFORMS if label.startswith(name)), "")
        if code:
            rest = title[: match.start()] + title[match.end() :]
            rest = re.sub(r"\s*[:;]\s*$", "", rest.strip())
            rest = re.sub(r"\s*[:;]\s*[:;]\s*", " : ", rest)
            return " ".join(rest.split()), code
    return title, ""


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
    wanted = [
        label.casefold()
        for f in formats
        for label in (
            _TABLETOP_LABELS
            if f == Format.TABLETOP_GAME
            else (_FORMAT_FACET_LABELS.get(f, f.value),)
        )
    ]
    return list(dict.fromkeys(by_label[label] for label in wanted if label in by_label))


# --------------------------------------------------------------- item detail


_ROLE = re.compile(r"\s*\[[^\]]*\]$")  # "Rahner, Thomas [Verfasser/in]"
_YEAR = re.compile(r"\b(1[5-9]\d{2}|20\d{2})\b")
_HOLDING_HEADERS = ("Bibliothek", "Verfügbarkeit")


def _isbn13(raw: str) -> str:
    """'3-580-63325-2' / '978-3-7373-5683-1' -> ISBN-13 digits, '' if not an ISBN."""
    digits = re.sub(r"[^0-9X]", "", raw.upper())
    if len(digits) == 13 and digits.isdigit() and digits.startswith(("978", "979")):
        return digits
    if len(digits) == 10 and digits[:9].isdigit():
        core = "978" + digits[:9]
        check = (10 - sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(core)) % 10) % 10
        return core + str(check)
    return ""


def _detail_fields(soup: BeautifulSoup) -> dict[str, Tag]:
    """The 'Vollanzeige' key/value rows (<th scope=row> label -> <td>), first wins."""
    fields: dict[str, Tag] = {}
    for th in soup.select("table.gi th[scope=row]"):
        td = th.find_next_sibling("td")
        if (label := _text(th)) and isinstance(td, Tag):
            fields.setdefault(label, td)
    return fields


def _names(cell: Tag | None, role: str = "") -> list[str]:
    """Names in a person cell (one link per entry, "[Role]" suffix stripped).

    With ``role``, only entries whose suffix mentions it, e.g. "Verfasser".
    """
    if cell is None:
        return []
    links = cell.find_all("a")
    raw = [_text(a) for a in links] if links else _cell_lines(cell)
    return [n for r in raw if role in r and (n := _ROLE.sub("", r).strip())]


def _series_statements(cell: Tag | None) -> tuple[SeriesStatement, ...]:
    if cell is None:
        return ()
    links = cell.find_all("a")
    values = [_text(a) for a in links] if links else _cell_lines(cell)
    statements = []
    for raw in values:
        text = raw.removeprefix("(").removesuffix(")") if raw.startswith("(") else raw
        name, _, number = text.partition(" ; ")
        if name := name.replace("¬", "").strip():
            statements.append(SeriesStatement(name, number.strip()))
    return tuple(statements)


def _copies(soup: BeautifulSoup) -> list[Copy]:
    """The holdings table, header-driven. No table (e.g. e-media) -> []."""
    table = next(
        (
            t
            for t in soup.select("table")
            if all(h in [_text(th) for th in t.select("thead th")] for h in _HOLDING_HEADERS)
        ),
        None,
    )
    if table is None:
        return []
    headers = [_text(th) for th in table.select("thead th")]

    def col(cells: list[Tag], name: str) -> Tag | None:
        return (
            cells[headers.index(name)]
            if name in headers and headers.index(name) < len(cells)
            else None
        )

    copies: list[Copy] = []
    for tr in table.select("tbody tr"):
        cells = tr.find_all("td")
        branch = _text(col(cells, "Bibliothek"))
        if not branch:
            continue
        location_cell = col(cells, "Standort")
        status_cell = col(cells, "Verfügbarkeit")
        status = _text(status_cell)
        marker = (
            status_cell.find("span", class_=["available", "notavailable"]) if status_cell else None
        )
        if isinstance(marker, Tag):
            available: bool | None = "available" in (marker.get("class") or [])
        else:
            available = _availability(status)
        copies.append(
            Copy(
                branch=branch,
                shelf_mark=_text(col(cells, "Signatur")),
                status=status,
                available=available,
                due_date=None if available else parse_date(status),
                location=_text(location_cell),
                order_info=_text(col(cells, "Bestellmöglichkeit")),
                location_lines=tuple(_cell_lines(location_cell)) if location_cell else (),
                area=_text(col(cells, "Bereich")),
                sub_area=_text(col(cells, "Unterbereich")),
            )
        )
    return copies


def parse_item_detail(soup: BeautifulSoup, item_id: str, url: str = "") -> ItemDetail:
    """Parse a title's 'Vollanzeige': bibliographic rows plus the per-branch holdings.

    Raises ParseError when the page has no title row - never returns an item
    without copies for a page it could not read, so "unparsed" is not mistaken
    for "not available anywhere".
    """
    fields = _detail_fields(soup)
    title_cell = fields.get("Titel")
    if title_cell is None:
        raise ParseError(f"item {item_id}: no 'Titel' row on the detail page")
    title, _, responsibility = _text(title_cell).partition(" / ")

    # 'Verfasser' row if present; 'Person' may be an illustrator, so prefer its authors
    authors = (
        _names(fields.get("Verfasser"))
        or _names(fields.get("Person"), role="Verfasser")
        or _names(fields.get("Person"))
    )

    media_cell = fields.get("Medienart")
    media_icon = media_cell.find("img") if media_cell else None
    media_type = attr(media_icon, "alt") or _text(media_cell).strip("[] ")

    year = _YEAR.findall(_text(fields.get("Veröffentlichung")))
    isbn_cell = fields.get("ISBN")
    isbns = [i for line in (_cell_lines(isbn_cell) if isbn_cell else []) if (i := _isbn13(line))]

    return ItemDetail(
        item_id=item_id,
        title=title.strip(),
        author="; ".join(authors) or responsibility.strip(),
        year=year[-1] if year else "",
        media_type=media_type,
        isbn=isbns[0] if isbns else "",
        copies=tuple(_copies(soup)),
        url=url,
        series=_series_statements(fields.get("Gesamtwerk")),
        audience=tuple(_cell_lines(audience)) if (audience := fields.get("Zielgruppe")) else (),
        languages=tuple(_cell_lines(languages)) if (languages := fields.get("Sprache")) else (),
    )


# ------------------------------------------------------------------ branch directory

WEEKDAYS_DE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
_FROM_RE = re.compile(r"\bab(?: dem)? (\d{1,2}\.\d{1,2}\.\d{4})")
_RANGE_RE = re.compile(
    r"\bvom (\d{1,2}\.\d{1,2}\.\d{4}) bis (?:zum )?(\d{1,2}\.\d{1,2}\.\d{4})", re.I
)
_GEO_RE = re.compile(
    r'"name"\s*:\s*"(?P<name>[^"]+)"[^{}]*?\}\s*,\s*"geometry"\s*:\s*\{[^{}]*?'
    r'"coordinates"\s*:\s*\[\s*(?P<a>-?\d+\.\d+)\s*,\s*(?P<b>-?\d+\.\d+)\s*\]'
)


def _de_date(text: str) -> date | None:
    match = _DATE_RE.search(text)
    if not match:
        return None
    try:
        return date(int(match["y"]), int(match["m"]), int(match["d"]))
    except ValueError:
        return None


def _hours_blocks(dd: Tag) -> tuple[HoursBlock, ...]:
    """'<b>Montag</b> 10:00 - 19:00 Uhr (…)<br>…<h3>Achtung: … ab 24.12.2026 …</h3><b>…'"""
    blocks: list[HoursBlock] = []
    heading, days, current = "", [""] * 7, None

    def close() -> None:
        if any(days) or heading:
            starts = ends = None
            if found := _RANGE_RE.search(heading):
                starts, ends = _de_date(found[1]), _de_date(found[2])
            elif found := _FROM_RE.search(heading):
                starts = _de_date(found[1])
            blocks.append(HoursBlock(heading, starts, ends, tuple(d.strip() for d in days)))

    for node in dd.children:
        if isinstance(node, Tag) and node.name == "h3":
            close()
            heading, days, current = _text(node).rstrip(":").strip(), [""] * 7, None
        elif isinstance(node, Tag) and node.name == "b" and _text(node) in WEEKDAYS_DE:
            current = WEEKDAYS_DE.index(_text(node))
        elif isinstance(node, Tag) and node.name == "br":
            current = None
        elif current is not None:
            text = node.get_text(" ") if isinstance(node, Tag) else str(node)
            days[current] = " ".join(f"{days[current]} {text}".split())
    close()
    return tuple(blocks)


def parse_branch_directory(soup: BeautifulSoup) -> list[BranchInfo]:
    """'Kontakt und Standorte': one accordion per branch with a <dl> of fields; the map's
    GeoJSON (in a script) gives coordinates by name. Header-driven: unknown fields are
    ignored, a page without entries raises."""
    coords: dict[str, tuple[float, float]] = {}
    for script in soup.find_all("script"):
        for match in _GEO_RE.finditer(script.string or ""):
            a, b = float(match["a"]), float(match["b"])
            coords[match["name"].strip()] = (a, b) if a > b else (b, a)  # Berlin: lat > lon
    branches: list[BranchInfo] = []
    for box in soup.select("div.accordion"):
        title = box.select_one(".accordion-title")
        panel = box.select_one("dl")
        if not isinstance(title, Tag) or not isinstance(panel, Tag):
            continue
        name = _text(title)
        fields: dict[str, Tag] = {}
        for dt in panel.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            if isinstance(dd, Tag):
                fields[_text(dt)] = dd

        def value(label: str, fields: dict[str, Tag] = fields) -> str:
            dd = fields.get(label)
            return " ".join(dd.get_text(" ").split()) if dd else ""

        address = ()
        if (dd := fields.get("Adresse")) is not None:
            address = tuple(line.strip() for line in dd.get_text("\n").split("\n") if line.strip())
        hours = _hours_blocks(fields["Öffnungszeiten"]) if "Öffnungszeiten" in fields else ()
        features = tuple(
            dict.fromkeys(attr(img, "alt") for img in box.select("img.toggler-filter-icon"))
        )
        urls = tuple(
            dict.fromkeys(
                attr(a, "href") for a in (fields.get("Weitere URLs") or Tag(name="x")).find_all("a")
            )
        )
        lat_lon = coords.get(name)
        branches.append(
            BranchInfo(
                name=name,
                district=value("Bezirk"),
                address=address,
                phone=value("Telefon"),
                email=value("E-Mail"),
                notice=value("Hinweis"),
                hours=hours,
                external_return=value("Außenrückgabe"),
                features=tuple(f for f in features if f),
                urls=tuple(u for u in urls if u),
                lat=lat_lon[0] if lat_lon else None,
                lon=lat_lon[1] if lat_lon else None,
            )
        )
    if not branches:
        raise ParseError("branch directory: no entries found")
    return branches


# ------------------------------------------------------------------------- orders

ORDER_SCREEN = "Bestellvorgang"
_ORDER_SUCCESS = re.compile(
    r"(?i)\b(?:ihre )?(?:bestellung|vormerkung) "
    r"(?:wurde|ist) (?:erfolgreich )?(?:ausgeführt|angenommen|durchgeführt|gespeichert)\b"
)


def _labelled(soup: BeautifulSoup, label: str) -> Tag | None:
    """The form control a <label> with this text points to (for=id)."""
    for lab in soup.find_all("label"):
        if _text(lab).casefold() == label.casefold() and (target := attr(lab, "for")):
            found = soup.find(id=target)
            return found if isinstance(found, Tag) else None
    return None


def parse_order_form(soup: BeautifulSoup) -> OrderForm:
    """Parse the 'Bestellvorgang' screen. Label-driven: the controls are found by their
    <label> text, the button by its value. ParseError when the pickup dropdown or the
    'Weiter' button is missing (screen changed) - never guess a field name."""
    pickup = _labelled(soup, "Ausgabeort")
    if pickup is None or pickup.name != "select" or not attr(pickup, "name"):
        raise ParseError("order form: no 'Ausgabeort' dropdown")
    options = tuple(
        value
        for option in pickup.find_all("option")
        if (value := (attr(option, "value") or _text(option)).strip())
    )
    if not options:
        raise ParseError("order form: the 'Ausgabeort' dropdown is empty")
    button = soup.find("input", attrs={"type": "submit", "value": "Weiter"})
    if not isinstance(button, Tag) or not attr(button, "name"):
        raise ParseError("order form: no 'Weiter' button")
    heading = soup.find(lambda t: t.name in ("h2", "h3") and _text(t).startswith("Titel:"))
    hint = ""
    for p in soup.find_all("p"):
        if "Bereitstellung" in _text(p) or "Expressbestellung" in _text(p):
            hint = " ".join(_text(q) for q in p.parent.find_all("p")) if p.parent else _text(p)
            break
    names = {
        key: attr(_labelled(soup, label), "name")
        for key, label in (
            ("notify", "Benachrichtigung bei Bereitstellung"),
            ("express", "Expressbestellung"),
            ("reading_room", "Auch Lesesaalbestellung"),
        )
    }
    return OrderForm(
        title=_text(heading).removeprefix("Titel:").strip() if heading else "",
        pickup_field=attr(pickup, "name"),
        pickup_options=options,
        next_button=attr(button, "name"),
        notify_field=names["notify"],
        express_field=names["express"],
        reading_room_field=names["reading_room"],
        hint=" ".join(hint.split()),
    )


def order_outcome(soup: BeautifulSoup) -> tuple[bool, str]:
    """(looks placed, VÖBB's message) for the page after the order was sent.

    Not yet seen live (ROADMAP M4): success is judged by wording, so callers must also
    check the account counters (orders / reservations / Bereitstellungen)."""
    error = ""
    for el in soup.select(".fehler, .error"):
        if text := _text(el):
            return False, text
    for el in soup.select("[role=alert], .meldung, .message"):
        if text := _text(el):
            error = text
            break
    main = soup.find("main") or soup.body or soup
    text = " ".join(_text(main).split()) if isinstance(main, Tag) else ""
    sentence = next(
        (s.strip() for s in re.split(r"(?<=[.!])\s+", text) if _ORDER_SUCCESS.search(s)), ""
    )
    if error and not sentence:
        return False, error
    return bool(sentence), sentence or error
