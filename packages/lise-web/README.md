# lise-web

One research question, one workspace: the swarm's waves and PRISMA funnel on
the left, four evidence tabs on the right, and a provenance drawer that opens
the exact quoted span of the paper behind any conclusion.

The server is a thin FastAPI read model over `lise`, `lise-swarm` and
`lise-bio`; the client never computes contradictions, offsets or evidence
levels. The offline demo stand needs no model key:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo
```

The interface is fixed in [CONTRACT.md](../../CONTRACT.md) and
[PLATFORM_ROADMAP.md](../../docs/plans/PLATFORM_ROADMAP.md) (Заход 6).
