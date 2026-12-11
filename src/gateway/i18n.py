"""Web app translations (English source text -> German, Slovak).

Deliberately tiny instead of gettext/Babel: the catalogs are JSON files in ``locales/``
keyed by the English text, so a missing translation falls back to English and a test
(tests/test_i18n.py) checks that every text used in the templates and web.py is translated.

* ``gettext("Hello {name}", name=…)`` - translate, then ``str.format`` the placeholders.
* ``ngettext("{n} loan", "{n} loans", n)`` - plural forms; Slovak has three
  (1 / 2-4 / 5+). Catalog value: a list of forms, keyed by the singular.
* ``translate_generated(text)`` - English text built elsewhere (service/pickup planner,
  shared with MCP and REST) is matched against patterns and translated here.

The language of a request is held in a ContextVar set by the web layer: cookie
``voebb_lang`` (language switcher) first, else the browser's Accept-Language.
"""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from functools import cache
from pathlib import Path

from markupsafe import Markup, escape

LANGUAGES = {"en": "English", "de": "Deutsch", "sk": "Slovenčina"}
DEFAULT = "en"
# close relatives that read the other language well
FALLBACKS = {"cs": "sk", "gsw": "de"}
LOCALES = Path(__file__).parent / "locales"

CURRENT: ContextVar[str] = ContextVar("voebb_lang", default=DEFAULT)


@cache
def catalog(lang: str) -> dict[str, str | list[str]]:
    if lang == DEFAULT:
        return {}
    return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


def plural_index(lang: str, n: int) -> int:
    if lang == "sk":
        return 0 if n == 1 else 1 if 2 <= n <= 4 else 2
    return 0 if n == 1 else 1


def gettext(message: str, /, **values: object) -> str:
    found = catalog(CURRENT.get()).get(message)
    text = found if isinstance(found, str) and found else message
    if any(isinstance(v, Markup) for v in values.values()):
        # HTML values (e.g. branch names with hover): escape the text, keep the markup
        return Markup(escape(text)).format(**values)
    return text.format(**values) if values else text


def ngettext(singular: str, plural: str, n: int, /, **values: object) -> str:
    lang = CURRENT.get()
    forms = catalog(lang).get(singular)
    if isinstance(forms, list) and forms:
        text = forms[min(plural_index(lang, n), len(forms) - 1)]
    else:
        text = singular if n == 1 else plural
    return text.format(n=n, **values)


def negotiate(accept_language: str) -> str:
    """Best supported language for an Accept-Language header ('de-AT,de;q=0.9,en;q=0.5')."""
    ranked: list[tuple[float, int, str]] = []
    for index, part in enumerate(accept_language.split(",")):
        tag, _, params = part.strip().partition(";")
        quality = 1.0
        if match := re.search(r"q=([^;,]*)", params):
            try:
                quality = float(match.group(1))
            except ValueError:
                quality = 0.0
        primary = tag.strip().lower().split("-")[0]
        lang = primary if primary in LANGUAGES else FALLBACKS.get(primary)
        if lang and quality > 0:
            ranked.append((-quality, index, lang))
    return min(ranked)[2] if ranked else DEFAULT


# English text produced outside the web layer -> (pattern, catalog key).
# Placeholders in the key are filled from the pattern's named groups.
GENERATED: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            r"^data as of (?P<when>\S+ \S+) \((?P<source>\w+), (?P<age>\d+) min old\)"
            r"(?:\. WARNING: (?P<warning>.*))?$",
            re.S,
        ),
        "",  # handled in translate_generated (needs a nested translation)
    ),
    (re.compile(r"^shelf mark (?P<mark>.+)$"), "shelf mark {mark}"),
    (re.compile(r"^VÖBB not checked: (?P<reason>.*)$", re.S), "VÖBB not checked: {reason}"),
    (re.compile(r"^VÖBB lookup failed: (?P<reason>.*)$", re.S), "VÖBB lookup failed: {reason}"),
    (
        re.compile(r"^when a copy comes back \(earliest due (?P<date>[\d.]+)\)$"),
        "when a copy comes back (earliest due {date})",
    ),
]


def translate_generated(text: str) -> str:
    if not text:
        return text
    for pattern, key in GENERATED:
        if not (match := pattern.match(text)):
            continue
        groups = match.groupdict()
        if not key:  # Fetched.describe()
            source = gettext(groups["source"])
            out = gettext(
                "data as of {when} ({source}, {age} min old)",
                when=groups["when"],
                source=source,
                age=groups["age"],
            )
            if groups.get("warning"):
                out += " " + gettext("Warning: {warning}", warning=groups["warning"])
            return out
        return gettext(key, **groups)
    return gettext(text)
