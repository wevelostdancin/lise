# Lise

**Typed memory for a scientific corpus. Nothing enters the corpus without the evidence it came from.**

[![CI](https://github.com/wevelostdancin/lise/actions/workflows/ci.yml/badge.svg)](https://github.com/wevelostdancin/lise/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

Lise stores papers, the claims read out of them, the entities they mention and
the hypotheses built on top — together with the proof.  A month after a session
you can still answer *where did this come from?* and *which sentence supports
it?* by byte offset, not by memory.

The long-term goal is a **question-driven delta engine**: for a research
question, produce the map of what has been replicated, what has not (negative
results included) and where studies disagree — and lead from every statement
back to the paper, the verbatim passage and the reason for the verdict.

## Why it is different

Most literature tools cite a DOI.  Lise checks a quote against the text:

- **exact offsets** — `quote_offsets` satisfy `end - start == len(quote)` on the
  stored artifact; a substituted text of the same length is rejected;
- **content-addressed artifacts** — full texts live outside the database in a
  sha256 store (`FileArtifactStore`, `InMemoryArtifactStore`); the database keeps
  metadata and the digest;
- **deterministic citation tokens** — computed from paper, offsets and quote, so
  a hallucinated identifier cannot reach a report;
- **retraction is three-valued** — `retracted` / `clean` / `unknown`; a failing
  source yields `unknown`, never a false `clean`;
- **append-only history** — a hypothesis status change is a new version, and
  evidence edges carry `justification` and `source` (enforced by triggers);
- **licence gate** — non-commercial and unknown licences are refused unless the
  caller explicitly opts in;
- **no runtime dependencies** — Python 3.11+ standard library and SQLite only.

## Status

Version 0.18.0, database schema v8.  The measured baseline (tests, corpora,
benchmarks) is generated into [bench/SCORECARD.md](bench/SCORECARD.md);
`uv run pytest tests/ -q` prints the current test count.  The mature part is the
bottom of the stack: deterministic ingestion (L0) and the provenance store (L1).
The claim graph, contradiction matrix, offline evaluation and the platform
packages are implemented; the external live model gate (Contour B) is not run
in CI and is not implied by the offline evidence.

What is implemented today:

- deterministic ingestion from PubMed, Europe PMC, OpenAlex, Crossref, arXiv and
  bioRxiv/medRxiv, plus bulk PMC Open Access through S3, with per-host pacing,
  allow-lists, a persistent HTTP cache and resumable bookmarks;
- JATS to canonical UTF-8 with a byte-to-character provenance map;
- papers, claims, methods, hypotheses and canonical entities with identifier
  deduplication;
- facets on every claim (`system`, `intervention`, `outcome`,
  `outcome_class`, `direction`, `study_type`, `sample_size`, and the
  optional `analysis_scope` and `timepoint`);
- a read-only contradiction matrix over one hypothesis and a corpus-wide scan
  (`lise deltas`) that names cross-paper disagreements and the axis that
  explains them (`population`, `timepoint`, `analysis_scope`,
  `co_intervention`);
- deterministic mention extraction, abbreviation lexicon, ontology grounding to
  CURIEs, FTS5 search over claims and papers;
- novelty against earlier claims in the same condition cluster;
- adversarial falsification and Markdown investigation reports;
- offline evaluation: citation fidelity, retraction-free rate, temporal leakage,
  facet scoring and an A/B arena.

## Platform packages

The research workbench is a small workspace around the core:

- [`packages/lise-ontology`](packages/lise-ontology) — local offline CURIE grounding;
- [`packages/lise-lake`](packages/lise-lake) — hybrid literature lake, citation graph and table/LaTeX normalizers;
- [`packages/lise-swarm`](packages/lise-swarm) — stigmergic waves, two-layer memory, PRISMA log, verdict proofs and replay;
- [`packages/lise-bio`](packages/lise-bio) — licence-gated UniProt/PDB-AlphaFold/Ensembl/ChEMBL bus and `PreWetLabAuditor`;
- [`packages/lise-web`](packages/lise-web) — FastAPI SSE server, split-view React workspace and provenance drawer.

One command runs the deterministic offline stand (no model key, no network):

```bash
UV_CACHE_DIR="$PWD/.uv-cache" uv run lise-web demo
```

## Install

```bash
git clone https://github.com/wevelostdancin/lise.git
cd lise
uv sync --extra dev
uv run pytest tests/ -q
```

The core has no runtime dependencies.  The optional web package declares its
FastAPI/uvicorn/httpx dependencies in its own `pyproject.toml`; the core still
imports nothing outside the standard library.

## Quick start

```python
import tempfile
from pathlib import Path

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError
from lise.service import add_evidence, attach_claim, attach_paper, citecheck, create_hypothesis

TEXT = "ROCK inhibition raised phagocytosis in RPE cells. The effect was dose dependent."
QUOTE = TEXT[:35]

with tempfile.TemporaryDirectory(prefix="lise-") as tmp:
    artifacts = FileArtifactStore(Path(tmp) / "artifacts")
    with SqliteKernel(Path(tmp) / "research.db") as store:
        paper_id = attach_paper(
            store,
            Paper("ROCK inhibition in the retinal pigment epithelium", ("Doe J",), 2026,
                  doi="10.1000/rock"),
            session_id="s1", artifact_store=artifacts, artifact_text=TEXT,
        )
        claim = Claim("ROCK inhibition raises phagocytosis", paper_id, "p.3:fig2",
                      QUOTE, (0, len(QUOTE)))
        claim_id = attach_claim(store, claim, session_id="s1", artifact_store=artifacts)

        try:  # same length, different text: rejected, not stored
            attach_claim(store, Claim(claim.text, paper_id, "p.3:fig2",
                                      "ROCK inhibition RAISED phagocytosis", (0, len(QUOTE))),
                         session_id="s1", artifact_store=artifacts)
        except ValidationError:
            pass

        hypothesis = create_hypothesis(store, "ROCK inhibition helps RPE", session_id="s1")
        add_evidence(store, hypothesis, claim_id, relation="supports", session_id="s1",
                     justification="ROCK inhibition raised phagocytosis")
        print(citecheck(store, hypothesis, artifact_store=artifacts).as_dict())
```

The full scenario, with an assertion at every step, lives in
`tests/test_service.py` and `tests/test_provenance.py`.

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
```

`lise deltas` is the product seam: it groups claims by arm, outcome and study
type, pairs only different papers, and returns `contradiction` or
`conditional_divergence` with the axes that explain the difference.  Agreement
and scope differences are not findings and are not reported.

## Documentation

- [CONTRACT.md](CONTRACT.md) — the public surface and every invariant, versioned
  in the same commits as the code;
- [docs/plans/PLAN.md](docs/plans/PLAN.md) — living plan, measured state and the
  increment queue;
- [bench/SCORECARD.md](bench/SCORECARD.md) — milestones and measurements;
- [bench/conflict/README.md](bench/conflict/README.md) — the open conflict corpus
  and its checker.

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
src/lise/            the package (ingest/, resolve.py, novelty.py, cli.py, ...)
tests/               offline unit suite, no network
bench/               measurements, golden sets, audit and the conflict corpus
docs/                plans and reports written with each increment
examples/            the historical specification
```

## Contributing

Bug reports and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
Security issues: [SECURITY.md](SECURITY.md).  By participating you agree to the
[Code of Conduct](CODE_OF_CONDUCT.md).

## License

Apache-2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).  Lise is an independent
project and is not part of Loom; the corpus schema and the provenance discipline
grew out of Loom's Apache-2.0 explore layer, and the code here was rewritten.
