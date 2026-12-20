"""Touch check of the SPA's swipe rows on a phone viewport, against the demo only.

    uv run python scripts/demo.py --port 8122 &
    uv run python scripts/touch_check.py --base http://127.0.0.1:8122 --out /tmp/touch

Drives real touch input (Chrome DevTools ``Input.dispatchTouchEvent``, so the browser's own
gesture handling and ``touch-action`` apply) on the Loans and Visit rows
(frontend/src/ui/SwipeRow.tsx): swipe right puts a loan into the bag, swipe left renews,
a short swipe snaps back, a vertical drag over the rows scrolls the page. Saves a frame
in the middle of each gesture to ``--out``. Exits 1 if a check fails.

Only ever point it at the demo: it renews and packs loans. The browser may only reach the
base URL's host; every other request (map tiles, voebb.de) is aborted.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit

from playwright.sync_api import CDPSession, Locator, Page, Route, sync_playwright

PHONE = {
    "viewport": {"width": 390, "height": 844},
    "device_scale_factor": 3,
    "is_mobile": True,
    "has_touch": True,
    "locale": "en-GB",
}
WASSERTURM = "Pankow: Bibliothek am Wasserturm"
LOCAL = {"127.0.0.1", "localhost", "::1"}


class Touch:
    """One finger through CDP: start, moves every frame, end."""

    def __init__(self, page: Page, cdp: CDPSession) -> None:
        self.page, self.cdp = page, cdp

    def _send(self, kind: str, x: float | None = None, y: float | None = None) -> None:
        points = [] if x is None else [{"x": x, "y": y, "id": 1, "radiusX": 4, "radiusY": 4}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    def tap(self, x: float, y: float) -> None:
        self._send("touchStart", x, y)
        self.page.wait_for_timeout(60)
        self._send("touchEnd")

    def drag(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        *,
        steps: int = 14,
        frame: Path | None = None,
    ) -> None:
        (x0, y0), (x1, y1) = start, end
        self._send("touchStart", x0, y0)
        for i in range(1, steps + 1):
            self._send("touchMove", x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
            self.page.wait_for_timeout(16)
            if frame and i == steps:
                self.page.screenshot(path=str(frame))
        self._send("touchEnd")


def row_of(page: Page, title: str) -> Locator:
    return page.locator(".swipe", has=page.locator(".row-title", has_text=title)).first


def transform(row: Locator) -> str:
    return row.locator(".swipe-row").evaluate("el => el.style.transform")


BUSY = {"IN THE BAG", "CAN'T RENEW", "STAYS HOME", "RENEWING"}


def pick_row(page: Page, *, free: bool = True, stamp: str = "") -> tuple[str, Locator]:
    """The first loan row that is ``free`` (no stamp that changes its swipes) or has ``stamp``."""
    rows = page.locator(".swipe")
    for i in range(rows.count()):
        row = rows.nth(i)
        stamps = {s.strip().upper() for s in row.locator(".stamp").all_inner_texts()}
        if stamp and stamp.upper() not in stamps:
            continue
        if not stamp and free and stamps & BUSY:
            continue
        title = row.locator(".row-title").inner_text()
        row.scroll_into_view_if_needed()
        return title, row_of(page, title)
    raise AssertionError("no loan row on the page")


def sheet_open(page: Page) -> bool:
    return page.locator(".sheet-root:not(.closing)").count() > 0


def close_sheet(page: Page) -> None:
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)


def has_stamp(row: Locator, text: str, timeout: int = 4000) -> bool:
    try:
        row.locator(".stamp", has_text=text).first.wait_for(timeout=timeout)
        return True
    except Exception:
        return False


def check_rows(page: Page, touch: Touch, out: Path, name: str) -> list[tuple[str, bool, str]]:
    results: list[tuple[str, bool, str]] = []
    page.wait_for_selector(".swipe .row-title")
    page.wait_for_timeout(400)

    # 1. a short swipe (under 35 % of the width) snaps back and changes nothing
    title, row = pick_row(page, free=True)
    box = row.bounding_box()
    assert box
    y = box["y"] + box["height"] / 2
    touch.drag(
        (box["x"] + 80, y), (box["x"] + 80 + 70, y), steps=6, frame=out / f"{name}-short.png"
    )
    page.wait_for_timeout(500)
    ok = transform(row) in ("", "none") and not has_stamp(row, "In the bag", 800)
    results.append((f"{name}: short swipe snaps back", ok, title))

    # 2. swipe right -> into the bag
    box = row.bounding_box()
    assert box
    y = box["y"] + box["height"] / 2
    touch.drag(
        (box["x"] + 60, y), (box["x"] + box["width"] * 0.8, y), frame=out / f"{name}-right.png"
    )
    ok = has_stamp(row_of(page, title), "In the bag")
    page.screenshot(path=str(out / f"{name}-right-after.png"))
    results.append((f"{name}: swipe right puts into the bag", ok, title))
    results.append((f"{name}: the swipe opens no sheet", not sheet_open(page), title))
    if sheet_open(page):
        close_sheet(page)

    # 3. swipe left on another row -> renew (RENEWING until the batched job is done)
    title2, row2 = pick_row(page, free=True)
    box = row2.bounding_box()
    assert box
    y = box["y"] + box["height"] / 2
    touch.drag(
        (box["x"] + box["width"] - 30, y),
        (box["x"] + box["width"] * 0.2, y),
        frame=out / f"{name}-left.png",
    )
    ok = has_stamp(row_of(page, title2), "Renewing", 2500)
    page.screenshot(path=str(out / f"{name}-left-after.png"))
    results.append((f"{name}: swipe left renews", ok, title2))
    if sheet_open(page):
        close_sheet(page)

    # 3b. a refused direction ("Can't renew") rubber-bands and springs back
    if page.locator(".swipe .stamp", has_text="Can't renew").count():
        title3, row3 = pick_row(page, stamp="Can't renew")
        box = row3.bounding_box()
        assert box
        y = box["y"] + box["height"] / 2
        start = (box["x"] + box["width"] - 30, y)
        touch.drag(start, (box["x"] + 40, y), frame=out / f"{name}-refused.png")
        page.wait_for_timeout(500)
        ok = transform(row3) in ("", "none") and not has_stamp(row3, "Renewing", 800)
        results.append((f"{name}: refused swipe springs back", ok, title3))

    # 3c. from the screen's left edge (the system back swipe) nothing moves
    title4, row4 = pick_row(page)
    box = row4.bounding_box()
    assert box
    y = box["y"] + box["height"] / 2
    touch.drag((10, y), (box["width"] * 0.8, y))
    page.wait_for_timeout(400)
    ok = transform(row4) in ("", "none") and not has_stamp(row4, "In the bag", 800)
    results.append((f"{name}: edge swipe is left to the system", ok, title4))
    if sheet_open(page):
        close_sheet(page)

    # 3d. a tap still opens the loan's sheet
    box = row4.locator(".row-title").bounding_box()
    assert box
    touch.tap(box["x"] + 20, box["y"] + box["height"] / 2)
    page.wait_for_timeout(500)
    ok = sheet_open(page)
    page.screenshot(path=str(out / f"{name}-tap.png"))
    results.append((f"{name}: a tap opens the sheet", ok, title4))
    if ok:
        close_sheet(page)

    # 4. a vertical drag that starts on a row scrolls the page and moves no row
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(300)
    first = page.locator(".swipe").first
    box = first.bounding_box()
    assert box
    before = page.evaluate("window.scrollY")
    x = box["x"] + box["width"] / 2
    touch.drag((x, 700), (x + 8, 300), steps=12, frame=out / f"{name}-scroll.png")
    page.wait_for_timeout(600)
    after = page.evaluate("window.scrollY")
    moved = page.locator(".swipe-row.dragging").count() + page.locator(".swipe-track").count()
    results.append(
        (
            f"{name}: vertical drag scrolls",
            after > before + 100 and moved == 0,
            f"{before} -> {after}",
        )
    )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="http://127.0.0.1:8122")
    parser.add_argument("--out", type=Path, default=Path("touch-check"))
    args = parser.parse_args()
    base = args.base.rstrip("/")
    host = urlsplit(base).hostname or ""
    if host not in LOCAL:
        sys.exit(f"refusing {base}: run this against the local demo only")
    args.out.mkdir(parents=True, exist_ok=True)

    def local_only(route: Route) -> None:
        if urlsplit(route.request.url).hostname == host:
            route.continue_()
        else:
            route.abort()

    results: list[tuple[str, bool, str]] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(**PHONE)
        context.route("**/*", local_only)
        page = context.new_page()
        touch = Touch(page, context.new_cdp_session(page))
        page.goto(base + "/web/")  # the session cookie
        page.add_init_script("localStorage.setItem('voebb-loans-view', 'list')")
        page.goto(base + "/app/loans")
        results += check_rows(page, touch, args.out, "loans")
        page.goto(base + "/app/visit?branch=" + quote(WASSERTURM) + "&tab=return")
        results += check_rows(page, touch, args.out, "visit")
        browser.close()

    for name, ok, note in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name}  ({note})")
    return 0 if all(ok for _n, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
