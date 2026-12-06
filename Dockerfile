# syntax=docker/dockerfile:1
# Builder stages keep the SPA toolchain, uv and the uv cache out of the runtime.

FROM node:22-alpine@sha256:4e5e4d771c83a7427bf92fa7706b43a3bb0e0374ff2583319a4af2e46e05e694 AS frontend
WORKDIR /ui
COPY packages/lise-web/frontend/package.json packages/lise-web/frontend/package-lock.json ./
RUN npm ci
COPY packages/lise-web/frontend/ ./
RUN npm run build

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS python-deps
COPY --from=ghcr.io/astral-sh/uv:0.9.7@sha256:ba4857bf2a068e9bc0e64eed8563b065908a4cd6bfb66b531a9c424c8e25e142 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=0 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/
COPY packages/ ./packages/
# --no-editable copies the workspace code into .venv, so no sources, tests or
# frontend sources are needed in the runtime stage.
RUN UV_CACHE_DIR=/tmp/uv-cache uv sync --frozen --no-dev --all-packages --no-editable \
    && rm -rf /tmp/uv-cache

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LISE_FRONTEND_DIST=/app/frontend
COPY --from=python-deps /app/.venv/ /app/.venv/
COPY --from=frontend /ui/dist/ /app/frontend/

# uid/gid 10001 owns only /data; the application itself is read-only.
RUN groupadd --gid 10001 lise \
    && useradd --uid 10001 --gid lise --no-create-home --home-dir /app lise \
    && mkdir -p /data \
    && chown 10001:10001 /data

USER 10001:10001

EXPOSE 8765
VOLUME /data

# slim images have no curl; the base image always has python + urllib.
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)"]

ENTRYPOINT ["lise-web", "serve", "--data-dir", "/data", "--host", "0.0.0.0"]
