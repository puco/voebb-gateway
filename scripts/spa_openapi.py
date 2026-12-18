"""Write the SPA API's OpenAPI document to frontend/openapi.json (no network, no login).

    uv run python scripts/spa_openapi.py && npm --prefix frontend run types

The app is built with the demo's fakes (scripts/demo.py) - only the route table matters.
tests/test_spa.py fails when the checked-in file is out of date.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "frontend" / "openapi.json"


def document() -> dict:
    sys.path.insert(0, str(ROOT / "scripts"))
    from demo import build, demo_settings

    from gateway.app import create_app
    from gateway.spa_api import spa_openapi

    settings = demo_settings(Path(tempfile.mkdtemp(prefix="voebb-openapi-")), 8097)
    service, discovery, covers = build(settings)
    doc = spa_openapi(create_app(settings, service=service, discovery=discovery, covers=covers))
    doc["info"]["version"] = "spa"  # not the release: the file changes with the routes only
    return doc


def render(doc: dict) -> str:
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUT.write_text(render(document()), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
