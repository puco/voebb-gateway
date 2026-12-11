from __future__ import annotations

from datetime import date

import pytest

from voebb import ParseError
from voebb.models import Format
from voebb.parsers import (
    format_checkbox_ids,
    parse_account_summary,
    parse_item_detail,
    parse_loans,
    parse_search_results,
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

    def test_no_facets_means_no_filter(self):
        assert format_checkbox_ids(soup("search.html"), [Format.DVD]) == []


class TestPage:
    @pytest.mark.parametrize(
        ("name", "screen", "logged_in", "login_form"),
        [
            ("start.html", "Willkommen beim VÖBB", False, False),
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


def test_item_detail_not_implemented_yet():
    """Remove this test once tests/fixtures/adis/item.html exists (ROADMAP M1)."""
    with pytest.raises(ParseError, match="not implemented"):
        parse_item_detail(soup("search.html"), "AK03318824")
