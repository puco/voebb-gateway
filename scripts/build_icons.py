"""Build src/gateway/static/icons.svg: an SVG sprite with only the Lucide icons the app uses.

Usage:  uv run python scripts/build_icons.py [path/to/lucide-static/icons]

Without a path it downloads the pinned lucide-static release from the npm registry (public,
not voebb.de). Templates use an icon as <svg class="icon"><use href="/web/static/icons.svg#name"/></svg>
(see the `icon()` macro in templates/_icons.html). Add a name to ICONS and re-run to add one.
"""

from __future__ import annotations

import io
import re
import sys
import tarfile
from pathlib import Path

import httpx

LUCIDE_VERSION = "1.91.0"  # lucide-static, ISC licence
OUT = Path(__file__).resolve().parents[1] / "src/gateway/static/icons.svg"

ICONS = sorted(
    {
        # navigation / rail
        "book-open",
        "dices",
        "puzzle",
        "calendar",
        "user",
        "shield-check",
        "globe",
        "bookmark",
        "history",
        "info",
        "arrow-right",
        "corner-down-left",
        "minus",
        "log-in",
        "send",
        "monitor",
        "circle-x",
        "ban",
        "copy",
        "map-pin",
        "search",
        "sparkles",
        "heart",
        "gamepad-2",
        "users",
        "id-card",
        "building-2",
        "library",
        "library-big",
        "panel-left-close",
        "panel-left-open",
        "menu",
        "x",
        "moon",
        "sun",
        "bell",
        "wifi",
        "wifi-off",
        "log-out",
        "chevron-down",
        "chevron-right",
        "arrow-left",
        "external-link",
        # actions and states
        "refresh-cw",
        "rotate-cw",
        "check",
        "circle-check",
        "circle-alert",
        "triangle-alert",
        "calendar-clock",
        "shopping-bag",
        "house",
        "package",
        "package-check",
        "hourglass",
        "undo-2",
        "loader-circle",
        "list",
        "layout-grid",
        "arrow-down-wide-narrow",
        "plus",
        "trash-2",
        "star",
        "clock",
        "filter",
        "eye",
        "user-plus",
        "map",
        "printer",
        # media types
        "book",
        "book-check",
        "headphones",
        "disc-3",
        "tablet",
        "film",
        "music",
        "newspaper",
    }
)


def load(src: Path | None) -> dict[str, str]:
    if src:
        return {n: (src / f"{n}.svg").read_text() for n in ICONS}
    meta = (
        httpx.get(f"https://registry.npmjs.org/lucide-static/{LUCIDE_VERSION}")
        .raise_for_status()
        .json()
    )
    data = io.BytesIO(httpx.get(meta["dist"]["tarball"]).raise_for_status().content)
    out = {}
    with tarfile.open(fileobj=data) as tar:
        for name in ICONS:
            member = tar.extractfile(f"package/icons/{name}.svg")
            if member is None:
                raise SystemExit(f"unknown icon: {name}")
            out[name] = member.read().decode()
    return out


def symbol(name: str, svg: str) -> str:
    body = re.search(r"<svg[^>]*>(.*)</svg>", svg, re.S).group(1)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    body = " ".join(body.split())
    return (
        f'<symbol id="{name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</symbol>'
    )


def main() -> None:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    icons = load(src)
    sprite = (
        f"<!-- Lucide {LUCIDE_VERSION} (ISC licence, https://lucide.dev) - built by scripts/build_icons.py -->\n"
        '<svg xmlns="http://www.w3.org/2000/svg">\n'
        + "\n".join(symbol(n, icons[n]) for n in ICONS)
        + "\n</svg>\n"
    )
    OUT.write_text(sprite)
    print(f"{OUT.name}: {len(ICONS)} icons, {len(sprite) // 1024} KiB")


if __name__ == "__main__":
    main()
