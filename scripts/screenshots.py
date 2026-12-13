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


def save(page: Page, name: str, *, full: bool = False, max_height: int = 2000) -> None:
    """Lossy WebP (the paper grain makes PNGs ~400 KB; WebP keeps them near 100 KB)."""
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(500)  # fonts, images
    raw = page.screenshot(full_page=full)
    image = Image.open(io.BytesIO(raw)).convert("RGB")
    if image.height > max_height:
        image = image.crop((0, 0, image.width, max_height))
    path = OUT / f"{name}.webp"
    image.save(path, "WEBP", quality=80, method=6)
    print(f"{path.relative_to(OUT.parent.parent)}  {path.stat().st_size // 1024} KB")


def phone(page: Page, base: str) -> None:
    page.goto(base + "/web/?view=list&sort=due")
    save(page, "phone-loans")
    page.goto(base + WASSERTURM)
    save(page, "phone-visit")
    page.goto(base + "/web/wishlist")
    save(page, "phone-wishlist")
    page.goto(base + "/web/item/AK90000101?account=anna")
    save(page, "phone-item")
    page.goto(base + "/web/?view=cards")
    page.click(".tabbar [data-more]")
    page.wait_for_timeout(300)  # the sheet slides up
    save(page, "phone-more")


def phone_dark(page: Page, base: str) -> None:
    page.goto(base + "/web/?view=cards&sort=due")
    save(page, "phone-loans-dark")
    page.goto(base + WASSERTURM + "&tab=pickup")
    save(page, "phone-pickup-dark")


def desktop(page: Page, base: str) -> None:
    page.goto(base + "/web/?view=list&sort=due")
    save(page, "desktop-loans", full=True, max_height=1100)
    page.goto(base + "/web/?view=cards")
    save(page, "desktop-loans-cards", full=True, max_height=1100)
    page.goto(base + WASSERTURM)
    save(page, "desktop-visit", full=True, max_height=1200)
    page.goto(base + "/web/search?q=Leuchtturm")
    save(page, "desktop-search", full=True, max_height=1100)
    page.goto(base + "/web/wishlist?view=cards")
    save(page, "desktop-wishlist", full=True, max_height=1100)
    page.goto(base + SERIES)
    save(page, "desktop-series", full=True, max_height=1100)
    page.goto(base + "/web/reading")
    save(page, "desktop-reading", full=True, max_height=1100)
    page.goto(base + "/web/libraries")
    page.wait_for_timeout(2500)  # map tiles
    save(page, "desktop-libraries")
    page.goto(base + "/web/cards")
    page.keyboard.press("/")
    page.keyboard.type("wi")
    save(page, "desktop-palette")


def desktop_dark(page: Page, base: str) -> None:
    page.goto(base + "/web/status")
    save(page, "desktop-status-dark", full=True, max_height=1100)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="http://localhost:8097", help="the demo's URL")
    parser.add_argument("--lang", default="en", choices=["en", "de", "sk"])
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome(), headless=True)
        shots = ((PHONE, phone, "light"), (PHONE, phone_dark, "dark"), (DESKTOP, desktop, "light"),
                 (DESKTOP, desktop_dark, "dark"))  # fmt: skip
        for setup, shoot, scheme in shots:
            context = browser.new_context(
                **setup,
                locale="en-GB",
                timezone_id="Europe/Berlin",
                color_scheme=scheme,
                reduced_motion="reduce",  # no half-faded page transitions in the pictures
            )
            page = context.new_page()
            page.goto(f"{args.base}/web/lang/{args.lang}")
            shoot(page, args.base)
            context.close()
        browser.close()


if __name__ == "__main__":
    main()
