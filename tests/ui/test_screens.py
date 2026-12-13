"""Browser checks of the redesigned web app (Playwright, Chromium) on fake data.

    uv run playwright install chromium     # once
    uv run pytest -m ui                    # ~1 min; screenshots in .ui-screens/

Not run by default (marker `ui`, like `live`). Each main page is opened on a phone (390x844)
and a desktop (1280x820), light and dark. Checks: it renders without JS errors, the shell
fits (rail on desktop, tab bar on phones), nothing scrolls sideways, every text has a
translation-free fallback. Screenshots are saved for review, not diffed (fonts and the
paper grain make pixel baselines brittle).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui
playwright = pytest.importorskip("playwright.sync_api")

from .preview import serve  # noqa: E402

SHOTS = Path(__file__).resolve().parents[2] / ".ui-screens"
PAGES = [
    "/web/",
    "/web/?view=cards",
    "/web/trip",
    "/web/search?q=Kafka",
    "/web/item/AK1",
    "/web/discover",
    "/web/wishlist",
    "/web/games",
    "/web/games?all=1",
    "/web/reading",
    "/web/readers",
    "/web/cards",
    "/web/libraries",
    "/web/status",
    "/web/offline",
]
DEVICES = {
    "phone": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True},
    "desktop": {"viewport": {"width": 1280, "height": 820}},
}


@pytest.fixture(scope="module")
def base_url() -> Iterator[str]:
    with serve() as url:
        yield url


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def open_page(browser, base_url, device: str, scheme: str, lang: str = "en"):
    ctx = browser.new_context(
        **DEVICES[device], color_scheme=scheme, reduced_motion="reduce", locale="en-US"
    )
    ctx.add_cookies([{"name": "voebb_lang", "value": lang, "url": base_url}])
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    return ctx, page, errors


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("device", list(DEVICES))
def test_main_pages_render_and_fit(browser, base_url, device, scheme):
    SHOTS.mkdir(exist_ok=True)
    ctx, page, errors = open_page(browser, base_url, device, scheme)
    try:
        for path in PAGES:
            response = page.goto(base_url + path)
            assert response and response.status == 200, path
            page.wait_for_load_state("networkidle")
            # the shell: rail on desktop, tab bar on phones - never both
            rail, tabbar = page.locator(".rail"), page.locator(".tabbar")
            if device == "phone":
                assert tabbar.is_visible() and not rail.is_visible(), path
            else:
                assert rail.is_visible() and not tabbar.is_visible(), path
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert overflow <= 1, f"{path} scrolls sideways by {overflow}px on {device}"
            name = path.strip("/").replace("/", "_").replace("?", "-").replace("=", "") or "loans"
            page.screenshot(path=SHOTS / f"{device}-{scheme}-{name}.png", full_page=True)
        # the 404 of a cover or a missing favicon is not a page error
        real = [e for e in errors if "Failed to load resource" not in e]
        assert not real, real
    finally:
        ctx.close()


@pytest.mark.parametrize("device", list(DEVICES))
def test_error_page_offers_try_again(browser, base_url, device):
    ctx, page, _ = open_page(browser, base_url, device, "light")
    try:
        response = page.goto(base_url + "/web/who?account=nobody")
        assert response and response.status == 502
        retry = page.locator("[data-retry]")
        assert retry.is_visible() and retry.get_attribute("href") == "/web/who?account=nobody"
        assert page.locator("[data-history-back]").is_visible()
        page.screenshot(path=SHOTS / f"{device}-light-error.png", full_page=True)
    finally:
        ctx.close()


def test_read_date_is_set_inline(browser, base_url):
    ctx, page, errors = open_page(browser, base_url, "desktop", "light")
    try:
        page.goto(base_url + "/web/reading?reader=anna")
        page.wait_for_load_state("networkidle")
        row = page.locator(".rd-read .rd-row", has_text="Die Wilden Hühner")
        row.locator(".rd-when summary").click()
        row.locator("input[name=read_on]").fill("3.2024")
        page.evaluate("window.__same_page = true")
        row.locator(".rd-when button").click()
        swapped = page.locator(".rd-read .rd-row", has_text="Die Wilden Hühner")
        swapped.locator(".rd-on", has_text="read Mar 2024").wait_for()
        assert page.evaluate("window.__same_page === true")  # htmx swap, no reload
        page.wait_for_timeout(400)  # htmx's view transition of the swap (~220 ms)
        page.screenshot(path=SHOTS / "desktop-light-reading-anna.png", full_page=True)
        assert not [e for e in errors if "Failed to load resource" not in e]
    finally:
        ctx.close()


def test_slash_opens_the_palette_and_jumps(browser, base_url):
    ctx, page, _ = open_page(browser, base_url, "desktop", "light")
    try:
        page.goto(base_url + "/web/cards")
        page.keyboard.press("/")
        palette = page.locator("#palette")
        assert palette.is_visible()
        page.keyboard.type("wish")
        first = palette.locator("li a").first
        assert "/web/search?q=wish" in (first.get_attribute("href") or "")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        page.wait_for_url("**/web/wishlist")
    finally:
        ctx.close()


def test_page_transitions_are_typed_like_a_native_app(browser, base_url):
    """Main place -> main place: crossfade; into a detail page: push; back: back."""
    ctx = browser.new_context(**DEVICES["phone"])  # motion on
    page = ctx.new_page()
    try:
        page.goto(base_url + "/web/")
        page.locator('.tabbar a[href="/web/wishlist"]').click()
        page.wait_for_url("**/web/wishlist")
        page.wait_for_function("document.documentElement.dataset.vt")
        assert page.evaluate("document.documentElement.dataset.vt") == "tab"
        page.evaluate("location.href = '/web/item/AK1'")
        page.wait_for_url("**/web/item/AK1")
        page.wait_for_function("document.documentElement.dataset.vt === 'push'")
        page.go_back()
        page.wait_for_url("**/web/wishlist")
        page.wait_for_function("document.documentElement.dataset.vt === 'back'")
    finally:
        ctx.close()


def test_more_sheet_and_theme_switch_on_the_phone(browser, base_url):
    ctx, page, _ = open_page(browser, base_url, "phone", "light")
    try:
        page.goto(base_url + "/web/")
        page.locator(".tabbar [data-more]").click()
        sheet = page.locator("#more-sheet")
        assert sheet.is_visible()
        sheet.locator("[data-theme-toggle]").click()
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        page.reload()
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"  # remembered
        page.locator(".tabbar [data-more]").click()
        page.locator('#more-sheet a[href="/web/libraries"]').click()
        page.wait_for_url("**/web/libraries")
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ["de", "sk"])
def test_shell_is_translated(browser, base_url, lang):
    ctx, page, _ = open_page(browser, base_url, "desktop", "light", lang)
    try:
        page.goto(base_url + "/web/")
        assert page.locator("html").get_attribute("lang") == lang
        rail = page.locator(".rail").inner_text()
        assert "Wishlist" not in rail and "Household library" not in rail
    finally:
        ctx.close()


def test_collapsed_rail_stays_inside_its_width(browser, base_url):
    ctx, page, _ = open_page(browser, base_url, "desktop", "light")
    try:
        page.goto(base_url + "/web/wishlist")
        page.wait_for_load_state("networkidle")
        page.locator("[data-rail-toggle]").click()
        page.wait_for_function("document.querySelector('.rail').getBoundingClientRect().width < 80")
        rail = page.locator(".rail").bounding_box()
        assert rail and rail["width"] < 80
        sticking_out = page.evaluate(
            """() => { const r = document.querySelector('.rail').getBoundingClientRect();
                 return [...document.querySelectorAll('.rail *')].filter(el => {
                   const b = el.getBoundingClientRect();
                   return b.width && (b.left < r.left - 1 || b.right > r.right + 1); }).length; }"""
        )
        assert sticking_out == 0
        page.reload()  # remembered
        assert page.evaluate("document.documentElement.classList.contains('rail-min')")
    finally:
        ctx.close()
