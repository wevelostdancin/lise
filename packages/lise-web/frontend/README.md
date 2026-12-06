# lise web frontend

Vite + React + TypeScript client for the lise research workbench. No UI
framework, router, state library or fetch wrapper; React, TypeScript, plain CSS.

## Run locally

```bash
npm ci
VITE_USE_MOCKS=1 npm run dev        # works before the backend exists
VITE_API_TARGET=http://127.0.0.1:8765 npm run dev   # against a real demo stand
```

`VITE_USE_MOCKS=1` is a development/build-time flag only: the mock client is
never used in the production build. Fixtures in `src/mocks/demo.ts` are shaped
exactly like the API contract (including `claim.quote_offsets`).

## Gates

```bash
npx tsc --noEmit
npm run contrast
npm run build
LISE_E2E_MOCKS=1 npm run test:e2e   # browser golden path against page.route mocks
```

Without `LISE_E2E_MOCKS` the Playwright config starts the real demo stand
(`uv run lise-web demo --port 8791 --no-browser --reset` from the repo root) and
serves the production build; screenshots go to `e2e/artifacts/` (gitignored).

## Fonts

Instrument Sans Regular/Medium are vendored under `src/assets/fonts` with the
SIL OFL 1.1 licence. UI text prefers Switzer when installed locally and falls
back to the system sans stack; the Fontshare redistribution terms are not
bundled, so no Switzer font file is shipped here.

Design decisions: [DESIGN.md](DESIGN.md).
