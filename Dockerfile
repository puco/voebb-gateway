# syntax=docker/dockerfile:1.7
# Multi-stage build with uv; CI builds amd64 (.github/workflows/ci.yml). arm64 builds work too.
ARG PYTHON_VERSION=3.14

# The React SPA (frontend/, served at /app): built here, copied into the Python package.
FROM node:24-trixie-slim AS frontend
WORKDIR /src/frontend
RUN --mount=type=cache,target=/root/.npm \
    --mount=type=bind,source=frontend/package.json,target=package.json \
    --mount=type=bind,source=frontend/package-lock.json,target=package-lock.json \
    npm ci --no-audit --no-fund
COPY frontend ./
# the SPA reuses the web app's translations (frontend/src/i18n imports them)
COPY src/gateway/locales /src/src/gateway/locales
RUN npm run build  # -> /src/src/gateway/spa

FROM ghcr.io/astral-sh/uv:python${PYTHON_VERSION}-trixie-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# dependencies first (layer cache), then the project itself
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY --from=frontend /src/src/gateway/spa ./src/gateway/spa
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable
# Slimmer venv: no bundled test suites, no debug symbols in the C extensions.
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends binutils >/dev/null \
 && find /app/.venv -depth -type d \( -name tests -o -name test \) -path "*/site-packages/*" -exec rm -rf {} + \
 && find /app/.venv -name "*.so" -exec strip --strip-unneeded {} + \
 && rm -rf /var/lib/apt/lists/*

# Same Debian release and Python as the build stage: the venv links to /usr/local/bin/python.
FROM python:${PYTHON_VERSION}-slim-trixie AS runtime
RUN useradd --system --uid 10001 --home-dir /app gateway \
 && mkdir -p /data && chown gateway /data
WORKDIR /app
# Root-owned code: the app user can write /data only, never its own code.
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    VOEBB_DATA_DIR=/data \
    VOEBB_PORT=8080
# Which build this is (/version, Status page); CI passes the commit and its time.
ARG VOEBB_BUILD_COMMIT=""
ARG VOEBB_BUILD_TIME=""
ENV VOEBB_BUILD_COMMIT=$VOEBB_BUILD_COMMIT VOEBB_BUILD_TIME=$VOEBB_BUILD_TIME
USER gateway
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request; url=f\"http://127.0.0.1:{os.environ.get('VOEBB_PORT','8080')}/healthz\"; sys.exit(0 if urllib.request.urlopen(url, timeout=4).status == 200 else 1)"]
CMD ["python", "-m", "gateway"]
