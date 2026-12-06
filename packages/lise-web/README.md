# lise-web

One research question, one workspace: the swarm's waves and PRISMA funnel on
the left, four evidence tabs on the right, and a provenance drawer that opens
the exact quoted span of the paper behind any conclusion.

The server is a thin FastAPI read model over `lise`, `lise-swarm` and
`lise-bio`; the client never computes contradictions, offsets or evidence
levels.

## Offline demo stand

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo --host 127.0.0.1 --port 8765 \
  --workdir .lise-web-demo --no-browser
```

The stand seeds a deterministic eight-paper corpus from
`src/lise_web/demo_data/corpus.json` (local ids `demo-*`, `source: manual`,
no invented DOIs/PMIDs), runs the real `ResearchSwarm` with prepared
extractor/falsifier answers, and prints exactly:

```
LISE_WEB_READY http://127.0.0.1:8765
```

Every launch starts from a clean workdir; the reset is guarded to the resolved
`.lise-web-demo` directory under the current working directory. Only loopback
bind addresses are accepted. The built frontend in `frontend/dist` is served
as an SPA when it exists; otherwise `/` returns a small JSON hint.

## API

| route | purpose |
|---|---|
| `GET /api/health` | status, version and demo flag |
| `GET /api/demo` | question/topic/curie prefill (demo mode only, else 404) |
| `POST /api/runs` | start a run; `201 {run_id,status,plan}` |
| `GET /api/runs` | newest-first run list |
| `GET /api/runs/{id}` | summary, spend, funnel, manifest digest |
| `GET /api/runs/{id}/events` | SSE waves + done/error; `Last-Event-ID` or `?last_event_id=` |
| `GET /api/runs/{id}/matrix?evidence=all|full_text` | recomputed delta matrix with ClaimRefs and VerdictProofs |
| `GET /api/runs/{id}/contexts` | StudyContext cards with server-resolved quote offsets |
| `GET /api/runs/{id}/falsification` | the stored falsifier payload or `{available:false}` |
| `GET /api/runs/{id}/prisma` | full PRISMA selection log |
| `GET /api/runs/{id}/bio` | facts/flags, or `enabled:false` before lise-bio lands |
| `GET /api/papers/{id}/excerpt?start=&end=&pad=` | verified artifact slice with exact span |
| `GET /api/topics/{id}/bibtex` | BibTeX (`text/plain`) |
| `GET /api/topics/{id}/pack` | `.lise-pack.tar.gz` (`application/gzip`) |

Errors are always JSON `{"detail": ...}`: 404 for unknown run/paper/topic,
400 for an invalid span, 409 for a digest mismatch, 422 for invalid bodies.
CORS is limited to `http://localhost:5173` and `http://127.0.0.1:5173`.

## Bio availability

`lise_web.bio.RealBioProvider` wires the frozen `lise-bio` names
(`BioDbBus`, `DirectoryTransport`, `fixture_root`, `PreWetLabAuditor`,
`DbFact`, `WetLabRiskFlag`) behind a lazy import. If the bio package is still
a scaffold, `GET /api/runs/{id}/bio` honestly reports `enabled:false` with
empty facts and flags; it never invents values or crashes the stand.

## Gates

```bash
uv run ruff check packages/lise-web
uv run ruff format --check packages/lise-web
uv run mypy packages/lise-web/src
uv run pytest packages/lise-web/tests -q
uv run pytest tests/test_architecture_boundaries.py -q
```

The public shapes are fixed in
[the implementation contract](../../docs/notes/2026-12-06-z5-z6-implementation-contract.md)
§2.2–2.3 and the [roadmap](../../docs/plans/PLATFORM_ROADMAP.md) Заход 6.
