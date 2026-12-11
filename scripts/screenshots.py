"""Screenshots of the demo web app for README and docs (docs/screenshots/).

    uv run python scripts/demo.py &                     # made-up household, no network
    uv run --no-project --with playwright --with pillow python scripts/screenshots.py

Only ever point this at the demo (scripts/demo.py) - never at a gateway with real cards:
the pictures end up in the repository. Uses an installed Chrome/Chromium (headless);
set CHROME=/path/to/chrome if it is not found. The Libraries map needs OpenStreetMap tiles
(network); everything else is served by the demo.
"""

from __future__ import annotations

import argparse
import io
import os
import shutil
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"
WASSERTURM = "/web/trip?branch=Pankow:+Bibliothek+am+Wasserturm"
SERIES = "/web/series?name=Die+Leuchtturm-Detektive&check=true"

PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 1, "is_mobile": True,
         "has_touch": True}  # fmt: skip
DESKTOP = {"viewport": {"width": 1280, "height": 860}, "device_scale_factor": 1}


def chrome() -> str | None:
    for name in (os.environ.get("CHROME", ""), "google-chrome-beta", "google-chrome", "chromium"):
        if name and (path := shutil.which(name) or (Path(name).exists() and name)):
            return str(path)
    return None


def save(
    page: Page, name: str, *, full: bool = False, max_height: int = 2000, colors: int = 256
) -> None:
    """PNG with an adaptive 256-colour palette (UI screenshots stay well under 300 KB)."""
    page.wait_for_timeout(400)  # fonts, images, view transitions
    raw = page.screenshot(full_page=full)
    image = Image.open(io.BytesIO(raw)).convert("RGB")
    if image.height > max_height:
        image = image.crop((0, 0, image.width, max_height))
    image = image.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    path = OUT / f"{name}.png"
    image.save(path, optimize=True)
    print(f"{path.relative_to(OUT.parent.parent)}  {path.stat().st_size // 1024} KB")


def phone(page: Page, base: str) -> None:
    page.goto(base + "/web/?view=cards&sort=due")
    save(page, "phone-loans")
    page.click("button.filter-open")
    save(page, "phone-loans-filter")
    page.keyboard.press("Escape")
    page.goto(base + WASSERTURM)
    save(page, "phone-trip")
    page.goto(base + "/web/pickup")
    page.evaluate("document.querySelectorAll('section')[1].scrollIntoView()")
    page.evaluate("window.scrollBy(0, -8)")
    save(page, "phone-in-the-library")
    page.goto(base + "/web/item/AK90000101?account=anna")
    save(page, "phone-item")
    page.goto(base + "/web/?view=cards")
    page.click("details.more summary")
    save(page, "phone-more")


def desktop(page: Page, base: str) -> None:
    page.goto(base + "/web/?view=list&sort=due")
    save(page, "desktop-loans", full=True, max_height=1100)
    page.goto(base + "/web/?view=cards")
    save(page, "desktop-loans-cards", full=True, max_height=1100)
    page.goto(base + WASSERTURM)
    save(page, "desktop-trip", full=True, max_height=1300)
    page.goto(base + "/web/pickup")
    save(page, "desktop-in-the-library", full=True, max_height=1100)
    page.goto(base + SERIES)
    save(page, "desktop-series", full=True, max_height=1100)
    page.goto(base + "/web/libraries?view=list")
    save(page, "desktop-libraries")
    page.goto(base + "/web/libraries?view=map")
    page.wait_for_timeout(2500)  # map tiles
    save(page, "desktop-libraries-map", max_height=720, colors=64)
    page.goto(base + "/web/status")
    save(page, "desktop-status", full=True, max_height=1100)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="http://localhost:8097", help="the demo's URL")
    parser.add_argument("--lang", default="en", choices=["en", "de", "sk"])
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome(), headless=True)
        for setup, shoot in ((PHONE, phone), (DESKTOP, desktop)):
            context = browser.new_context(**setup, locale="en-GB", timezone_id="Europe/Berlin")
            page = context.new_page()
            page.goto(f"{args.base}/web/lang/{args.lang}")
            shoot(page, args.base)
            context.close()
        browser.close()


if __name__ == "__main__":
    main()
