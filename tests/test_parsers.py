from __future__ import annotations

from datetime import date

import pytest
from bs4 import BeautifulSoup

from voebb import ParseError
from voebb.models import Format
from voebb.parsers import (
    _availability,
    format_checkbox_ids,
    game_kind,
    next_page_control,
    parse_account_summary,
    parse_hit_count,
    parse_item_detail,
    parse_loans,
    parse_scope_options,
    parse_search_results,
    split_platform,
)
from voebb.session import Page

from .conftest import APP_URL, html, soup


class TestLoans:
    def test_parses_all_rows_sorted_by_due_date(self):
        loans = parse_loans(soup("loans.html"))
        assert len(loans) == 5
        assert [loan.due_date for loan in loans] == sorted(loan.due_date for loan in loans)
        first = loans[0]
        assert first.due_date == date(2026, 10, 14)
        assert first.barcode == "00000000011"
        assert first.shelf_mark == "Mus 400 VIOL"
        assert first.media_type == "Musikinstrument"
        assert first.library.startswith("Mitte")
        assert first.checkbox == "CheckCell"  # needed for renewing this row

    def test_title_author_split_and_sort_marks_removed(self):
        loans = {loan.barcode: loan for loan in parse_loans(soup("loans.html"))}
        book = loans["00000000013"]
        assert book.title == "Der lange Wintertag : sieben kleine Mäuse im Schnee"
        assert book.author.startswith("Erika Beispiel")
        assert "¬" not in book.title

    def test_renewal_state(self):
        loans = {loan.barcode: loan for loan in parse_loans(soup("renew_check.html"))}
        assert loans["00000000011"].renewal_blocked is False
        blocked = loans["00000000013"]
        assert blocked.renewal_blocked is True
        assert blocked.renewals == 1

    @pytest.mark.parametrize("name", ["loans_empty.html", "loans_blank_row.html"])
    def test_empty_account_variants(self, name):
        assert parse_loans(soup(name)) == []

    def test_unrecognisable_page_raises(self):
        with pytest.raises(ParseError):
            parse_loans(soup("start.html"))


class TestAccountSummary:
    def test_with_loans(self):
        summary = parse_account_summary(soup("account_with_loans.html"))
        assert summary.loans == 5
        assert summary.reservations == 0
        assert summary.ready_for_pickup == 0
        assert summary.pickup_code == "12 Mu"
        assert summary.card_valid_until == date(2027, 12, 31)

    def test_without_loans(self):
        assert parse_account_summary(soup("account_no_loans.html")).loans == 0


class TestSearch:
    def test_results(self):
        results = parse_search_results(soup("search.html"))
        assert results, "expected hits"
        first = results[0]
        assert first.position == 1
        assert first.item_id == "AK03318824"
        assert first.title == "Franz Kafka, Die Verwandlung"
        assert first.year == "2002"
        assert first.available is True
        assert first.cover_url.endswith("/s")
        assert "SAK03318824" in first.url

    def test_unknown_availability_label_is_none(self):
        labels = {r.availability: r.available for r in parse_search_results(soup("search.html"))}
        assert labels.get("siehe Vollanzeige") is None

    @pytest.mark.parametrize(
        ("label", "available"),
        [
            ("Verfügbar", True),
            ("Zurzeit nicht verfügbar", False),  # live result list, Dec 2026
            ("Ausgeliehen - Fällig am: 2.1.2027", False),  # holdings table
            ("siehe Vollanzeige", None),
        ],
    )
    def test_availability_labels(self, label, available):
        assert _availability(label) is available

    def test_no_facets_means_no_filter(self):
        assert format_checkbox_ids(soup("search.html"), [Format.DVD]) == []


class TestPage:
    @pytest.mark.parametrize(
        ("name", "screen", "logged_in", "login_form"),
        [
            ("start.html", "Willkommen beim VÖBB", False, False),
            ("item.html", "Vollanzeige", False, False),  # anonymous, has "Sitzung beenden"
            ("login.html", "Anmeldung", False, True),
            ("logged_in.html", "Willkommen beim VÖBB", True, False),
            ("account_with_loans.html", "Mein Konto - Übersicht", True, False),
            ("loans.html", "Mein Konto - Ausleihen", True, False),
        ],
    )
    def test_page_state(self, name, screen, logged_in, login_form):
        page = Page(APP_URL, html(name))
        assert page.screen_name == screen
        assert page.is_logged_in is logged_in
        assert page.has_login_form is login_form

    def test_form_state_rotating_fields(self):
        form = Page(APP_URL, html("start.html")).form()
        assert form is not None
        assert form.action.endswith("/_testsessiontoken0000000000000000/app")
        for name in ("identity", "requestCount", "selected", "keyCode"):
            assert name in form.fields
        assert form.fields["scriptEnabled"] == "true"
        assert "$Autosuggest" in form.fields  # search box present on the start page


class TestItemDetail:
    URL = "https://www.voebb.de/aDISWeb/app/prod00?sp=SAK03318824"

    def test_bibliographic_fields(self):
        item = parse_item_detail(soup("item.html"), "AK03318824", self.URL)
        assert item.item_id == "AK03318824"
        assert item.url == self.URL
        assert item.title == "Franz Kafka, Die Verwandlung"
        assert item.author == "Rahner, Thomas"  # role suffix "[Verfasser/in]" stripped
        assert item.year == "2002"
        assert item.media_type == "Band"
        assert item.isbn == "9783580633257"  # ISBN-10 on the page, same as in search results
        assert [(part.name, part.number) for part in item.series] == [
            ("Mentor-Lektüre-Durchblick", "325")
        ]
        assert item.audience == ("Erwachsene",)
        assert item.languages == ("Deutsch",)

    def test_copies_from_holdings_table(self):
        item = parse_item_detail(soup("item.html"), "AK03318824")
        lent, shelf = item.copies
        assert lent.branch == "ZLB: Amerika-Gedenkbibliothek (AGB)"
        assert lent.location == "Freihand"
        assert lent.location_lines == ("Freihand",)
        assert lent.shelf_mark == "L 242 Kaf 894"
        assert lent.order_info == "4 Wochen - Vormerkung möglich"
        assert lent.status == "Ausgeliehen - Fällig am: 15.12.2026"
        assert lent.available is False
        assert lent.due_date == date(2026, 12, 15)
        assert shelf.branch == "ZLB: Außenmagazin"
        assert shelf.available is True
        assert shelf.due_date is None
        assert item.available_branches == ["ZLB: Außenmagazin"]

    def test_verfasser_row_wins_over_illustrator(self):
        item = parse_item_detail(soup("item_lent.html"), "AK34395705")
        assert item.title == "Kafka"
        assert item.author == "Kafka, Franz"  # 'Person' holds the illustrator
        assert item.isbn == "9783737356831"  # first of ISBN-13 / ISBN-10 lines
        assert [c.due_date for c in item.copies] == [date(2027, 1, 2)]
        assert item.copies[0].location == "Freihand Berliner Lernzentrum"
        assert item.available_branches == []

    def test_optional_location_columns_follow_headers(self):
        page = soup("item_lent.html")
        table = page.find(id="resptable-1")
        head = table.select_one("thead tr")
        row = table.select_one("tbody tr")
        for label, value in [("Unterbereich", "Belletristik"), ("Bereich", "1. Obergeschoss")]:
            th, td = page.new_tag("th"), page.new_tag("td")
            th.string, td.string = label, value
            head.insert(0, th)
            row.insert(0, td)
        location = row.find(string="Freihand Berliner Lernzentrum").parent
        location.clear()
        location.append("Freihand")
        location.append(page.new_tag("br"))
        location.append("Berliner Lernzentrum")
        (copy,) = parse_item_detail(page, "AK34395705").copies
        assert copy.location == "Freihand Berliner Lernzentrum"
        assert copy.location_lines == ("Freihand", "Berliner Lernzentrum")
        assert (copy.area, copy.sub_area, copy.shelf_mark) == (
            "1. Obergeschoss",
            "Belletristik",
            "LZ 519 Kafka 3",
        )

    def test_other_screen_raises(self):
        with pytest.raises(ParseError, match="Titel"):
            parse_item_detail(soup("search.html"), "AK03318824")


class TestGames:
    """Scoped search 'Nintendo Switch' at one branch, Medienart = Konsolenspiel (2026-12-11)."""

    @pytest.mark.parametrize(
        ("label", "kind"),
        [
            ("Konsolenspiel", "switch"),
            ("Konventionelles Spiel", "board_game"),
            ("Brettspiel", "board_game"),
            ("Spiel", "board_game"),
            ("Hörspiel", ""),
        ],
    )
    def test_watch_game_kind_from_item(self, label, kind):
        page = soup("item_game.html")
        page.find("img", alt="Konsolenspiel")["alt"] = label
        item = parse_item_detail(page, "AK35347153")
        assert game_kind(item.media_type, item.title) == kind

    def test_result_page_with_platform_and_ean(self):
        results = parse_search_results(soup("games_switch.html"))
        assert len(results) == 22  # page size
        neva = next(r for r in results if r.item_id == "AK35347153")
        assert neva.title == "Neva : [Nintendo Switch]"
        assert neva.media_type == "Konsolenspiel"
        assert neva.available is True
        assert neva.ean == "5056635612175"
        assert neva.isbn == ""
        assert split_platform(neva.title) == ("Neva", "switch")

    def test_hit_count_and_next_page(self):
        first, second = soup("games_switch.html"), soup("games_switch_p2.html")
        assert parse_hit_count(first) == 132
        assert next_page_control(first) == "$Toolbar_3"
        assert [r.position for r in parse_search_results(second)][:2] == [23, 24]

    def test_last_page_has_no_next(self):
        page = html("games_switch.html").replace(
            'title="nächster" class="toolbar_img"', 'title="nächster" class="toolbar_img_dis"'
        )
        assert next_page_control(BeautifulSoup(page, "lxml")) is None

    def test_scope_options(self):
        scopes = parse_scope_options(soup("start.html"))
        assert scopes[:2] == ["Überall suchen", "Bibliotheksbestand"]
        assert "Pankow: Bibliothek am Wasserturm" in scopes
        assert "Bitte auswählen" not in scopes
        assert "Pankow: Bibliothek am Wasserturm" in parse_scope_options(soup("games_switch.html"))

    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            ("Pikmin 4 : [Nintendo Switch]", ("Pikmin 4", "switch")),
            ("Splatoon raiders : [Nintendo Switch 2]", ("Splatoon raiders", "switch2")),
            ("Kukoos : lost pets ; [Nintendo Switch]", ("Kukoos : lost pets", "switch")),
            (
                "Gigantosaurus : Das Spiel [Nintendo Switch]",
                ("Gigantosaurus : Das Spiel", "switch"),
            ),
            ("Neva : [PlayStation 5]", ("Neva", "ps5")),
            ("Konsolenspiele für Nintendo Switch", ("Konsolenspiele für Nintendo Switch", "")),
            ("Die Verwandlung", ("Die Verwandlung", "")),
        ],
    )
    def test_split_platform(self, title, expected):
        assert split_platform(title) == expected

    def test_switch2_on_second_page(self):
        results = parse_search_results(soup("games_switch_p2.html"))
        platforms = {r.item_id: split_platform(r.title)[1] for r in results}
        assert platforms["AK35539624"] == "switch2"

    def test_game_item_page(self):
        item = parse_item_detail(soup("item_game.html"), "AK35347153")
        assert item.title == "Neva : [Nintendo Switch]"
        assert item.media_type == "Konsolenspiel"
        assert [(part.name, part.number) for part in item.series] == [
            ("Konsolenspiele für Nintendo Switch", "")
        ]
        assert item.audience == ("Jugend", "FSK/USK ab 12", "Junge Erwachsene", "Erwachsene")
        here = [c for c in item.copies if c.branch == "Pankow: Bibliothek am Wasserturm"]
        assert here and here[0].available
        assert "4 Wochen" in here[0].order_info
        assert any("nicht bestellbar" in c.order_info for c in item.copies)


def test_branch_directory():
    from datetime import date

    from voebb.parsers import parse_branch_directory

    branches = {b.name: b for b in parse_branch_directory(soup("branch_directory.html"))}
    assert len(branches) > 80
    tower = branches["Bibliothek am Wasserturm"]
    assert tower.district == "Pankow"
    assert tower.address[-1] == "10405 Berlin"
    assert tower.lat and 52 < tower.lat < 53 and 13 < tower.lon < 14
    assert "WLAN" in tower.features and tower.external_return == "Keine"
    regular = tower.hours[0]
    assert regular.heading == "" and regular.days[0].startswith("08:00 - 22:00 Uhr")
    assert "Servicezeit 13.00 - 18.00" in regular.days[0] and regular.days[6] == "(geschlossen)"
    neruda = branches["Bezirkszentralbibliothek Pablo Neruda"]
    special, back = neruda.hours[1:3]
    assert special.starts == date(2026, 12, 21) and special.days[3] == "(geschlossen)"
    assert back.starts == date(2026, 12, 28) and "regulären" in back.heading
    assert "24-Stunden-Rückgabe" in neruda.features


class TestOrderForm:
    """'Bestellvorgang' (captured 2026-12-12 with scripts/trace.py order, anonymised)."""

    def test_reads_the_form_by_its_labels(self):
        from voebb.parsers import parse_order_form

        form = parse_order_form(soup("order_form.html"))
        assert form.title == "Franz Kafka, Die Verwandlung"
        assert form.pickup_field == "$Select" and form.next_button == "$Button"
        assert "ZLB: Amerika-Gedenkbibliothek (AGB)" in form.pickup_options
        assert "Pankow: Bibliothek am Wasserturm" in form.pickup_options
        assert "" not in form.pickup_options and form.home_delivery
        assert form.notify_field == "$Select$0"
        assert (form.express_field, form.reading_room_field) == ("$Checkbox", "$Checkbox$0")
        assert form.hint.startswith("Bitte beachten Sie") and "Transport" in form.hint

    def test_other_screens_are_a_parse_error(self):
        from voebb.parsers import parse_order_form

        with pytest.raises(ParseError):
            parse_order_form(soup("item.html"))

    def test_outcome_by_wording(self):
        from voebb.parsers import order_outcome

        ok = BeautifulSoup("<main><p>Ihre Bestellung wurde ausgeführt. Danke.</p></main>", "lxml")
        assert order_outcome(ok) == (True, "Ihre Bestellung wurde ausgeführt.")
        bad = BeautifulSoup('<main><p class="fehler">Exemplar nicht bestellbar</p></main>', "lxml")
        assert order_outcome(bad) == (False, "Exemplar nicht bestellbar")
        ambiguous = BeautifulSoup("<main>Ihre Bestellung wurde nicht ausgeführt.</main>", "lxml")
        assert order_outcome(ambiguous) == (False, "")
        neither = BeautifulSoup("<main><p>Mein Konto</p></main>", "lxml")
        assert order_outcome(neither) == (False, "")
