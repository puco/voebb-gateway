"""Plain data returned by the library.

Dataclasses (not pydantic) on purpose: src/voebb must stay dependency-light so
it can later be reused inside a Home Assistant integration. Pydantic serializes
dataclasses fine, so the gateway can return these directly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from .throttle import today_berlin


class Format(Enum):
    """Media formats as named in the 'Medienart' dropdown / filter tree.

    Values taken from voebb-sync (MIT, s-messing) - see NOTICE. Only the common
    ones are listed; add more from the site's advanced search dropdown as needed.
    """

    BOOK = "Buch"
    E_BOOK = "E-Book"
    E_AUDIO = "E-Audio"
    CD = "CD"
    MP3 = "MP3"
    DVD = "DVD-Video"
    BLU_RAY = "Blu-ray Disc"
    BLU_RAY_4K = "Ultra HD Blu-ray"
    CONSOLE_GAME = "Konsolenspiel"
    TABLETOP_GAME = "Konventionelles Spiel"
    SHEET_MUSIC = "Noten"
    MUSICAL_INSTRUMENT = "Musikinstrument"
    DEVICE = "Gerät"
    JOURNAL_ISSUE = "Zeitschriftenheft"
    VINYL_RECORD = "Schallplatte"
    MEDIA_COMBINATION = "Medienkombination"


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One hit on a catalogue result list ('Trefferliste')."""

    position: int
    title: str
    item_id: str = ""  # e.g. "AK03318824" - stable catalogue id, usable with get_item()
    author: str = ""
    year: str = ""
    media_type: str = ""
    availability: str = ""  # raw label, e.g. "Verfügbar" / "Entliehen"
    available: bool | None = None  # None = unknown
    cover_url: str = ""
    url: str = ""  # permalink to the item page
    isbn: str = ""  # ISBN-13, taken from the cover URL (/vlb/cover/<isbn>/s) - free, no request
    ean: str = ""  # EAN-13 from the cover URL for non-books (games, DVDs); "" when none


@dataclass(frozen=True, slots=True)
class Copy:
    """One physical copy of a title at a branch."""

    branch: str
    shelf_mark: str = ""
    status: str = ""  # raw text, e.g. "verfügbar", "entliehen bis 12.01.2027"
    available: bool | None = None
    due_date: date | None = None
    location: str = ""  # e.g. "Freihand", "Magazin (OG1)"
    order_info: str = ""  # 'Bestellmöglichkeit', e.g. "4 Wochen - Vormerkung möglich"
    location_lines: tuple[str, ...] = ()  # 'Standort' as separate lines where supplied
    area: str = ""  # 'Bereich', if supplied separately
    sub_area: str = ""  # 'Unterbereich', if supplied separately

    @property
    def lent(self) -> bool:
        return self.available is False and (
            self.due_date is not None
            or any(word in self.status.casefold() for word in ("ausgeliehen", "entliehen"))
        )


@dataclass(frozen=True, slots=True)
class SeriesStatement:
    """A bibliographic series name and its printed volume designation, if any."""

    name: str
    number: str = ""


@dataclass(frozen=True, slots=True)
class ItemDetail:
    """A title's detail page ('Vollanzeige') with its copies."""

    item_id: str
    title: str
    author: str = ""
    year: str = ""
    media_type: str = ""
    isbn: str = ""
    copies: tuple[Copy, ...] = ()
    url: str = ""
    series: tuple[SeriesStatement, ...] = ()
    audience: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()  # labels as printed in "Sprache"

    @property
    def available_branches(self) -> list[str]:
        return sorted({c.branch for c in self.copies if c.available})


@dataclass(frozen=True, slots=True)
class Loan:
    """One currently borrowed item (a row of 'Meine Ausleihen')."""

    title: str
    due_date: date | None
    library: str = ""
    author: str = ""
    media_type: str = ""
    shelf_mark: str = ""
    barcode: str = ""
    renewals: int = 0
    # True when VÖBB says renewal is not possible (yet). False does NOT mean
    # renewable - only renew(check_only=True) asks the server.
    renewal_blocked: bool = False
    note: str = ""
    # value of the row's $RTable_checkbox[] input; needed to renew this row
    checkbox: str = field(default="", repr=False, compare=False)

    @property
    def days_left(self) -> int | None:
        return None if self.due_date is None else (self.due_date - today_berlin()).days


@dataclass(frozen=True, slots=True)
class AccountSummary:
    """Counters from 'Mein Konto - Übersicht'. None = could not be read."""

    loans: int | None = None
    reservations: int | None = None
    ready_for_pickup: int | None = None
    orders: int | None = None
    pickup_code: str | None = None
    card_valid_until: date | None = None


@dataclass(frozen=True, slots=True)
class Account:
    summary: AccountSummary
    loans: tuple[Loan, ...] = ()

    @property
    def next_due(self) -> date | None:
        dates = [loan.due_date for loan in self.loans if loan.due_date]
        return min(dates) if dates else None


@dataclass(frozen=True, slots=True)
class RenewResult:
    barcode: str
    title: str
    due_date: date | None
    success: bool  # renewed (or: renewable, when check_only)
    message: str = ""  # VÖBB's note for this row
    checked_only: bool = False


@dataclass(frozen=True, slots=True)
class Reservation:
    """An open reservation/order ('Vormerkung' / 'Bestellung'). Parser: ROADMAP M4."""

    title: str
    pickup_branch: str = ""
    status: str = ""  # raw text, e.g. "in Bearbeitung", "bereitgestellt bis 20.12."
    ready: bool = False
    ready_until: date | None = None
    queue_position: int | None = None
    item_id: str = ""


@dataclass(frozen=True, slots=True)
class OrderForm:
    """The 'Bestellvorgang' screen (Bestellen/Vormerken on an item page, after login).

    Live [2026-12-12]: one form per title (not per copy) with the pickup place, a
    notification choice, 'Expressbestellung' and 'Auch Lesesaalbestellung' checkboxes and
    'Weiter' / 'Zurück'. It shows no fee. Field names are the form's own ($Select, ...)."""

    title: str
    pickup_field: str  # the 'Ausgabeort' <select>
    pickup_options: tuple[
        str, ...
    ]  # its non-empty entries, e.g. "ZLB: Amerika-Gedenkbibliothek (AGB)"
    next_button: str  # name of the 'Weiter' submit
    notify_field: str = ""  # 'Benachrichtigung bei Bereitstellung' (Ja/Nein)
    express_field: str = ""  # 'Expressbestellung' checkbox - may cause transport fees
    reading_room_field: str = ""  # 'Auch Lesesaalbestellung' checkbox
    hint: str = ""  # VÖBB's explanation above the form (fees, express, transport)

    @property
    def home_delivery(self) -> bool:
        return HOME_DELIVERY in self.pickup_options


HOME_DELIVERY = "Lieferung nach Hause"


@dataclass(frozen=True, slots=True)
class OrderPreview:
    """The order as VÖBB's form offers it (dry run), or the outcome of placing it."""

    item_id: str
    title: str
    pickup_branch: str
    fee_text: str = ""  # raw, as shown by VÖBB (the form itself shows none)
    fee: float | None = None
    pickup_options: tuple[str, ...] = ()  # entries of the Ausgabeort dropdown
    placed: bool = False  # True only after the final confirmation was submitted
    message: str = ""  # VÖBB's text on the page after placing (or the form's hint)
    summary: AccountSummary | None = None  # account counters read right after placing


@dataclass(frozen=True, slots=True)
class HoursBlock:
    """One week of opening hours on the branch directory. The first block is the regular
    week; later ones are announced changes ('ab 24.12.2026 gelten Sonderöffnungszeiten',
    'ab dem 28.12.2026 gelten wieder die regulären Öffnungszeiten')."""

    heading: str = ""  # "" for the regular week
    starts: date | None = None
    ends: date | None = None
    days: tuple[str, ...] = ()  # 7 raw texts, Monday first; "" = day not listed


@dataclass(frozen=True, slots=True)
class BranchInfo:
    """One branch from 'Kontakt und Standorte' (all VÖBB branches on one page)."""

    name: str  # as the directory writes it, e.g. "Amerika-Gedenkbibliothek (AGB)"
    district: str = ""  # "Pankow", "Zentral- und Landesbibliothek, ZLB"
    address: tuple[str, ...] = ()  # lines: house name, street, postcode + city
    phone: str = ""
    email: str = ""
    notice: str = ""  # "Hinweis", e.g. a one-off closure
    hours: tuple[HoursBlock, ...] = ()
    external_return: str = ""  # "Außenrückgabe", e.g. "Keine" or a description
    features: tuple[str, ...] = ()  # "WLAN", "24-Stunden-Rückgabe", "Barrierefreier Zugang" …
    urls: tuple[str, ...] = ()
    lat: float | None = None
    lon: float | None = None
