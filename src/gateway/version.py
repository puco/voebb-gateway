"""Which build is running: package version + git commit + build time.

The container gets the commit and build time as build args (Dockerfile, CI); a local
checkout asks git instead. Shown at /version, in /healthz, the web footer and on Status."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime
from functools import cache
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = "https://github.com/puco/voebb-gateway"


@cache
def build_info() -> dict[str, str]:
    try:
        version = _pkg_version("voebb-gateway")
    except PackageNotFoundError:
        version = "0+unknown"
    commit = os.environ.get("VOEBB_BUILD_COMMIT", "").strip() or _git("rev-parse", "HEAD")
    built = os.environ.get("VOEBB_BUILD_TIME", "").strip()
    if not built and commit:
        built = _git("show", "-s", "--format=%cI", commit)  # local: the commit's time
    short = commit[:7]
    return {
        "version": version,
        "commit": commit,
        "short": short,
        "built": built,
        "built_text": _local(built),
        "label": f"{version} · {short}" if short else version,
        "url": f"{REPO}/commit/{commit}" if commit else REPO,
    }


def _git(*args: str) -> str:
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return ""
    try:
        out = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=2, check=True
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()


def _local(iso: str) -> str:
    """'2026-12-12T17:19:03+01:00' -> '12.12.2026 17:19' (Berlin time)."""
    try:
        when = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    if when.tzinfo:
        when = when.astimezone(ZoneInfo("Europe/Berlin"))
    return when.strftime("%d.%m.%Y %H:%M")
