"""Demo gateway with made-up data - for screenshots, UI work and trying the web app.

    uv run python scripts/demo.py                  # http://localhost:8097/web/
    uv run python scripts/demo.py --port 8099 --data-dir /tmp/voebb-demo

Nothing here talks to the network: the VÖBB client, the metadata providers (DNB / Open
Library) and the cover fetcher are replaced by in-memory fakes, the home position is a
fixed point (Alexanderplatz, no geocoding) and the poller is off. Three invented card
holders (Anna, Ben, Lea) with invented books, shelf marks and wishes; branch names,
addresses and opening hours are the real, public ones bundled in ``src/gateway/data``.
Only the Libraries map loads OpenStreetMap tiles in the browser.

The web app runs without login (``VOEBB_WEB_NO_LOGIN``, localhost only). Each start
builds a fresh data directory (default: a temporary one), so the demo always looks the
same: some loans due soon, one overdue, two items already in the bag for a trip to the
Wasserturm library, wishes on a shelf, a followed author and a series.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import secrets
import shutil
import struct
import tempfile
import time
import zlib
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import uvicorn

from books import BookInfo, BookLookup, Cover
from gateway.app import build_service, create_app
from gateway.config import Settings
from gateway.covers import CoverService
from gateway.discovery import DiscoveryService
from gateway.games import in_scope
from voebb import (
    Account,
    AccountSummary,
    Copy,
    ItemDetail,
    Loan,
    NotSupportedYet,
    OrderPreview,
    RenewResult,
    SearchResult,
    Throttle,
)

TODAY = date.today()
WASSERTURM = "Pankow: Bibliothek am Wasserturm"
BOELL = "Pankow: Heinrich-Böll-Bibliothek"
KIJUBI = "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum"
TUCHOLSKY = "Pankow: Kurt-Tucholsky-Bibliothek (Pankow)"
AGB = "ZLB: Amerika-Gedenkbibliothek (AGB)"
SCHAEFFER = "Mitte: Bezirkszentralbibliothek Philipp Schaeffer"
SERIES = "Die Leuchtturm-Detektive"


def isbn13(n: int) -> str:
    """A syntactically valid ISBN-13 in the 979-12 range (made up, never looked up)."""
    body = f"97912{n:07d}"
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(body))
    return body + str((10 - total % 10) % 10)


def days(n: int) -> date:
    return TODAY + timedelta(days=n)


# ------------------------------------------------------------------ the household

PEOPLE = {
    "anna": {"display": "Anna", "branches": f"{WASSERTURM},{BOELL}"},
    "ben": {"display": "Ben", "branches": f"{WASSERTURM},{KIJUBI}"},
    "lea": {"display": "Lea", "branches": f"{WASSERTURM},{TUCHOLSKY}"},
}

# (title, author, branch, media type, shelf mark, due in days, renewals, cover isbn no.)
# fmt: off
LOANS: dict[str, list[tuple]] = {
    "anna": [
        ("Das Haus am Kanal : Roman", "Lena Morgenroth", WASSERTURM, "Buch", "Roman MORG", 2, 1, 1),
        ("Stille Wasser : Kriminalroman", "Jonas Feldhaus", WASSERTURM, "Buch", "Krimi FELD", 9, 0, 2),
        ("Brot backen mit Sauerteig", "Marta Kornfeld", WASSERTURM, "Buch", "Hau 512 KORN", 9, 0, 3),
        ("Berlin zu Fuß : 30 Spaziergänge", "Paul Wegner", BOELL, "Buch", "Reise 120 WEGN", -1, 2, 4),
        ("Klangwelten : Jazz aus Berlin", "Trio Nordlicht", WASSERTURM, "CD", "CD Jazz NORD", 16, 0, 5),
    ],
    "ben": [
        (f"{SERIES}. - 1. Das Rätsel der Möwe", "Clara Sonnberg", WASSERTURM, "Buch", "1.2 SONN", 2, 1, 11),
        (f"{SERIES}. - 2. Der verschwundene Schlüssel", "Clara Sonnberg", WASSERTURM, "Buch", "1.2 SONN", 2, 1, 12),
        (f"{SERIES}. - 4. Sturm über der Insel", "Clara Sonnberg", WASSERTURM, "Buch", "1.2 SONN", 9, 0, 14),
        ("Dinos entdecken : Sachbuch für Kinder", "Felix Steinmann", KIJUBI, "Buch", "2.3 STEI", 5, 0, 6),
        ("Robo-Rallye : Brettspiel", "", WASSERTURM, "Konventionelles Spiel", "Spiel ROBO", 3, 0, 0),
        ("Kosmo-Kart : Rennen im All", "", WASSERTURM, "Konsolenspiel", "Kon Switch KOSM", 3, 0, 0),
    ],
    "lea": [
        ("Kleine Maus, wo bist du?", "Hanna Blum", WASSERTURM, "Buch", "0.1 BLUM", 9, 0, 7),
        ("Gute Nacht, kleiner Igel", "Hanna Blum", BOELL, "Buch", "0.1 BLUM", 16, 0, 8),
        ("Lieder für den Morgenkreis", "Die Spatzenbande", WASSERTURM, "CD", "CD Kind SPAT", 9, 1, 9),
    ],
}

SUMMARIES = {
    "anna": AccountSummary(reservations=2, ready_for_pickup=1, orders=0, pickup_code="27 Ka",
                           card_valid_until=days(260)),
    "ben": AccountSummary(reservations=1, ready_for_pickup=0, orders=0, pickup_code="27 Kb",
                          card_valid_until=days(400)),
    "lea": AccountSummary(reservations=0, ready_for_pickup=0, orders=0, pickup_code="27 Kc",
                          card_valid_until=days(20)),
}

# Catalogue records: (item id, title, author, year, media type, isbn no., copies)
# copies: (branch, shelf mark, available, due in days or None)
CATALOGUE = [
    ("AK90000101", "Die Spur im Schnee : Kriminalroman", "Jonas Feldhaus", "2025", "Buch", 21,
     [(WASSERTURM, "Krimi FELD", True, None), (SCHAEFFER, "Krimi FELD", True, None),
      (BOELL, "Krimi FELD", False, 12)]),
    ("AK90000102", "Stille Wasser : Kriminalroman", "Jonas Feldhaus", "2023", "Buch", 2,
     [(WASSERTURM, "Krimi FELD", False, 9), (AGB, "Krimi FELD", True, None)]),
    ("AK90000103", "Gemüse aus dem Balkongarten", "Marta Kornfeld", "2024", "Buch", 22,
     [(BOELL, "Gar 330 KORN", True, None), (AGB, "Gar 330 KORN", True, None)]),
    ("AK90000104", "Hallo, kleiner Fuchs", "Hanna Blum", "2022", "Buch", 23,
     [(TUCHOLSKY, "0.1 BLUM", True, None), (KIJUBI, "0.1 BLUM", False, 6)]),
    ("AK90000105", "Der Nordwind : Roman", "Lena Morgenroth", "2021", "Buch", 24,
     [(WASSERTURM, "Roman MORG", False, 4), (SCHAEFFER, "Roman MORG", True, None)]),
    ("AK90000106", "Das Haus am Kanal : Roman", "Lena Morgenroth", "2024", "Buch", 1,
     [(WASSERTURM, "Roman MORG", False, 2), (BOELL, "Roman MORG", True, None)]),
]
SERIES_TITLES = ["Das Rätsel der Möwe", "Der verschwundene Schlüssel", "Die Flaschenpost",
                 "Sturm über der Insel", "Nebel im Hafen", "Das Geheimnis der Sandbank"]
SERIES_COPIES = {
    3: [(WASSERTURM, "1.2 SONN", True, None), (KIJUBI, "1.2 SONN", True, None)],
    5: [(WASSERTURM, "1.2 SONN", False, 11), (KIJUBI, "1.2 SONN", False, 3)],
    6: [(AGB, "1.2 SONN", True, None)],
}
CATALOGUE += [
    (f"AK9000020{n}", f"{SERIES}. - {n}. {title}", "Clara Sonnberg", "2024", "Buch", 10 + n,
     SERIES_COPIES.get(n, [(WASSERTURM, "1.2 SONN", False, 9), (KIJUBI, "1.2 SONN", True, None)]))
    for n, title in enumerate(SERIES_TITLES, 1)
]

CATALOGUE += [
    # an audiobook edition next to the book: the wishlist offers "Switch to the book"
    ("AK90000304", f"{SERIES}. - 4. Sturm über der Insel [Tonträger]", "Clara Sonnberg", "2024",
     "CD", 14, [(KIJUBI, "CD Kind SONN", True, None)]),
    # one game, two records: KiJuBi (Freihand + Magazin copy) and the AGB
    ("AK90000401", "Kosmo-Kart : Rennen im All [Nintendo Switch]", "", "2024", "Konsolenspiel",
     30, [(KIJUBI, "Kon Switch KOSM", True, None, "Freihand"),
          (KIJUBI, "Kon Switch KOSM", True, None, "Magazin")]),
    ("AK90000402", "Kosmo-Kart : Rennen im All [Nintendo Switch]", "", "2024", "Konsolenspiel",
     30, [(AGB, "Kon Switch KOSM", False, 5, "Freihand")]),
    ("AK90000403", "Robo-Rallye : Das Spiel [Nintendo Switch]", "", "2023", "Konsolenspiel",
     31, [(KIJUBI, "Kon Switch ROBO", False, 8, "Freihand")]),
]
GAMES = [  # (scope as in the search dropdown, item id, on the shelf there)
    ("ZLB Kinder- und Jugendbibliothek", "AK90000401", True),
    ("ZLB Kinder- und Jugendbibliothek", "AK90000403", False),
    ("ZLB Zentral- und Landesbibliothek", "AK90000402", False),
]
# The search box's library dropdown: one entry per district branch, the ZLB houses
# spelled differently (as on voebb.de)
SCOPES = [
    "Überall suchen",
    "Bibliotheksbestand",
    *sorted({c[0] for row in CATALOGUE for c in row[6] if not c[0].startswith("ZLB")}),
    "ZLB Kinder- und Jugendbibliothek",
    "ZLB Zentral- und Landesbibliothek",
]

WISHES = [  # (person, item id, available branches the poller last saw)
    ("anna", "AK90000101", [WASSERTURM]),
    ("anna", "AK90000103", [BOELL]),
    ("anna", "AK90000105", []),
    ("ben", "AK90000203", [WASSERTURM, KIJUBI]),
    ("ben", "AK90000205", []),
    ("ben", "AK90000304", [KIJUBI]),  # the audiobook CD, not the book
    ("lea", "AK90000104", [TUCHOLSKY]),
    ("ben", "AK90000401", [KIJUBI]),  # a Magazin copy there: Find offers the free order
]
# Reading (docs/READERS.md): (reader, title, author, isbn no., read on)
READ = [
    ("anna", "Der Nordwind : Roman", "Lena Morgenroth", 24, f"{TODAY.year - 1}-11"),
    ("anna", "Gemüse aus dem Balkongarten", "Marta Kornfeld", 22, ""),
    ("ben", f"{SERIES}. - 3. Die Flaschenpost", "Clara Sonnberg", 13, str(TODAY.year)),
]
RETURNED = [  # went back from a card, nobody said who read it yet: (card, title, author, isbn no.)
    ("anna", "Die Spur im Schnee : Kriminalroman", "Jonas Feldhaus", 21),
    ("lea", "Hallo, kleiner Fuchs", "Hanna Blum", 23),
]
# fmt: on


def _record(item_id: str) -> tuple:
    return next(r for r in CATALOGUE if r[0] == item_id)


RENEWED: dict[str, int] = {}  # barcode -> renewals done in this demo run


class DemoClient:
    """Stands in for VoebbClient: answers from the tables above, never opens a socket.
    Charges the shared Throttle like the real flows so the status page looks plausible."""

    def __init__(self, throttle: Throttle, account: str = "") -> None:
        self.throttle = throttle
        self.name = account

    def _loans(self) -> tuple[Loan, ...]:
        return tuple(self._loan(i, row) for i, row in enumerate(LOANS.get(self.name, [])))

    def _loan(self, i: int, row: tuple) -> Loan:
        title, author, branch, media, shelf, due, renewals, _isbn = row
        barcode = (
            f"3{int(hashlib.sha256(f'{self.name}{i}'.encode()).hexdigest(), 16) % 10**10:010d}"
        )
        done = RENEWED.get(barcode, 0)
        return Loan(
            title=title,
            due_date=days(due + 28 * done),
            library=branch,
            author=author,
            media_type=media,
            shelf_mark=shelf,
            barcode=barcode,
            renewals=renewals + done,
            renewal_blocked=renewals + done >= 2,
        )

    async def account(self) -> Account:
        self.throttle.charge(9)
        loans = self._loans()
        return Account(summary=replace(SUMMARIES[self.name], loans=len(loans)), loans=loans)

    async def search_scopes(self) -> list[str]:
        """The search box's library dropdown ("At my libraries" searches per branch)."""
        return list(SCOPES)

    def _hits(self, query, formats, scope) -> list[SearchResult]:
        """The catalogue rows matching the query words, only the chosen formats and, with
        a scope, only records with a copy there (availability then refers to it)."""
        words = [w for w in query.casefold().replace(".", " ").split() if len(w) > 2]
        media_wanted = {f.value for f in formats or []}
        hits = []
        for item_id, title, author, year, media, isbn_no, copies in CATALOGUE:
            if media_wanted and media not in media_wanted:
                continue
            here = [c for c in copies if not scope or in_scope(c[0], scope)]
            if not here:
                continue
            text = f"{title} {author}".casefold()
            score = sum(w in text for w in words)
            if words and score >= max(1, (len(words) + 1) // 2):
                available = any(c[2] for c in here)
                hits.append((score, item_id, title, author, year, media, isbn_no, available))
        hits.sort(key=lambda h: -h[0])
        return [
            SearchResult(
                position=i + 1,
                title=title,
                item_id=item_id,
                author=author,
                year=year,
                media_type="Band" if media == "Buch" else media,
                availability="Verfügbar" if available else "Entliehen",
                available=available,
                isbn=isbn13(isbn_no),
                url=f"https://voebb.example.org/item/{item_id}",
            )
            for i, (_s, item_id, title, author, year, media, isbn_no, available) in enumerate(hits)
        ]

    async def search(self, query, formats=None, limit=20, *, scope=""):
        self.throttle.charge(3 + 2 * bool(formats))
        return self._hits(query, formats, scope)[:limit]

    async def search_counted(self, query, formats=None, limit=20, *, scope="", max_pages=1):
        """search() plus the hit count, as the games scan reads it (one result page here)."""
        self.throttle.charge(3 + 2 * bool(formats))
        hits = self._hits(query, formats, scope)
        return hits[:limit], len(hits)

    async def get_item(self, item_id: str) -> ItemDetail:
        self.throttle.charge(2)
        _id, title, author, year, media, isbn_no, copies = _record(item_id)
        return ItemDetail(
            item_id=item_id,
            title=title,
            author=author,
            year=year,
            media_type=media,
            isbn=isbn13(isbn_no),
            url=f"https://voebb.example.org/item/{item_id}",
            copies=tuple(
                Copy(
                    branch=branch,
                    shelf_mark=shelf,
                    available=free,
                    status="verfügbar" if free else f"entliehen bis {days(due):%d.%m.%Y}",
                    due_date=None if free else days(due),
                    location=where[0] if where else "Freihand",
                    order_info="4 Wochen - Vormerkung möglich",
                )
                for branch, shelf, free, due, *where in copies
            ),
        )

    async def reservations(self):
        raise NotSupportedYet("reading reservations is not implemented yet (ROADMAP M4)")

    async def order(self, item_id, pickup_branch, *, confirm=False):
        """Like VÖBB's order form: the preview offers the pickup places, the final step
        reports the order as placed. Nothing leaves the demo (start it with --allow-order)."""
        self.throttle.charge(13 if confirm else 9)
        _id, title, *_rest = _record(item_id)
        return OrderPreview(
            item_id,
            title,
            pickup_branch,
            pickup_options=(AGB, KIJUBI, WASSERTURM),
            placed=confirm,
            message="Ihre Bestellung wurde ausgeführt." if confirm else "",
        )

    async def renew(self, barcodes=None, *, check_only=False):
        """Like VÖBB: loans renewed twice already are refused, the others get 4 more weeks."""
        self.throttle.charge(2 if check_only else 4)
        out = []
        for loan in self._loans():
            if barcodes is not None and loan.barcode not in barcodes:
                continue
            ok = not loan.renewal_blocked
            if ok and not check_only:
                RENEWED[loan.barcode] = RENEWED.get(loan.barcode, 0) + 1
            out.append(
                RenewResult(
                    barcode=loan.barcode,
                    title=loan.title,
                    due_date=loan.due_date + timedelta(days=28) if ok else loan.due_date,
                    success=ok,
                    message="" if ok else "Maximale Anzahl der Verlängerungen erreicht",
                    checked_only=check_only,
                )
            )
        return out

    async def logout_if_idle(self, max_idle=None) -> bool:
        return False

    async def aclose(self) -> None:
        pass


# ------------------------------------------------------------------ metadata + covers

# fmt: off
BOOKS = [
    BookInfo(
        title=title,
        authors=("Clara Sonnberg",),
        isbn=isbn13(10 + n),
        isbns=(isbn13(10 + n),),
        year=2024,
        publisher="Beispiel Verlag",
        language="ger",
        series=SERIES,
        series_number=str(n),
        subjects=("Kinderbuch", "Detektivgeschichte"),
        description="Vier Freunde, eine Insel und ein Leuchtturm voller Geheimnisse.",
    )
    for n, title in enumerate(SERIES_TITLES, 1)
] + [
    BookInfo(
        title=title,
        authors=(author,),
        isbn=isbn13(n),
        isbns=(isbn13(n),),
        year=year,
        publisher="Beispiel Verlag",
        language="ger",
        subjects=subjects,
        description=description,
    )
    for title, author, n, year, subjects, description in [
        ("Die Spur im Schnee", "Jonas Feldhaus", 21, 2025, ("Kriminalroman",),
         "Kommissarin Brandt ermittelt im verschneiten Uckermark-Dorf."),
        ("Stille Wasser", "Jonas Feldhaus", 2, 2023, ("Kriminalroman",),
         "Ein Toter im Landwehrkanal - und niemand will ihn gekannt haben."),
        ("Der Nordwind", "Lena Morgenroth", 24, 2021, ("Roman", "Familie"),
         "Drei Schwestern, ein Haus an der Ostsee und ein langer Winter."),
        ("Das Haus am Kanal", "Lena Morgenroth", 1, 2024, ("Roman",),
         "Ein Sommer in Kreuzberg verändert eine Freundschaft für immer."),
        ("Gemüse aus dem Balkongarten", "Marta Kornfeld", 22, 2024, ("Garten",),
         "Tomaten, Bohnen und Kräuter auf zwei Quadratmetern."),
        ("Hallo, kleiner Fuchs", "Hanna Blum", 23, 2022, ("Bilderbuch",),
         "Ein Pappbilderbuch zum Mitzählen."),
        ("Das Leuchten der Ostsee", "Lena Morgenroth", 25, 2026, ("Roman",),
         "Der neue Roman - erscheint im Frühjahr."),
    ]
]
# fmt: on


class DemoProvider:
    """Metadata provider without network (stands in for DNB / Open Library)."""

    name = "demo"

    async def by_isbn(self, isbn):
        return next((b for b in BOOKS if isbn in b.isbns), None)

    async def search(self, **criteria):
        words = " ".join(str(v) for k, v in criteria.items() if v and k != "limit")
        words = [w for w in words.casefold().replace(".", " ").split() if len(w) > 2]
        found = []
        for book in BOOKS:
            text = f"{book.title} {book.series} {' '.join(book.authors)} {' '.join(book.subjects)}"
            if words and any(w in text.casefold() for w in words):
                found.append(book)
        return found[: int(criteria.get("limit") or 20)]

    async def aclose(self):
        pass


PALETTE = [  # (background, motif)
    ((47, 91, 211), (250, 204, 84)),
    ((200, 72, 60), (253, 236, 200)),
    ((32, 128, 108), (240, 230, 140)),
    ((120, 72, 160), (255, 190, 120)),
    ((24, 40, 72), (120, 200, 230)),
    ((230, 150, 40), (40, 50, 80)),
    ((70, 150, 200), (255, 255, 255)),
    ((150, 110, 70), (250, 230, 200)),
    ((236, 228, 212), (200, 72, 60)),
    ((40, 110, 70), (250, 240, 220)),
    ((220, 90, 120), (255, 230, 150)),
    ((30, 30, 36), (240, 140, 60)),
]


def _mix(a: tuple, b: tuple, t: float) -> tuple:
    t = min(1.0, max(0.0, t))
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=True))


def cover_png(seed: str, width: int = 160, height: int = 240) -> bytes:
    """An abstract book cover as a PNG: colour field, a motif (sun, hills or stripes) and
    bars where title and author would be - no text, no fonts, no network."""
    digest = hashlib.sha256(seed.encode()).digest()
    bg, accent = PALETTE[digest[0] % len(PALETTE)]
    ink = (250, 250, 250) if sum(bg) < 500 else (40, 40, 48)
    motif = digest[4] % 3
    dark = _mix(bg, (0, 0, 0), 0.28)
    cx, cy = width * (0.3 + digest[1] / 255 * 0.4), height * (0.45 + digest[2] / 255 * 0.15)
    radius = width * (0.18 + digest[3] / 255 * 0.12)
    rows = []
    for y in range(height):
        row = bytearray(b"\x00")
        for x in range(width):
            colour = dark if y > height * 0.8 else bg
            if motif == 0:  # sun, anti-aliased edge
                edge = radius - ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 + 0.5
                colour = _mix(colour, accent, edge)
            elif motif == 1 and y <= height * 0.8:  # two hills
                hill = min(abs(x - width * 0.35) * 0.9, abs(x - width * 0.75) * 1.2 + 20)
                colour = _mix(colour, accent, (y - (height * 0.42 + hill)) + 0.5)
            elif motif == 2 and height * 0.3 < y < height * 0.75 and (y // 12) % 2:  # stripes
                colour = _mix(colour, accent, 0.85)
            if 16 <= x < width - 16 and (22 <= y < 34 or (42 <= y < 50 and x < width * 0.65)):
                colour = ink
            if 16 <= x < width * 0.5 and height - 30 <= y < height - 22:
                colour = _mix(ink, dark, 0.15)
            row += bytes(colour)
        rows.append(bytes(row))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


class DemoCovers:
    """Cover source without network: a generated picture for every ISBN."""

    async def fetch(self, isbn):
        return Cover(cover_png(isbn), "image/png", "demo")

    async def aclose(self):
        pass


# ------------------------------------------------------------------ wiring


def demo_settings(data_dir: Path, port: int, allow_order: bool = False) -> Settings:
    for key in [k for k in os.environ if k.startswith("VOEBB_")]:
        del os.environ[key]  # never pick up a real card from the shell
    env = {}
    for name, person in PEOPLE.items():
        prefix = f"VOEBB_ACCOUNT_{name.upper()}_"
        env |= {
            prefix + "CARD": f"DEMO-{name.upper()}",
            prefix + "PASSWORD": "demo",
            prefix + "DISPLAY_NAME": person["display"],
            prefix + "PREFERRED_BRANCHES": person["branches"],
        }
    return Settings(
        _env_file=None,
        api_token=secrets.token_hex(32),  # /api and /mcp exist but the demo does not use them
        accounts=",".join(PEOPLE),
        account_env=env,
        data_dir=data_dir,
        poller_enabled=False,
        web_no_login=True,
        web_public_url=f"http://localhost:{port}",
        web_session_secret=secrets.token_hex(32),
        home_coords="52.5219,13.4132",  # Alexanderplatz
        preferred_branches=[WASSERTURM],
        dnb_enabled=False,
        openlibrary_enabled=False,
        covers_voebb_daily_requests=0,
        new_releases_enabled=False,
        canary_query="Feldhaus",  # "Check VÖBB pages now" on Status works on the demo data
        canary_item="AK90000101",
        allow_order=allow_order,  # demo orders are fake (DemoClient.order)
    )


def build(settings: Settings):
    throttle = Throttle(daily_budget=settings.daily_budget, state_file=settings.throttle_state_path)
    clients = {name: DemoClient(throttle, name) for name in PEOPLE}
    service = build_service(settings, clients=clients)  # type: ignore[arg-type]
    discovery = DiscoveryService(settings, service, BookLookup([DemoProvider()]))  # type: ignore[list-item]
    covers = CoverService(settings, service, discovery, DemoCovers())  # type: ignore[arg-type]
    return service, discovery, covers


async def seed(settings: Settings) -> None:
    """Fill the data directory: account caches, covers, wishes, a packed trip bag."""
    from gateway.readlog import mark_key as _mark_key
    from gateway.viewmodels import loan_key as _loan_key
    from gateway.viewmodels import trip_cache_key as _trip_cache_key

    service, _discovery, covers = build(settings)
    await service.store.open()
    try:
        accounts = await service.all_accounts()
        for name, fetched in accounts.items():
            for loan, row in zip(fetched.data.loans, LOANS[name], strict=True):
                if row[7]:
                    entry = {"isbn": isbn13(row[7]), "exact": True, "meta_at": time.time()}
                    await service.store.cache_put(f"cover:{loan.barcode}", entry, 400 * 86400)
        for person, item_id, available in WISHES:
            _id, title, author, *_rest = _record(item_id)
            branches = PEOPLE[person]["branches"].split(",")
            await service.store.wishlist_add(
                person, item_id, title=title, author=author, branches=branches
            )
            await service.store.wishlist_record_check(
                person, item_id, available=bool(available), branches=available
            )
            await service.item(item_id)  # item page cached: search shows "at your libraries"
        started = time.time()  # games index: what the background scan would have found
        for scope in sorted({g[0] for g in GAMES}):
            rows = []
            for _scope, item_id, free in (g for g in GAMES if g[0] == scope):
                _id, title, _a, year, _m, _isbn, _c = _record(item_id)
                name, _, _platform = title.rpartition(" [")
                rows.append(
                    {
                        "item_id": item_id,
                        "title": name,
                        "platform": "switch",
                        "year": year,
                        "ean": "",
                        "available": free,
                        "availability": "Verfügbar" if free else "Entliehen",
                    }
                )
                await service.item(item_id)  # sections and shelf marks on the games page
            await service.store.game_scan_started(scope, started)
            await service.store.games_upsert(scope, rows, started)
            await service.store.game_scan_finished(scope, hits=len(rows), complete=True)
        await service.store.author_follow("anna", "Lena Morgenroth")
        await service.store.author_follow("ben", "Clara Sonnberg")
        await _seed_reading(service, accounts)
        await service.store.event("wishlist_available", account="anna", item_id="AK90000101")
        await service.store.event("wishlist_available", account="lea", item_id="AK90000104")
        anna = accounts["anna"].data.loans
        ben = accounts["ben"].data.loans
        bag = [_loan_key(anna[0]), _loan_key(ben[0])]  # two things already packed
        await service.store.cache_put(_trip_cache_key(WASSERTURM), bag, 3 * 86400)
        # Loans: a book Lea brought back ("who read it?") and one Anna marked as read
        lea_now = [
            {"barcode": x.barcode, "title": x.title, "author": x.author, "media_type": x.media_type}
            for x in accounts["lea"].data.loans
        ]
        gone = {
            "barcode": "DEMO-RETURNED-1",
            "title": "Die kleine Hexe",
            "author": "Otfried Preußler",
        }
        await service.store.history_record("lea", [*lea_now, {**gone, "media_type": "Buch"}])
        await service.store.history_record("lea", lea_now)
        read = {"title": anna[1].title, "author": anna[1].author}
        await service.store.read_mark("anna", _mark_key(**read), **read)
        await covers.prefetch_images([loan for f in accounts.values() for loan in f.data.loans])
    finally:
        await service.store.close()


async def _seed_reading(service, accounts) -> None:
    """Read marks, returned loans waiting for "who read it?" and Mia, a reader without a
    card of her own (Household, Reading)."""
    for reader, title, author, n, read_on in READ:
        isbn = isbn13(n)
        await service.store.read_mark(reader, isbn, isbn=isbn, title=title, author=author)
        if read_on:
            await service.store.set_read_on(reader, isbn, read_on)
    for card in {r[0] for r in RETURNED}:
        now = [
            {"barcode": x.barcode, "title": x.title, "author": x.author,
             "media_type": x.media_type, "library": x.library}
            for x in accounts[card].data.loans
        ]  # fmt: skip
        gone = [
            {"title": t, "author": a, "media_type": "Buch", "library": WASSERTURM}
            for c, t, a, _n in RETURNED
            if c == card
        ]
        await service.store.history_record(card, now + gone)
        await service.store.history_record(card, now)  # the extra ones went back
        for c, t, a, n in RETURNED:
            if c == card:
                await service.store.history_link(f"{t}|{a}", isbn13(n))
    await service.load_readers()
    await service.reader_create("Mia", ["lea"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8097)
    parser.add_argument("--data-dir", type=Path, help="default: a fresh temporary directory")
    parser.add_argument(
        "--allow-order", action="store_true", help="let the order button place (fake) orders"
    )
    args = parser.parse_args()
    data_dir = args.data_dir or Path(tempfile.mkdtemp(prefix="voebb-demo-"))
    data_dir.mkdir(parents=True, exist_ok=True)
    for old in ("gateway.sqlite3", "gateway.sqlite3-wal", "gateway.sqlite3-shm", "throttle.json"):
        (data_dir / old).unlink(missing_ok=True)
    shutil.rmtree(data_dir / "covers", ignore_errors=True)
    settings = demo_settings(data_dir, args.port, args.allow_order)
    asyncio.run(seed(settings))
    service, discovery, covers = build(settings)
    app = create_app(settings, service=service, discovery=discovery, covers=covers)
    print(f"demo data in {data_dir} - open http://localhost:{args.port}/web/")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
