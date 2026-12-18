"""Translations: every text the web app shows exists in every catalog; switching works."""

from __future__ import annotations

import re
import string
from pathlib import Path

import pytest

from gateway import i18n
from gateway.i18n import CURRENT, catalog, gettext, negotiate, ngettext, translate_generated
from voebb import Format

ROOT = Path(i18n.__file__).parent
CALL = re.compile(r"(?<![\w.])_\(\s*(?:\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)')")
PLURAL = re.compile(r"ngettext\(\s*\"([^\"]*)\"")

# Texts that reach _() / |tx at runtime instead of as literals.
DYNAMIC = {
    *(f.name.lower().replace("_", " ") for f in Format),  # search format select
    "walk in", "hold", "order to branch", "reserve", "home delivery",  # pickup kinds
    "live", "cache", "stale",  # Fetched.source
    "data as of {when} ({source}, {age} min old)", "Warning: {warning}",
    "shelf mark {mark}", "when a copy comes back (earliest due {date})",
    "when a copy comes back", "now (while it lasts)", "held for you after VÖBB prepares it",
    "only worth it if you can't go today", "after transport between libraries (days)",
    "return it at the owning branch to avoid the return-transport fee",
    "not one of your preferred branches", "by post/courier (days)",
    "not checked (budget cap)", "not in the VÖBB catalogue yet", "VÖBB not checked: {reason}", "VÖBB lookup failed: {reason}",
}  # fmt: skip


def used_messages() -> tuple[set[str], set[str]]:
    sources = [p.read_text() for p in sorted((ROOT / "templates").glob("*.html"))]
    sources += [(ROOT / name).read_text() for name in ("web.py", "viewmodels.py", "spa_api.py")]
    singles, plurals = set(DYNAMIC), set()
    for text in sources:
        for match in CALL.finditer(text):
            raw = match.group(1) if match.group(1) is not None else match.group(2)
            singles.add(raw.replace('\\"', '"').replace("\\'", "'"))
        plurals.update(PLURAL.findall(text))
    return singles, plurals


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


@pytest.mark.parametrize("lang", ["de", "sk"])
def test_every_message_is_translated(lang):
    singles, plurals = used_messages()
    cat = catalog(lang)
    missing = sorted(m for m in singles | plurals if not cat.get(m))
    assert not missing, f"{lang}: missing translations: {missing}"


@pytest.mark.parametrize("lang", ["de", "sk"])
def test_translations_keep_placeholders_and_plural_forms(lang):
    singles, plurals = used_messages()
    cat = catalog(lang)
    for message in singles:
        assert isinstance(cat[message], str), message
        assert placeholders(cat[message]) == placeholders(message), (lang, message)
    for message in plurals:
        forms = cat[message]
        assert isinstance(forms, list) and len(forms) == (3 if lang == "sk" else 2), message
        assert all(placeholders(f) == placeholders(message) for f in forms), message


def test_no_stale_catalog_entries():
    singles, plurals = used_messages()
    for lang in ("de", "sk"):
        stale = sorted(set(catalog(lang)) - singles - plurals)
        assert not stale, f"{lang}: unused translations: {stale}"


def test_gettext_and_slovak_plurals():
    token = CURRENT.set("sk")
    try:
        assert gettext("Loans") == "Výpožičky"
        assert [ngettext("{n} loan", "{n} loans", n) for n in (1, 3, 5)] == [
            "1 výpožička",
            "3 výpožičky",
            "5 výpožičiek",
        ]
        assert gettext("not in any catalog") == "not in any catalog"  # English fallback
    finally:
        CURRENT.reset(token)
    assert ngettext("{n} loan", "{n} loans", 2) == "2 loans"


def test_generated_text_is_translated():
    token = CURRENT.set("de")
    try:
        assert (
            translate_generated("data as of 2026-12-11 14:31 (cache, 12 min old)")
            == "Stand 2026-12-11 14:31 (Zwischenspeicher, 12 Min. alt)"
        )
        assert translate_generated("shelf mark K 5 Engl") == "Signatur K 5 Engl"
        assert translate_generated("now (while it lasts)") == "jetzt (solange es da ist)"
        assert translate_generated("Verlängerung nicht möglich") == "Verlängerung nicht möglich"
    finally:
        CURRENT.reset(token)


@pytest.mark.parametrize(
    ("header", "lang"),
    [
        ("de-AT,de;q=0.9,en;q=0.5", "de"),
        ("sk-SK,sk;q=0.9", "sk"),
        ("cs-CZ,cs;q=0.9", "sk"),
        ("fr-FR,en;q=0.8,de;q=0.9", "de"),
        ("en-GB", "en"),
        ("fr-FR", "en"),
        ("", "en"),
        ("de;q=0, sk;q=abc", "en"),
    ],
)
def test_accept_language(header, lang):
    assert negotiate(header) == lang
