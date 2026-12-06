# syntax=docker/dockerfile:1
# Stage 1 builds the SPA; stage 2 is a slim Python runtime with no build tools.

FROM node:22-alpine AS frontend
WORKDIR /ui
COPY packages/lise-web/frontend/package.json packages/lise-web/frontend/package-lock.json ./
RUN npm ci
COPY packages/lise-web/frontend/ ./
RUN npm run build

FROM python:3.13-slim AS runtime

# Pinned uv binary; no Python keys, no build toolchain in the final layer.
COPY --from=ghcr.io/astral-sh/uv:0.9.7 /uv /uvx /bin/

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=0 \
    UV_LINK_MODE=copy \
    LISE_FRONTEND_DIST=/app/frontend

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/
COPY packages/ ./packages/

# All workspace members (including lise-web) are installed; dev deps are not.
RUN UV_CACHE_DIR=/tmp/uv-cache uv sync --frozen --no-dev --all-packages \
    && rm -rf /tmp/uv-cache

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
