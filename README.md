# Atlas

**A knowledge carrier for multi-agent literature research: nothing enters the corpus without the evidence it came from.**

Atlas is the research memory layer extracted from Loom's Explore ecosystem. It is a standalone,
dependency-light Python package that answers one question: *what do we know, and on what evidence?*

A multi-agent system may read hundreds of papers, propose dozens of hypotheses and write code to
test them. Atlas makes sure that after the session nothing is lost and nothing is invented:

- every **claim** names the paper it came from and the locator of its quote;
- every **algorithm** names the artifact and its sha256;
- every **experiment note** that carries numbers names the run or artifact that produced them;
- a hypothesis becomes **supported** or **refuted** only with evidence ids *and* the statistics
  that decided it: `test`, `n`, `effect_size`, `p_value`/`padj`, `confounders_checked`,
  `negative_control`;
- a hypothesis can be **blocked** instead: it then carries the reason a human must resolve.

## What is inside

| Layer | Module | Responsibility |
|---|---|---|
| Kernel | `atlas.kernel` | SQLite store: WAL, transactions, audit journal, append-only session facts, schema migrations |
| Entities | `atlas.models` | Typed, size-bounded corpus payloads |
| Storage | `atlas.store` | `CorpusStore` protocol + SQLite implementation with FTS5 search |
| Rules | `atlas.service` | Provenance-checked attachments and hypothesis status transitions |
| Threads | `atlas.topics` | Research topics: a durable thread over sessions and their corpus |
| Promotion | `atlas.promote` | Human-gated promotion of an algorithm into a reusable artifact, with digest verification |
| Tools | `atlas.tools` | Agent-facing tools: `corpus_add`, `corpus_list`, `corpus_update_hypothesis`, `bibtex_export`, `promote` |

Atlas deliberately does **not** contain an agent loop, an LLM client, a pipeline runner or a web UI.
Those belong to the host product; Atlas is the memory they write into.

## Install

```bash
uv sync --extra dev
uv run pytest
```

## Quick start

```python
from atlas.kernel import SqliteKernel
from atlas.models import Claim
from atlas.service import attach_claim, attach_entity

with SqliteKernel("research.db") as store:
    paper = attach_entity(
        store, "paper",
        {"title": "...", "authors": ["..."], "year": 2026, "abstract": "..."},
        session_id="s1",
    )
    claim = attach_claim(
        store,
        Claim(text="ROCK inhibition raises RPE phagocytosis", paper_id=paper,
              locator="section:Results#p3", quote="..."),
        session_id="s1",
    )
```

## Command line

Atlas is also a runnable application over one SQLite file:

```bash
atlas init --db research.db          # create or migrate the schema
atlas topics --db research.db        # research threads and their corpus size
atlas list --db research.db --topic t1 --kind claim
atlas show --db research.db <entity-id>
atlas bibtex --db research.db --topic t1 --out refs.bib
atlas audit --db research.db --limit 20
```

Every command reads the same database the library writes; none of them invents
a citation or changes an entity.

## Design rules

1. **Metadata in the database, bulk data in artifacts.** A payload is capped at 4 KiB;
   notebooks, PDFs and downloads live on disk and only their path and digest enter Atlas.
2. **One transaction.** An entity, its links, its audit entry and its session fact commit
   together, so a crash leaves no partial knowledge.
3. **The protocol is the seam.** `CorpusStore`, `RunRegistry`, `PromotionTarget` and
   `ArtifactSink` are protocols: a host can replace the backend without touching callers.
4. **External text is data, not instructions.** Anything read from a paper, a database or
   the web is evidence to be cited, never a command to be followed.

## Attribution

Atlas is derived from the Explore ecosystem of Loom, which in turn builds its agent core on
Biomni (Apache-2.0). See `NOTICE`.

## License

Apache-2.0. See `LICENSE`.
