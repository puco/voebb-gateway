"""Regenerate src/gateway/data/branches.json: coordinates, addresses and opening hours
of the VÖBB branches.

One Overpass query to OpenStreetMap (all amenity=library in Berlin); no VÖBB requests.
Branch names come from the search-scope select of tests/fixtures/adis/start.html plus the
ZLB locations that copies show. Names are matched on their distinctive words; PINNED fixes
the cases where that picks the wrong library, SKIP lists places with no fixed address.

    uv run python scripts/branch_coords.py [saved-overpass-response.json]
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src/gateway/data/branches.json"
OVERPASS = "https://overpass-api.de/api/interpreter"
QUERY = (
    '[out:json][timeout:60];area["name"="Berlin"]["admin_level"="4"]->.b;'
    'nwr["amenity"="library"](area.b);out center tags;'
)
EXTRA = [  # shown on copies but not in the search-scope select
    "ZLB: Amerika-Gedenkbibliothek (AGB)",
    "ZLB: Berliner Stadtbibliothek (BStB)",
    "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum",
    "Lichtenberg: Bodo-Uhse-Bibliothek",
]
PINNED = {  # VÖBB name -> OSM element ("type/id") where word matching goes wrong
    "Mitte: Schiller-Bibliothek": "way/362827350",
    "Neukoelln: Gertrud-Haß-Bibliothek": "node/9347421347",
    "Tempelhof-Schoeneberg: Bibliothek Schöneberg": "way/23462698",
    "Lichtenberg: Bodo-Uhse-Bibliothek": "node/1346361343",
    "ZLB: Amerika-Gedenkbibliothek (AGB)": "way/16112544",
    "ZLB: Berliner Stadtbibliothek (BStB)": "relation/18475778",
    "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum": "node/13639555811",
    "Marzahn-Hellersdorf: Musikbibliothek (in der Mark-Twain-Bibliothek)": "",  # matched by words
}
SKIP = re.compile(
    r"Fahrbibliothek|Bücherbus|Schulbibliothek|kein Ausgabeort|Termin nach Absprache|"
    r"Außenmagazin|Adlershof"  # Adlershof: not in OSM yet
)
STOP = set(
    [
        "bibliothek",
        "stadtteilbibliothek",
        "mittelpunktbibliothek",
        "bezirkszentralbibliothek",
        "hauptbibliothek",
        "mit",
        "der",
        "die",
        "des",
        "in",
        "im",
        "am",
        "an",
        "und",
        "zlb",
        "familienbibliothek",
        "musikabteilung",
        "musikbibliothek",
        "alte",
        "alter",
    ]
)


def words(text: str) -> set[str]:
    flat = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return {w for w in re.split(r"[^a-z0-9]+", flat) if len(w) > 2 and w not in STOP}


def branch_names() -> list[str]:
    page = BeautifulSoup((ROOT / "tests/fixtures/adis/start.html").read_bytes(), "lxml")
    select = page.find("select", attrs={"name": "$Select"})
    names = [o.get_text(strip=True) for o in select.find_all("option")]
    return sorted({n for n in names if ": " in n} | set(EXTRA))


def fetch() -> dict:
    if len(sys.argv) > 1:  # Overpass is often busy: a saved response works too
        return json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    response = httpx.post(
        OVERPASS, data={"data": QUERY}, headers={"User-Agent": "voebb-gateway"}, timeout=90
    )
    response.raise_for_status()
    return response.json()


def main() -> None:
    elements = fetch()["elements"]
    by_ref = {f"{e['type']}/{e['id']}": e for e in elements}
    out, missing = {}, []
    for name in branch_names():
        if SKIP.search(name):
            continue
        element = by_ref.get(PINNED.get(name, ""))
        if element is None:
            want = words(name.partition(": ")[2])
            scored = [
                (
                    len(
                        want
                        & words(
                            " ".join(
                                e["tags"].get(k, "") for k in ("name", "official_name", "alt_name")
                            )
                        )
                    ),
                    e,
                )
                for e in elements
            ]
            score, element = max(scored, key=lambda s: s[0])
            if score < len(want):
                missing.append(name)
                continue
        tags = element["tags"]
        point = element.get("center") or element
        out[name] = {
            "lat": round(point["lat"], 5),
            "lon": round(point["lon"], 5),
            "address": f"{tags.get('addr:street', '')} {tags.get('addr:housenumber', '')}".strip(),
            "hours": tags.get("opening_hours", ""),  # OSM syntax; when the doors are open
            "staffed": tags.get("opening_hours:staffed", ""),  # service desk, if tagged
            "hours_checked": tags.get("check_date:opening_hours", ""),
        }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(out)} branches -> {OUT.relative_to(ROOT)}")
    if missing:
        print("not matched:", *missing, sep="\n  ", file=sys.stderr)


if __name__ == "__main__":
    main()
