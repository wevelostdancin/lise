# lise web frontend

Vite + React + TypeScript client for the lise research workbench. No UI
framework, router, state library or fetch wrapper; React, TypeScript, plain CSS.

## Run locally

```bash
npm ci
VITE_USE_MOCKS=1 npm run dev        # works before the backend exists
VITE_API_TARGET=http://127.0.0.1:8765 npm run dev   # against a real demo stand
```

`VITE_USE_MOCKS=1` is a development/build-time flag only. Vite turns it into a
constant and Rollup removes the dynamic import of `src/mocks/demo.ts`, so a
production build contains no mock corpus (`grep -R 'Nutlin\|demo-nutlin'
dist/assets` finds nothing). Fixtures are shaped exactly like the API contract
(verdicts `contradiction`/`conditional_divergence`, `claim.quote_offsets`,
`ProofRef` with axes/chain, `PaperRef.is_retracted`). The UI copy is Russian.

## Gates

```bash
npx tsc --noEmit
npm run contrast          # WCAG pairs >= 4.5:1 and minimum font-size 12px
npm run build
! grep -R 'Nutlin\|demo-nutlin' dist/assets   # no mock corpus in production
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
