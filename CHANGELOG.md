# Changelog

All notable changes to this project are documented here.  The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- structural hypothesis candidates (`lise.hypotheses`): three deterministic
  lenses (cross-paper disagreements, empty facet cells, replicated no-effect
  results) with transparent ranking components, limitations carried on every
  candidate, and idempotent materialization into open hypotheses; CLI
  `lise hypotheses [--create]`;

## [0.21.0] - 2026-12-18

### Added

- research questions as first-class versioned objects (database schema v12):
  idempotent creation from normalized text, domain and topic; append-only answer
  versions with corpus and configuration snapshots; and a diff that names
  separate causes (`new_papers`, `removed_papers`, `corpus_changes`,
  `config_changes`, `added_tokens`, `removed_tokens`, `answer_changed`); CLI
  `lise question` and read-only `/api/questions` endpoints;
- immutable agent decision journal (database schema v11): each decision stores
  a required reason, call and response digests, model metadata, cache flag and
  token counts; `lise decisions`, `GET /api/runs/{id}/decisions`, and the
  `lise.swarm/2` manifest pins `decisions_sha256`; audit replay verifies the
  recorded chain without calling a model;
- evidence roles `refines` and `context` plus explained certainty (`high`,
  `moderate`, `low`, `very_low` with required reasons) on evidence edges
  (database schema v13); verdicts and hypothesis statuses do not depend on
  certainty, and reports show the level and reasons;
- append-only, versioned PRISMA selection log owned by the kernel (schema v10);
- one ranked search entry for UI and eval: AND then OR with corpus synonyms,
  deterministic `bm25, id` order, a keyset `cursor` bound to the query and the
  corpus write epoch, and `limit` up to 200; `GET /api/overview` read model
  over `claim_index`;
- agentic research layer (`packages/lise-agents`): a stdio MCP server and client over the lise corpus, an OpenAI-compatible tool-calling `ResearchAgent` with budgets, a nonce-framed untrusted-data boundary and a code-owned prompt tail, a typed synthesis stored as an append-only question answer version, and a transcript/manifest whose audit replay (`verify_run`/`replay_run`) verifies hashes, tool call pairs and the stored answer without calling a model; see [docs/specs/2026-12-18-agentic-research-layer.md](docs/specs/2026-12-18-agentic-research-layer.md);
- `lise.llm` tool-calling transport: `ToolCall`, `ChatRequest`, `ChatResponse`, `chat_digest` and `OpenAiCompatibleClient.complete_chat` on the same POST/retry/cache/offline path as extraction calls.

### Changed

- the open repository gate now checks `CONTRACT.md` version and schema drift,
  covers the workspace packages with coverage and bandit, enforces migration
  continuity, runs mypy strict across the core and all packages, and checks
  changed-line coverage in CI; property tests cover BibTeX and token F1, and the
  manual mutmut pilot on `src/lise/bibtex.py` is documented (not a CI gate);
- the PRISMA view shows the latest version of each per-paper selection decision
  and the append-only swarm decision journal is pinned in the manifest;

### Fixed

- question identity, corpus snapshots and evidence guards no longer accept
  ambiguity or stale state;
- the decision journal rejects UPDATE, DELETE and INSERT OR REPLACE, and the
  legacy v9 selection log is rebuilt without dropping rows or disabling foreign
  keys;
- search cursors are invalidated when the corpus changes instead of silently
  returning a truncated page, and the synonym gate and web search mock stay in
  step with the ranked search;

## [0.20.1] - 2026-12-06

### Fixed

- the release job is idempotent (it uploads assets when the GitHub release
already exists) and the starter packs are mirrored into every release, so
`lise pack fetch` keeps resolving from `releases/latest/download`;

## [0.20.0] - 2026-12-06

### Added

- user documentation for the 0.20.0 surface: [docs/USER_GUIDE.md](docs/USER_GUIDE.md) and [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), linked from the README, Docker and packs docs;
- claim feedback (database schema v9): an append-only `claim_feedback` table,
  `record_feedback`/`list_feedback`, `POST /api/claims/{id}/feedback` and
  `GET /api/runs/{id}/feedback`, and a merkle-covered `feedback.jsonl` member
  in format-3 packs (legacy format-2 packs stay readable);
- a Docker image, Compose stand and healthcheck (`Dockerfile`, `.dockerignore`, `docker-compose.yml`), a `docker` CI job with image/UI smoke and restart-persistence checks, an `uvx` wheel smoke, and PyPI/GHCR release automation; see [docs/DOCKER.md](docs/DOCKER.md);
- PyPI publication is opt-in (`LISE_PYPI_ENABLED=true`) until the first release: the distribution is `lise-core` because the PyPI name `lise` belongs to another project; GitHub Release and GHCR stay independent of it;
- a local config at `~/.config/lise/config.toml` (0600, atomic write), `lise setup`
  (data directory, config, one cheap model call, optional pack import) and
  `lise-web serve --data-dir DIR`; the settings/setup API (`GET/PUT /api/settings`,
  `POST /api/settings/test`, `GET /api/setup/status`, `POST /api/setup/import`)
  is loopback-only and the model key stays write-only;
- the Settings screen and the first-run wizard in the web workspace: model and
  language, a connection test, pack import and a clean start on an empty data
  directory;
- `lise pack build|fetch`: deterministic corpus packs built from a local lake
  under a strict licence gate (explicit CC markers only, negations vetoed), and
  release assets verified by sha256; three starter recipes (oncology resistance,
  CRISPR, ageing and metabolism) and [docs/PACKS.md](docs/PACKS.md);
- `lise-web start|stop|status`: the local service in the background, with a
  verified pid file, a lock against double starts, a log in the data directory
  and a health check before it claims success; `stop` and `status` also trust
  the pid the server reports on `/api/health`, so they work where `ps` is
  unavailable;
- `lise.packs`: deterministic `.lise-pack.tar.gz` exchange of a checked corpus
  (canonical JSONL, Merkle root over the members, open-licence artifacts only)
  with transactional, quote-verifying, idempotent import and the
  `lise pack export|import|verify` commands;
- `packages/lise-swarm`: stigmergic research engine (Tier0 memory split,
  parallel abstract/full-text waves, section Zoom-In, PRISMA selection log,
  VerdictProof, deterministic replay) with a single-writer committer;
- `packages/lise-ontology`: offline CURIE grounding over a compact local
  `ontology.db` built from JSON/TSV/OBO dumps, with entity-type and organism
  hints, article-local abbreviations, and ambiguity reported instead of guessed;
- a `uv workspace` (`packages/*`) and an AST test that fails on any import
  crossing the core/package boundary;
- `packages/lise-lake`: a local literature lake (SQLite) with streaming
  OpenAlex/PubMed/PMC/arXiv snapshot loaders, BM25, a sign-quantized dense
  index over pre-computed embeddings, one-hop co-citation snowballing and
  RRF(k=60) fusion, retracted works diverted into `excluded_retracted`;
- deterministic `OffsetMap` normalizers for JATS tables, arXiv LaTeX and
  external GROBID/Docling output, with a 100k-works benchmark under budget;
- `analysis_scope` and `timepoint` facets, optional and backward compatible;
- the extraction prompt names the closed `analysis_scope` vocabulary and the free
  `timepoint` text, so a model no longer invents a value the seam rejects;
- `conditional_divergence(axes)` verdict: a disagreement explained by
  `population`, `timepoint`, `analysis_scope` or `co_intervention`;
- corpus-wide `corpus_conflicts` and the `lise deltas` command, so a conflict
  no longer needs a hypothesis to be found;
- `symptom_severity` / `treatment_response` and `insulin_sensitivity` /
  `insulin_resistance` / `insulin_level` outcome classes, with the old classes
  kept as legacy axes;
- novelty clusters keyed by entity sets, and mention extraction that also reads
  facets;
- an open conflict corpus with a derived gold set and a checker
  (`bench/conflict/`), and an offline rebuild of its measurement corpus from the
  checked-in extraction artifacts;
- a curated condition vocabulary (`lise.vocabulary`, `lise seed-conditions`) for
  comparators (`standard diet`, `vehicle`, `placebo`) and diet forms, attached
  through the ordinary entity seam;
- `lise.matching.match_form`: plural-aware matching of names and facet values,
  separate from their exact identity;
- `lise.matching.NameIndex`: one trie per corpus, shared by mention extraction,
  the contradiction resolver and the novelty keys;
- `packages/lise-bio`: a licence-gated, digest-verified bus over frozen
  UniProt/PDB-AlphaFold/Ensembl/ChEMBL records (`DbFact`, four adapters,
  `MappingTransport`), plus the deterministic `PreWetLabAuditor` for
  cross-species site/domain divergence, off-target activity at the working
  dose, localization reachability and structure confidence;
- `packages/lise-web`: FastAPI REST/SSE read model over the corpus, swarm and
  bio bus, with strict artifact excerpts, a run registry with replayable
  events, an offline deterministic demo stand and a React+TS split-view
  workbench whose provenance drawer highlights the exact server-provided span;
- an offline one-command demo stand (`lise-web demo`) with a deterministic
  corpus, in-process extractor/falsifier and real bio fixtures, requiring no
  model key and no network;
- honest extraction: flat facet keys are normalised before validation, accepted
  claims are counted separately from refused arms (`claims_rejected`,
  `arms_refused`, `normalized_facets`, `flat_shape_claims`,
  `dropped_response_keys`), committed live receipts replay offline, and a
  fresh database grows `EntityNode`/`mentions` rows from matched facets;
- run memory in the web server: history hydrates from `corpus_runs`, an old run
  replays its manifest lazily and refuses to open when the digest no longer
  matches, a run can be stopped (`DELETE /api/runs/{id}`) with the spent tokens
  kept, run-scoped BibTeX/pack export works without a topic, `zoom_status`
  reports a failed follow-up zoom instead of showing a stale matrix, and a live
  `usage` frame streams prompt/completion/call counts while a run works
  (no prices, no ETA);
- one local gate (`make check`, `scripts/check.sh`) that CI calls directly,
  with `bandit`, `pip-audit` and `detect-secrets` in the gate, CodeQL,
  dependency review, OpenSSF Scorecard, Dependabot and SHA-pinned Actions;
- `tests/test_quickstart.py`: the runnable tour of the provenance core, linked
  from the README and executed by the suite, so it cannot go stale.

- `lise ingest-pdf` and `lise ingest-bibtex`: the researcher's own PDFs go
  through GROBID or Docling and a BibTeX library becomes papers, with a licence
  required before any request, a 50 MiB limit and a per-file report; the same two
  paths are exposed as loopback-only `POST /api/import/pdf` and
  `/api/import/bibtex`;
- the deterministic answer: `GET /api/runs/{id}/answer` (markdown, citations with
  offsets, counts, coverage, no model call), `answer.md`, `GET /api/search` over
  the FTS5 tables, resumable SSE via `?since=`, and the Answer tab, corpus search
  and a background-completion badge in the workspace;
- three real starter corpus packs published as the `packs-v1` release
  (oncology resistance 210 papers, CRISPR 240, ageing and metabolism 259; open
  licences only, no invented claims) with sha256 sums in [docs/PACKS.md](docs/PACKS.md);

### Changed

- distribution renamed to `lise-core` because the PyPI name `lise` is taken;
  imports stay `lise`;
- a verdict no longer depends on the evidence edge's relation: only the claims'
  facets decide;
- a different system is the `population` axis, not a scope difference;
- co-intervention is compared by the residual tokens of the two arms;
- facet values and corpus names are matched under `match_form`, so "ketogenic
  diets" and "ketogenic diet" are one condition and cluster keys stop
  fragmenting one condition into several;
- `corpus_conflicts` and `contradiction_matrix` precompute a claim's facet
  matches once per claim instead of rescanning the name index for every pair.
- `lise investigate` renders conditional divergences in its Markdown report;
- the run registry serves everything a run produced through one verified path:
  summary, matrix, contexts, PRISMA, falsification, bio and exports answer 409
  for a manifest that cannot be verified, and the history never lists it as
  completed;
- error codes on the wire are specific (`missing_key`, `rate_limited`,
  `upstream_timeout`, `empty_pool`, `cancelled`, `manifest_mismatch`, ...)
  with a human hint; the raw exception text stays in the server log.

### Fixed

- effects are computed with the resolved outcome class;
- `no_effect` opposes a direction on axis classes instead of agreeing with it;
- `mixed` and `unclear` directions no longer produce agreement;
- a claim without an intervention no longer joins a phantom novelty cluster;
- `split_condition` keeps Unicode indices (`Weiß vs chow`);
- a nested name is not glued into a longer token (`il-6` does not match inside
  `il-6b`), and the boundary rule is covered by tests;
- the split-manifest digest excludes gitignored regenerable `*.prompt.md`
  files, so the conflict corpus rebuilds from a clean clone;
- an SSE client that reconnects after the terminal frame still receives
  `done`, and the provenance drawer closes on Escape even if focus left the
  dialog;
- an unavailable falsification stores a fixed code and hint instead of the raw
  exception text, and cannot leak a parser message to a client;
- a cancelled or failed run keeps its swarm run id from the first event, so its
  pack exports the claims it already wrote instead of an empty lineage;
- a finished run whose follow-up zoom is stopped keeps its completed status and
  reports `zoom_status="cancelled"` instead of a silent success;
- assertions that guarded ingestion invariants became explicit `ValidationError`
  raises, so optimised bytecode cannot skip them.

## [0.18.0] - 2026-11-29

### Added

- FTS5 lexical index over claims and papers, abbreviation lexicon, ontology
  grounding to CURIEs, canonical-entity contradiction matrix;
- JATS ingestion with an offset map, licence gate and three-valued retraction;
- facet extraction seam, deterministic mentions, novelty and falsification;
- offline evaluation: citation fidelity, retraction-free rate, temporal leakage,
  facet scoring, A/B arena.

## [0.17.0] and earlier

See the git history: the package grew from the provenance store outwards, one
increment and one measurement at a time.
