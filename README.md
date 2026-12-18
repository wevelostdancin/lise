# Lise

**Typed memory for a scientific corpus. Nothing enters the corpus without the evidence it came from.**

[![CI](https://github.com/wevelostdancin/lise/actions/workflows/ci.yml/badge.svg)](https://github.com/wevelostdancin/lise/actions/workflows/ci.yml)
[![CodeQL](https://github.com/wevelostdancin/lise/actions/workflows/codeql.yml/badge.svg)](https://github.com/wevelostdancin/lise/actions/workflows/codeql.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

Lise stores papers, the claims read out of them, the entities they mention and
the hypotheses built on top — together with the proof. A month after a session
you can still answer *where did this come from?* and *which sentence supports
it?*, by character offset, not by memory.

The long-term goal is a **question-driven delta engine**: for a research
question, produce the map of what has been replicated, what has not (negative
results included) and where studies disagree — and lead from every statement
back to the paper, the verbatim passage and the reason for the verdict.

## Why it is different

Most literature tools cite a DOI. Lise checks a quote against the text:

- **exact offsets** — `quote_offsets` satisfy `end - start == len(quote)` on the
  stored artifact; a substituted text of the same length is rejected;
- **content-addressed artifacts** — full texts live outside the database in a
  sha256 store; the database keeps metadata and the digest;
- **deterministic citation tokens** — computed from paper, offsets and quote, so
  a hallucinated identifier cannot reach a report;
- **retraction is three-valued** — `retracted` / `clean` / `unknown`; a failing
  source yields `unknown`, never a false `clean`;
- **append-only history** — a hypothesis status change is a new version, and
  evidence edges carry `justification` and `source` (enforced by triggers);
- **licence gate** — non-commercial and unknown licences are refused unless the
  caller explicitly opts in;
- **local-first and private by default** — data and keys stay on the machine,
  there is no telemetry, and the only network calls are the model provider and
  explicit open-database requests;
- **no runtime dependencies** — Python 3.11+ standard library and SQLite only.

## Quick start (30 seconds)

Deterministic offline stand — no model key, no network:

```bash
git clone https://github.com/wevelostdancin/lise.git && cd lise
UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo
```

The command prints the loopback URL, seeds a small provenance-complete corpus
and serves the split-view workspace: waves, the delta matrix, the PRISMA log,
the wet-lab flags and the provenance drawer.

The core as a runnable tour — every quote is checked, the forged one is
refused:

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run pytest tests/test_quickstart.py -q
```

See [tests/test_quickstart.py](tests/test_quickstart.py) for the full tour
(stdlib plus `lise` only). It runs inside the normal suite, so it cannot go
stale.

## Docker

Run the web workspace without a local Python or Node install: `docker run --rm -p 127.0.0.1:8765:8765 -v lise-data:/data ghcr.io/wevelostdancin/lise:latest`. Pass the model key at run time with `-e LISE_LLM_API_KEY=...`, never into the image. See [docs/DOCKER.md](docs/DOCKER.md) for Compose, healthchecks, volumes and troubleshooting.

## Run it locally

One command prepares the data directory, the config file and, optionally, a model:

```bash
lise setup --data-dir ~/.local/share/lise --model <provider>/<model>
lise-web start          # background server on http://127.0.0.1:8765, opens the browser
lise-web status         # pid, health and the log path
lise-web stop
```

The first visit opens a three-step wizard: model and language, a starter pack
(`lise pack fetch oncology-resistance`) or your own `.pack`, then a clean
start. The Settings screen shows the same values, tests the connection and never
displays or stores the key — `~/.config/lise/config.toml` names the environment
variable, not the value.

## What is implemented today

Version 0.21.0, database schema v13. The measured baseline (tests, corpora,
benchmarks) is generated into [bench/SCORECARD.md](bench/SCORECARD.md).

- deterministic ingestion from PubMed, Europe PMC, OpenAlex, Crossref, arXiv and
  bioRxiv/medRxiv, plus bulk PMC Open Access through S3, with per-host pacing,
  allow-lists, a persistent HTTP cache and resumable bookmarks;
- JATS to canonical UTF-8 with a byte-to-character provenance map;
- papers, claims, methods, hypotheses and canonical entities with identifier
  deduplication;
- facets on every claim (`system`, `intervention`, `outcome`,
  `outcome_class`, `direction`, `study_type`, `sample_size`, and the optional
  `analysis_scope` and `timepoint`);
- a read-only contradiction matrix over one hypothesis and a corpus-wide scan
  (`lise deltas`) that names cross-paper disagreements and the axis that
  explains them (`population`, `timepoint`, `analysis_scope`,
  `co_intervention`);
- deterministic mention extraction, abbreviation lexicon, ontology grounding to
  CURIEs, FTS5 search over claims and papers;
- research questions as first-class versioned objects (schema v12) with
  cause-aware answer diffs, an immutable agent decision journal (schema v11),
  evidence roles and explained certainty (schema v13), and an append-only
  PRISMA selection log (schema v10);
- one ranked search entry for UI and eval with keyset pagination up to 200
  results, and a read-only corpus overview over `claim_index`;
- novelty against earlier claims in the same condition cluster;
- adversarial falsification and Markdown investigation reports;
- offline evaluation: citation fidelity, retraction-free rate, temporal leakage,
  facet scoring and an A/B arena;
- run memory that survives a restart: the history is read from the database, an
  old run replays its manifest and refuses to open if the digest no longer
  matches; a run can be stopped, and the tokens it already spent are kept;
- an agentic research layer (`lise-agents`): MCP tools over the corpus, an
  OpenAI-compatible tool-calling agent loop with a nonce-framed untrusted-data
  boundary and budgets, typed synthesis as a versioned question answer, and a
  transcript whose audit replay checks hashes and the answer without calling a
  model (see [the spec](docs/specs/2026-12-18-agentic-research-layer.md)).

## Platform packages

The research workbench is a small workspace around the core:

- [`packages/lise-ontology`](packages/lise-ontology) — local offline CURIE grounding;
- [`packages/lise-lake`](packages/lise-lake) — hybrid literature lake, citation graph and table/LaTeX normalizers;
- [`packages/lise-swarm`](packages/lise-swarm) — stigmergic waves, two-layer memory, PRISMA log, verdict proofs and replay;
- [`packages/lise-bio`](packages/lise-bio) — licence-gated UniProt/PDB-AlphaFold/Ensembl/ChEMBL bus and `PreWetLabAuditor`;
- [`packages/lise-web`](packages/lise-web) — FastAPI SSE server, split-view React workspace and provenance drawer;
- [`packages/lise-agents`](packages/lise-agents) — MCP server, tool-calling research agent, transcript replay and the typed synthesis layer.

## Install for development

```bash
git clone https://github.com/wevelostdancin/lise.git
cd lise
UV_CACHE_DIR="$PWD/.uv-cache" uv sync --extra dev
make check
```

The core distribution is published as `lise-core` (the PyPI name `lise` belongs
to another project); the import package and console scripts keep their `lise`
names.

The core has no runtime dependencies. The optional web package declares its
FastAPI/uvicorn/httpx dependencies in its own `pyproject.toml`; the core still
imports nothing outside the standard library.

## Checks and CI

One local gate, the same one CI runs:

```bash
make check    # full gate: ~2 minutes
make fast     # pre-commit loop: ruff, format, mypy, pytest, secrets
make fix      # explicit ruff/format autofix
```

`make check` runs `scripts/check.sh`:

1. `uv lock --check`, ruff check and format check;
2. mypy over the core and all five packages;
3. the whole pytest workspace with coverage (`fail_under = 90`, branch coverage),
   including the executable tour in `tests/test_quickstart.py`;
4. `bench/audit` and the two offline extraction gates
   (`--offline-verify`, `--replay-receipts --assert-baseline`);
5. `bandit` (SAST), `pip-audit` (dependency vulnerabilities), `detect-secrets`
   against the committed baseline, `git diff --check`;
6. the frontend: `tsc`, production build, WCAG contrast check, Playwright E2E in
   mock and real modes.

CI additionally runs `scripts/diff-cover.sh`: changed lines must be covered at
80% (`DIFF_COVER_MIN`). Locally after `make check`: `./scripts/diff-cover.sh origin/main`.
The manual mutation pilot is `./scripts/mutation.sh` (mutmut on `src/lise/bibtex.py`;
not a CI gate), see `docs/reports/2026-12-16-mutmut-bibtex-pilot.md`.

Git hooks use the same script: `.githooks/pre-commit` runs `make fast`,
`.githooks/pre-push` runs `make check`. Enable them once after cloning:

```bash
git config core.hooksPath .githooks
```

GitHub Actions ([ci.yml](.github/workflows/ci.yml)) splits the same script into
jobs: `check` (python + security, for Python 3.13), `test-matrix` (3.11 and
3.12), `frontend` (types, build, contrast, E2E with uploaded evidence) and
`package` (all wheels, smoke-installed in a clean venv). Security workflows run
on every pull request and on a schedule: [CodeQL](.github/workflows/codeql.yml),
[Dependency review](.github/workflows/dependency-review.yml) and the
[OpenSSF Scorecard](.github/workflows/scorecard.yml); Dependabot keeps
`uv.lock`, npm dependencies and Actions current. Actions are pinned by commit
SHA and every job starts from `permissions: contents: read`.

The nightly [live smoke](.github/workflows/live-smoke.yml) (`0 3 * * *` UTC,
also dispatchable) proves the real provider seam end to end: one live pass over
`golden_8` (`--live --runs 1`) writes receipts in the committed format
(`lise.extract-v2.receipt/1` and `lise.extract-v2.summary/2`), checks the
committed replay baseline offline, and uploads the receipts plus a short
summary; a failed run or a moved baseline fails the job. Forks and pull requests
skip it, and without the repository secret `LISE_LLM_API_KEY` it prints an
explicit skip and exits 0. Locally, with your own key in the environment:
`LISE_LLM_API_KEY=... uv run python -m bench.platform.live_extract_v2 --live --runs 1 --out-dir bench/platform/receipts/live-smoke`
(the key-free offline gates are already in `make check`).

For the maintainer: make `check`, `frontend` and `package` required status
checks on `main`, require the branch to be up to date, and disable force-pushes
and branch deletion. Branch protection is a repository setting, not a file.

## Command line

```bash
lise init --db research.db
lise ingest --db research.db --id doi:10.1038/nature12373 --session s1
lise ingest-pmc --db research.db --session bulk --limit 100
lise find --db research.db --query "platelet clearance" --limit 10
lise contradictions --db research.db --hypothesis H
lise deltas --db research.db --format json          # cross-paper conflicts, no hypothesis needed
lise investigate --db research.db --hypothesis H --out report.md
lise eval corpus --db research.db --session s1 --cutoff 2024-01-01
lise sources
lise pack build --domain crispr --lake lake.db --query "CRISPR screen" --limit 2000 --out crispr.pack
lise pack fetch crispr                               # release asset, sha256 checked
lise setup --data-dir ~/.local/share/lise --model provider/model
lise-web demo                                        # deterministic offline stand
lise-web serve --data-dir ~/.local/share/lise        # or --db/--artifacts explicitly
lise-web start | status | stop                       # background local service
lise-agents mcp --db research.db --artifacts artifacts/          # MCP over stdio
lise-agents run --db research.db --artifacts artifacts/ --question "..." --model provider/model
lise-agents replay --db research.db --artifacts artifacts/ --run-id agent-... --json
```

`lise deltas` is the product seam: it groups claims by arm, outcome and study
type, pairs only different papers, and returns `contradiction` or
`conditional_divergence` with the axes that explain the difference. Agreement
and scope differences are not findings and are not reported.

## Documentation

- [CONTRACT.md](CONTRACT.md) — the public surface and every invariant, versioned
  in the same commits as the code;
- [docs/plans/PLATFORM_ROADMAP.md](docs/plans/PLATFORM_ROADMAP.md) — statusboard,
  architectural rules, gates and the execution journal;
- [docs/plans/2026-12-18-pass-17-agentic-layer.md](docs/plans/2026-12-18-pass-17-agentic-layer.md)
  — the current pass: the agentic research layer; the earlier question,
  certainty and scale passes are recorded in
  [docs/plans/2026-12-06-pass-12-layers-and-trust.md](docs/plans/2026-12-06-pass-12-layers-and-trust.md);
- [bench/SCORECARD.md](bench/SCORECARD.md) — milestones and measurements;
- [bench/conflict/README.md](bench/conflict/README.md) — the open conflict corpus
  and its checker;
- [docs/USER_GUIDE.md](docs/USER_GUIDE.md) — the user workflow for 0.21.0: quick start, setup, first pack, own PDFs, the Answer tab, questions and decision journal, the agentic layer, search, export and language switch;
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — errors by symptom: port, pid, 403/409, SchemaError, keys, provider 401/429, packs, PDF import, empty answer, Docker health;
- [docs/DOCKER.md](docs/DOCKER.md) — the image, Compose, volumes and healthchecks;
- [docs/PACKS.md](docs/PACKS.md) — building, publishing and importing corpus packs;
- [CHANGELOG.md](CHANGELOG.md) — user-visible changes, Keep a Changelog format.

## Design rules

1. **Metadata in the database, bulk data in artifacts.** Payloads are capped at
   4 KiB; full texts stay on disk.
2. **One transaction.** Entity, links and audit commit together; a crash never
   leaves half-knowledge.
3. **Protocols as seams.** `LiseStore` and `CorpusStore` let a host replace the
   backend without touching callers.
4. **External text is data, not instructions.**
5. **Determinism over convenience.** Ingestion uses no model: the same bytes
   produce the same rows, digest and freshness manifest.
6. **Network only through an allow-list**, with response limits and strict
   XML/JSON parsing.
7. **Retraction is never guessed.** No successful check means `unknown`.

## Repository layout

```
src/lise/            the core package (stdlib-only; ingest/, resolve.py, cli.py, ...)
packages/            workspace packages (ontology, lake, swarm, bio, web)
tests/               offline unit suite for the core, no network
bench/               measurements, golden sets, audit, corpora and receipts
docs/                plans, reports and the archived historical spec
scripts/             check.sh — the one gate used locally and in CI
.githooks/           pre-commit (fast) and pre-push (full) hooks
```

## Contributing

Bug reports and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
Security issues: [SECURITY.md](SECURITY.md). Questions: [SUPPORT.md](SUPPORT.md).
By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Citation

If lise contributes to a publication, cite it via [CITATION.cff](CITATION.cff)
(GitHub's “Cite this repository”).

## License

Apache-2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE). Lise is an independent
project and is not part of Loom; the corpus schema and the provenance discipline
grew out of Loom's Apache-2.0 explore layer, and the code here was rewritten.
