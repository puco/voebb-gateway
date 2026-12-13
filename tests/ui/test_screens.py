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

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.ui
playwright = pytest.importorskip("playwright.sync_api")

from . import preview  # noqa: E402
from .preview import serve  # noqa: E402

SHOTS = Path(__file__).resolve().parents[2] / ".ui-screens"
PAGES = [
    "/web/",
    "/web/?view=cards",
    "/web/trip",
    "/web/search?q=Kafka",
    "/web/search?q=Roman",
    "/web/search?q=Roman&shelf=1",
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


@pytest.fixture
def isolated_url() -> Iterator[str]:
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
            if path == "/web/offline":
                assert not rail.count() and not tabbar.count(), path
            elif device == "phone":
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
def test_search_show_more_appends_the_next_page(browser, base_url, device):
    ctx, page, errors = open_page(browser, base_url, device, "light")
    try:
        page.goto(base_url + "/web/search?q=Roman&view=list")
        rows = page.locator(".hits li.find-hit")
        assert rows.count() == 22
        page.locator(".more-row a").click()
        page.wait_for_function("document.querySelectorAll('.hits li.find-hit').length === 40")
        assert "pages=2" in page.url and "part=more" not in page.url
        assert page.locator("#hit-count").inner_text().casefold() == "40 results"
        assert page.locator(".more-row.end").is_visible()
        page.locator("#hit-23").scroll_into_view_if_needed()
        page.screenshot(path=SHOTS / f"{device}-light-search-more.png")
        assert not [e for e in errors if "Failed to load resource" not in e]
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


def test_wishlist_check_now_shows_progress_then_the_result(browser, base_url):
    """Check now on the phone; the desktop opened meanwhile joins the running job. Both show
    "Checking n of 8…" with the meter, then the result line (rows swapped in, no reload)."""
    SHOTS.mkdir(exist_ok=True)
    opened = {device: open_page(browser, base_url, device, "light") for device in DEVICES}
    try:
        for _ctx, page, _errors in opened.values():
            page.goto(base_url + "/web/wishlist")
            page.wait_for_load_state("networkidle")
        phone, desktop = opened["phone"][1], opened["desktop"][1]
        assert "never checked" in phone.locator(".wl-check").inner_text()
        phone.locator(".wl-check-form button").click()
        phone.locator('.wl-check[data-running="true"]').wait_for(timeout=5000)
        desktop.reload()  # joins the running job
        for device, (_ctx, page, _errors) in opened.items():
            page.locator('.wl-check[data-running="true"] .meter').wait_for(timeout=5000)
            assert "Checking" in page.locator(".wl-check").inner_text()
            page.screenshot(path=SHOTS / f"{device}-light-wishlist-checking.png", full_page=True)
        for device, (_ctx, page, errors) in opened.items():
            page.locator(".wl-result").wait_for(timeout=20000)
            text = page.locator(".wl-result").inner_text()
            assert "2 newly on the shelf" in text and "8 titles checked" in text  # 7 + Mario Kart
            overflow = page.evaluate(
                "document.documentElement.scrollWidth - document.documentElement.clientWidth"
            )
            assert overflow <= 1, f"wishlist scrolls sideways by {overflow}px on {device}"
            page.screenshot(path=SHOTS / f"{device}-light-wishlist-checked.png", full_page=True)
            real = [e for e in errors if "Failed to load resource" not in e]
            assert not real, real
    finally:
        for ctx, _page, _errors in opened.values():
            ctx.close()


def test_visit_return_actions_swap_in_place(browser, base_url):
    """Stays home / return it after all / empty the bag swap the Return panel (htmx), no reload."""
    ctx, page, errors = open_page(browser, base_url, "desktop", "light")
    try:
        page.goto(base_url + "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm&tab=return")
        page.wait_for_load_state("networkidle")
        page.evaluate("window.__same_page = true")
        page.locator(".pack-row:not([hidden]) button.tick.keep").first.click()
        page.locator(".keep-sheet li").first.wait_for()
        page.locator('.visit-tabs a[data-tab="find"]').click()
        assert page.locator('.tab-panel[data-tab="find"]').is_visible()
        assert not page.locator('.tab-panel[data-tab="return"]').is_visible()
        page.locator('.visit-tabs a[data-tab="return"]').click()
        page.locator(".keep-sheet li button.tick").first.click()
        page.locator(".keep-sheet").wait_for(state="detached")
        page.locator(".pack-row:not([hidden]) button.tick.bag").first.click()  # bag JS re-bound
        page.wait_for_function("document.querySelector('.bag-n').textContent === '1'")
        page.locator(".bag-bar form.clear button").click()
        page.wait_for_function("document.querySelector('.bag-n').textContent === '0'")
        assert page.evaluate("window.__same_page === true")
        assert not [e for e in errors if "Failed to load resource" not in e]
    finally:
        ctx.close()


def test_bag_move_keeps_page_steady(browser, isolated_url):
    """A shrinking list must neither resize the header snapshot nor replay its entrance."""
    ctx, page, _errors = open_page(browser, isolated_url, "desktop", "light")
    try:
        page.emulate_media(reduced_motion="no-preference")
        page.goto(isolated_url + "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm&tab=return")
        page.add_style_tag(content=".pack-row { min-height: 180px !important; }")
        page.evaluate("""async () => {
          const sections = [...document.querySelectorAll("main.main > *")];
          await Promise.all(sections.flatMap(el => el.getAnimations()).map(a => a.finished));
          const start = document.startViewTransition.bind(document);
          document.startViewTransition = options => {
            const transition = start(options);
            transition.ready.then(() => {
              window.pageLayer = getComputedStyle(document.querySelector("main")).viewTransitionName;
              const moved = document.querySelector(".bag-row:not([hidden])");
              window.rowLayer = getComputedStyle(moved).viewTransitionName;
            });
            return transition;
          };
          window.entrances = [];
          document.addEventListener("animationstart", e => {
            if (e.animationName === "rise" && e.target.matches("main.main > *"))
              entrances.push(e.target.className);
          });
        }""")
        height = page.locator("main").bounding_box()["height"]
        page.locator(".pack-row:not([hidden]) button.tick.bag").first.click()
        page.locator(".bag-bar.bump").wait_for()  # set when the view transition finishes
        page.locator(".bag-icon").evaluate(
            "el => Promise.all(el.getAnimations().map(a => a.finished))"
        )
        page.wait_for_function("document.querySelector('.bag-num').textContent === '1'")
        assert page.locator("main").bounding_box()["height"] < height
        assert page.evaluate("window.pageLayer") == "none"
        assert page.evaluate("window.rowLayer") not in (None, "none")
        assert page.evaluate("window.entrances") == []
    finally:
        ctx.close()


@pytest.mark.parametrize("device", ["desktop", "phone"])
def test_stays_home_swaps_without_replaying_the_entrance(browser, isolated_url, device):
    """'Stays home' and 'return it after all' swap the panel in place (htmx). The new panel is
    a fresh child of <main> and must not fade in like a newly loaded page (desktop); an open
    sheet's new backdrop must not fade in again either (phone)."""
    ctx, page, _errors = open_page(browser, isolated_url, device, "light")
    try:
        page.emulate_media(reduced_motion="no-preference")
        page.goto(isolated_url + "/web/trip?branch=ZLB:+Amerika-Gedenkbibliothek+(AGB)&tab=return")
        page.evaluate("""async () => {
          const sections = [...document.querySelectorAll("main.main > *")];
          await Promise.all(sections.flatMap(el => el.getAnimations()).map(a => a.finished));
          window.replays = [];
          document.addEventListener("animationstart", e => {
            if ((e.animationName === "rise" && e.target.matches("main.main > *"))
                || (e.animationName === "fade-in" && e.target.matches(".trip-scrim")))
              replays.push(e.target.className || e.target.id);
          });
        }""")
        for n in (1, 2):
            page.locator(".pack-row:not([hidden]) button.tick.keep").first.click()
            page.wait_for_function(f"document.querySelectorAll('.keep-sheet li').length === {n}")
        if device == "phone":
            page.locator('[data-sheet="keep"]').click()
            page.locator(".trip-scrim").evaluate(
                "el => Promise.all(el.getAnimations().map(a => a.finished))"
            )
            page.evaluate("window.replays = []")  # opening it by hand fades the backdrop in
        page.locator(".keep-sheet li button.tick").first.click()
        page.wait_for_function("document.querySelectorAll('.keep-sheet li').length === 1")
        page.wait_for_timeout(500)  # past the view transition and an entrance's length
        if device == "phone":
            assert page.locator(".keep-sheet").evaluate("el => el.classList.contains('open')")
        assert page.evaluate("window.replays") == []
    finally:
        ctx.close()


def test_concurrent_bag_edits_are_all_saved(browser, isolated_url):
    ctx, page, _errors = open_page(browser, isolated_url, "desktop", "light")
    try:
        page.goto(isolated_url + "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm&tab=return")
        count = page.evaluate("""
          async () => {
            const { branch, csrf } = document.querySelector(".trip-layout").dataset;
            const keys = [...new Set([...document.querySelectorAll(".pack-row")]
              .map((row) => row.dataset.key))];
            const results = await Promise.all(keys.map((key) => fetch("/web/trip/bag", {
              method: "POST",
              headers: { Accept: "application/json" },
              body: new URLSearchParams({ branch, csrf, key, put: "in" }),
            })));
            if (results.some((r) => !r.ok)) throw new Error("could not update the bag");
            return keys.length;
          }
        """)
        assert count > 1
        page.reload()
        assert page.locator(".bag-n").text_content() == str(count)
    finally:
        ctx.close()


def test_slow_first_search_waits_for_the_server(browser, monkeypatch):
    build_app = preview.build_app

    def build_slow_app(*args):
        app = build_app(*args)

        @app.middleware("http")
        async def delay_search(request, call_next):
            if request.url.path == "/web/search":
                await asyncio.sleep(4.5)
            return await call_next(request)

        return app

    monkeypatch.setattr(preview, "build_app", build_slow_app)
    with serve() as url:
        ctx, page, _errors = open_page(browser, url, "desktop", "light")
        try:
            page.goto(url + "/web/")
            page.wait_for_function("!!navigator.serviceWorker.controller")
            page.goto(url + "/web/search?q=Roman")
            assert page.title().startswith("Search")
            assert page.locator(".find-hit").count() == 22
        finally:
            ctx.close()


def test_failed_bag_replay_is_reported(browser, isolated_url):
    ctx, page, _errors = open_page(browser, isolated_url, "desktop", "light")
    try:
        page.goto(isolated_url + "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm&tab=return")
        ctx.set_offline(True)
        page.locator(".pack-row:not([hidden]) button.tick.bag").first.click()
        page.locator(".sync-chip").wait_for()
        page.route("**/web/trip/bag", lambda route: route.fulfill(status=403))
        ctx.set_offline(False)
        page.get_by_text("Some bag changes could not be saved.", exact=False).wait_for()
        assert not page.locator(".sync-chip").is_visible()
    finally:
        ctx.close()


def test_visit_bag_badge_opens_the_bag_sheet_on_phones(browser, base_url):
    """Phones: the bag lives behind the badge on top, as a bottom sheet above the tab bar."""
    ctx, page, errors = open_page(browser, base_url, "phone", "light")
    try:
        page.goto(base_url + "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm&tab=return")
        page.wait_for_load_state("networkidle")
        assert not page.locator(".bag-sheet").is_visible()
        page.locator(".pack-row:not([hidden]) button.tick.bag").first.tap()
        page.wait_for_function("document.querySelector('.bag-num').textContent === '1'")
        page.locator(".bag-badge").tap()
        sheet = page.locator(".bag-sheet.open")
        sheet.wait_for()
        page.wait_for_timeout(350)  # slides up
        box, bar = sheet.bounding_box(), page.locator(".tabbar").bounding_box()
        assert box["y"] + box["height"] <= bar["y"] + 1  # not hidden behind the tab bar
        assert page.locator(".bag-sheet .bag-row:not([hidden])").count() == 1
        page.screenshot(path=SHOTS / "phone-light-visit-bag-sheet.png")
        page.locator(".bag-sheet .sheet-close").tap()
        page.wait_for_function("!document.querySelector('.bag-sheet').classList.contains('open')")
        assert not [e for e in errors if "Failed to load resource" not in e]
    finally:
        ctx.close()


def test_loading_bar_while_the_next_page_is_on_its_way(browser, base_url):
    """The home-screen app has no browser progress bar: ours shows on a slow navigation.
    (Playwright cannot evaluate while a navigation is pending, so the page reports it.)"""
    ctx, page, _ = open_page(browser, base_url, "phone", "light")
    try:
        page.goto(base_url + "/web/")
        page.wait_for_load_state("networkidle")
        seen: list[str] = []
        page.on("console", lambda m: seen.append(m.text) if m.text.startswith("bar ") else None)
        page.evaluate("""() => navigation.addEventListener("navigate", () => setTimeout(() => {
            const bar = document.querySelector(".nav-progress");
            console.log("bar " + document.documentElement.classList.contains("is-loading")
                        + " " + getComputedStyle(bar).opacity);
        }, 400))""")
        page.locator(".tabbar a[href='/web/wishlist']").evaluate(
            "a => a.setAttribute('href', '/web/wishlist?slow=1')"  # the preview answers after 1.5 s
        )
        page.locator(".tabbar a[href='/web/wishlist?slow=1']").tap(no_wait_after=True)
        page.wait_for_url("**/web/wishlist?slow=1")
        page.wait_for_load_state("networkidle")
        assert seen == ["bar true 1"]
        assert not page.evaluate("document.documentElement.classList.contains('is-loading')")
    finally:
        ctx.close()


@pytest.mark.parametrize("device", list(DEVICES))
def test_renew_select_all(browser, base_url, device):
    ctx, page, errors = open_page(browser, base_url, device, "light")
    try:
        page.goto(base_url + "/web/")
        page.locator("form[action='/web/renew/check'] button").first.click()
        page.wait_for_url("**/web/renew**")
        all_box = page.locator(".renew-sheet .sel-all")
        boxes = page.locator(".renew-sheet input[name=barcodes]")
        n = boxes.count()
        assert n > 1 and all_box.is_visible() and all_box.is_checked()
        all_box.click()  # untick everything
        assert page.locator(".renew-sheet input[name=barcodes]:checked").count() == 0
        assert page.locator(".sel-count").inner_text() == "0"
        assert page.locator(".renew-foot button.primary").is_disabled()
        boxes.first.click()  # one back: the select-all box is half-ticked
        assert all_box.evaluate("e => e.indeterminate")
        all_box.click()
        assert page.locator(".renew-sheet input[name=barcodes]:checked").count() == n
        page.screenshot(path=SHOTS / f"{device}-light-renew.png", full_page=True)
        assert not [e for e in errors if "Failed to load resource" not in e]
    finally:
        ctx.close()


@pytest.mark.parametrize("device", list(DEVICES))
def test_loan_cards_follow_the_design(browser, base_url, device):
    """DESIGN.pen "Loans · Cards": due date on the cover, console badge, jacket without a cover;
    phones: three columns and no read tick, desktop: a round read tick."""
    ctx, page, errors = open_page(browser, base_url, device, "light")
    try:
        page.goto(base_url + "/web/?view=cards")
        cards = page.locator(".lcard")
        assert cards.count() > 3
        tops = page.evaluate(
            """[...[...document.querySelectorAll('.loan-cards')].find(g => g.children.length > 2)
                .children].slice(0, 3).map(c => Math.round(c.getBoundingClientRect().top))"""
        )
        if device == "phone":
            assert len(set(tops)) == 1  # three in a row
        assert page.locator(".lcard .lc-due").first.inner_text().count(".") == 2  # 12.12.
        assert page.locator(".lc-corner").count() >= 1 and page.locator(".lc-jacket").count() >= 1
        tick = page.locator(".lcard .lc-actions button").first
        assert tick.is_visible() == (device != "phone")
        width = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        assert width <= 0
        assert not [e for e in errors if "Failed to load resource" not in e]
    finally:
        ctx.close()


def test_bag_ticks_online_flash_no_banner(browser, isolated_url):
    """A tick on its way is not "waiting": no offline banner, no sync chip, nothing jumps.
    A failed send shows the chip and is retried on its own."""
    ctx, page, _errors = open_page(browser, isolated_url, "phone", "light")
    try:
        page.goto(isolated_url + "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm&tab=return")
        page.evaluate("""() => {
          window.__seen = [];
          const watch = (el) => new MutationObserver(() => { if (!el.hidden) __seen.push(el.className); })
            .observe(el, { attributes: true, attributeFilter: ["hidden"] });
          watch(document.getElementById("offline-banner"));
          watch(document.querySelector(".sync-chip"));
        }""")
        for _ in range(3):
            page.locator(".pack-row:not([hidden]) button.tick.bag").first.tap()
            page.wait_for_timeout(150)
        page.wait_for_function("document.querySelector('.bag-num').textContent === '3'")
        assert page.evaluate("__seen") == []
        calls = []

        def flaky(route):
            calls.append(1)
            if len(calls) == 1:
                route.fulfill(status=503)
            else:
                route.continue_()

        page.route("**/web/trip/bag", flaky)
        page.locator(".pack-row:not([hidden]) button.tick.bag").first.tap()
        page.locator(".sync-chip").wait_for()  # the send failed: now it is waiting
        page.locator(".sync-chip").wait_for(state="hidden", timeout=8000)  # retried by itself
        assert len(calls) == 2
        page.wait_for_function("document.querySelector('.bag-num').textContent === '4'")
    finally:
        ctx.close()
