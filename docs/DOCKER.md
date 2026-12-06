# Docker

The image runs the real server over a corpus in `/data`: a built React UI,
FastAPI on port 8765 and a health endpoint. No Python, Node or model key is
required on the host.

For the whole user workflow see [USER_GUIDE.md](USER_GUIDE.md); symptom-by-symptom
diagnostics are in [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## 30-second start

```bash
docker run --rm --name lise \
  --publish 127.0.0.1:8765:8765 \
  --volume lise-data:/data \
  --env LISE_LLM_API_KEY="${LISE_LLM_API_KEY:-}" \
  ghcr.io/wevelostdancin/lise:latest
```

The image tag appears after the first release; until then build locally with
`docker build -t lise:local .` and use `lise:local` below. Open
<http://127.0.0.1:8765/>. The model key is optional at startup: without
it the workspace loads, but `/api/health?deep=1` reports `model_key: missing`.
Pin a version tag instead of `latest` when you need a reproducible image.

With Compose (same port, named volume, automatic restart):

```bash
export LISE_LLM_API_KEY=...   # optional; never put the key in a file in the image
docker compose up -d
docker compose ps             # health: healthy
docker compose down           # the named volume is kept
```

## Data and configuration

- `/data` is the only writable, persistent path. The image creates it owned by
  uid/gid 10001 and runs as that non-root user. Use the named volume
  (`lise-data`) rather than a host bind mount unless you also chown the host
  directory to 10001.
- `LISE_LLM_API_KEY` is passed at run time (or via Compose from the host
  environment). It is never an `ARG`/`ENV` in the image, never logged and
  never stored in the corpus. If your provider needs another variable name,
  point the server at it with `--api-key-env`; only the variable name is
  stored, never its value.
- `LISE_FRONTEND_DIST=/app/frontend` is set inside the image so the server
  serves the built SPA.

## Healthcheck

The image and Compose both check `GET http://127.0.0.1:8765/api/health` every
10 seconds with Python's `urllib` (slim images have no `curl`). Plain liveness
returns 200; `?deep=1` adds database, artifact, frontend and model checks.

```bash
docker inspect --format '{{.State.Health.Status}}' lise
curl 'http://127.0.0.1:8765/api/health?deep=1'
```

## Image size and build

The build is multi-stage and every base image is pinned by digest:
`node:22-alpine` runs `npm ci && npm run build`, a `python:3.13-slim` builder
runs `uv sync --frozen --no-dev --all-packages --no-editable` with uv `0.9.7`,
and the runtime stage copies only that self-contained `.venv` plus
`frontend/dist` into a fresh `python:3.13-slim`. No dev dependencies, bytecode,
uv cache, `node_modules`, tests, frontend sources or uv binary reach the final
layer. The result is well under the 500 MB gate enforced in CI.

A Docker daemon is not available on every machine, so the same build is run on
a GitHub runner on every pull request: [docker.yml](../.github/workflows/docker.yml)
builds the image, waits up to 60 seconds for health, checks `/api/health` and
the UI root, verifies the size, restarts the container and compares the
`corpus.db` digest across the restart to prove `/data` persisted.
Releases push the same image to GHCR from
[release.yml](../.github/workflows/release.yml). PyPI publishing is opt-in
(`LISE_PYPI_ENABLED=true`) until the first release: the distribution is
`lise-core` (the PyPI name `lise` belongs to another project); GitHub Release and GHCR do not
wait for it.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Container stays `unhealthy` | `docker logs lise`; then `curl '.../api/health?deep=1'` for the failing dependency. |
| `/` returns 404 or a build hint | The SPA is missing from the image; rebuild it so `/app/frontend/index.html` exists. |
| "permission denied" writing to `/data` | Prefer the named volume; a bind mount must be owned by uid 10001. |
| No local Docker daemon | Use the CI `docker` job; it runs the identical `docker build` and smoke checks. |
| Model calls fail | Confirm the variable named by `--api-key-env` is present in the container environment; the server never echoes it. |
| Any other symptom | [TROUBLESHOOTING.md](TROUBLESHOOTING.md) — pid, 403/409, keys, provider 401/429, packs, PDF import, empty answer. |
