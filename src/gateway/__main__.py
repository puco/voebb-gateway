"""`python -m gateway` - run the gateway with uvicorn."""

from __future__ import annotations

import logging

import uvicorn

from .app import create_app
from .config import Settings


def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # HTTPX INFO records contain request URLs with session IDs, API keys and private data.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        forwarded_allow_ips="*",  # behind cloudflared / reverse proxy on a private network
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
