# L2 graph producer: deterministic mentions and the extractor batch contract

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpower-subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** give the L2 claim graph a producer — deterministic alias extraction over claim quotes, plus one transactional JSON batch contract (`claims + entities + mentions`) that an L3 extractor can hand to `lise`.

**Architecture:** a new `lise.extract` module reads the existing name index (`corpus_entity_names`), matches normalized labels/aliases against normalized claim quotes with a stdlib trie, and writes `mentions` through the existing `link_mention` (so justification, source, versioning and the retraction guard are reused). The batch contract validates the whole package first, then applies claims, entities and mentions inside one outer write transaction; the producer is monotone — it only adds missing edges and never versions an existing one. No schema change: schema stays v4, package becomes 0.6.0.

**Tech Stack:** Python 3.11+, stdlib only, SQLite (WAL, `foreign_keys=ON`), pytest, ruff, mypy.

**Spec:** `examples/LISE_SPEC.md` §2 L2 (claim graph), §7.3 L2 row, §7.4.Б (why mentions/facets exist), §7.5 step 3 (what the producer unblocks); `CONTRACT.md` (models/store/service/provenance); `AGENTS.md` (provenance rules never weakened; migrations idempotent and versioned).

## Global Constraints

- Runtime dependencies stay empty; no new packages, no network in tests.
- `SCHEMA_VERSION` stays 4: this increment adds no table and no column.
- Every new rule gets a test; provenance rules are refusals, not warnings.
- Payload stays canonical JSON, at most `MAX_PAYLOAD_BYTES`; bulk data stays in artifacts.
- Conventional commits in English; `ruff check`, `ruff format --check`, `mypy src`, `pytest` green before each commit.
- Package version becomes 0.6.0 (new public module and CLI commands, no schema change).

## Design rulings (recorded, not up for re-debate inside tasks)

1. **The producer is monotone.** `extract_mentions` and `apply_extract_batch` never call `link_mention` for a claim/entity pair that already has a mention edge. An existing edge — manual or from an earlier run — wins, so re-running a producer cannot overwrite a better justification or bump a version. `link_mention` itself keeps its explicit versioning contract for callers that really mean to change an edge.
2. **An ambiguous name is a human gate.** The same normalized name may live under two entity types (`gene:tp53` and `disease:tp53`); deterministic extraction cannot choose, so the match is skipped and reported with candidates. No edge is written for it.
3. **Matching rules are fixed, not configurable.** Names are matched after `normalize_entity_name` (NFKC, collapsed whitespace, casefold); names shorter than `MIN_MENTION_NAME_CHARS = 3` are not indexed for matching; a match is bounded when the adjacent character is not alphanumeric or `_`; at one start position the longest bounded name wins; matches are non-overlapping, left to right. The extractor does not map matches back to quote offsets: the edge's `justification` is the whole quote, which is already the provenance contract.
4. **Scope is explicit and narrow.** `MentionScope` carries at most one of `session_id`, `topic_id`, `paper_id`; all three `None` means the whole corpus through the Python API, while the CLI requires one scope flag so a stray command cannot scan everything.
5. **The batch is self-contained and strict.** Claims and entities are canonical payloads; mentions reference them by zero-based index. Unknown top-level keys, wrong versions, out-of-range indices, duplicate claim/entity mention pairs and unknown resolve methods are refusals before or inside the transaction. The whole batch is one transaction: a failure leaves no claim, entity, edge or audit row behind.
6. **Batch lineage is a default, not an overwrite.** A top-level `lineage` object fills the lineage of claims/entities that do not carry their own; per-payload lineage wins field by field. `run_id` is written to the payload lineage, the mention edges and the audit row.
7. **No schema change, no temporal bounds.** `valid_from`/`valid_to` remain a v5 decision; the producer writes facts that v5 can date later from `published_at` and `created_at`.

## Review Focus

- A name that is a substring of a longer token (`IL6` in `IL6R`, `TP53` in `TP53A`) or a two-character alias must not produce a mention; the test is in Task 1.
- The same normalized name under two entity types must produce no edge and one reported ambiguity; the test is in Task 1.
- Re-running extraction or a batch must not duplicate claims/entities or add versions to an existing mention; retracted papers must never gain mentions. Tests are in Tasks 1 and 2.
- A batch that fails halfway must leave nothing behind — no claim, no entity, no edge, no audit row; the test is in Task 2.
- A manual or earlier mention edge must survive a producer run unchanged; the test is in Task 1 and repeated for the batch in Task 2.

---

### Task 1: Deterministic mention extractor

**Files:**
- Create: `src/lise/extract.py`
- Modify: `src/lise/store.py` (add `all_entity_names` to the `CorpusStore` protocol and `SqliteCorpusStore`)
- Test: `tests/test_extract.py` (new), `tests/test_store.py`

**Interfaces:**
- Consumes: `LiseStore`, `CorpusStore.page`, `CorpusStore.links_to`, `CorpusStore.links_of`, `CorpusStore.get_many`, `CorpusStore.find_entities_by_names`, `REL_CLAIM_PAPER = "claim_of"`, `REL_CLAIM_ENTITY = "mentions"`, `link_mention`, `normalize_entity_name`.
- Produces:
  - `CorpusStore.all_entity_names() -> list[tuple[str, str, str]]` — every indexed row as `(type, name, node_id)`, ordered by `(type, name)`.
  - `MIN_MENTION_NAME_CHARS = 3`.
  - `@dataclass(frozen=True) class MentionScope: session_id: str | None = None; topic_id: str | None = None; paper_id: str | None = None` — `__post_init__` rejects blank strings and more than one non-`None` field.
  - `@dataclass(frozen=True) class MentionReport: session_id; run_id; claims_scanned: int; mentions_written: int; mentions_existing: int; skipped: tuple[dict[str, str], ...]; ambiguous: tuple[dict[str, Any], ...]; mentions: tuple[dict[str, Any], ...]` with `as_dict() -> dict[str, Any]`.
  - `extract_mentions(store: LiseStore, scope: MentionScope, *, run_id: str | None = None) -> MentionReport`.

- [ ] **Step 1: Write the failing store test**

```python
# tests/test_store.py
def test_all_entity_names_lists_every_indexed_name(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    first = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    second = store.add_entity(
        "entity", canonical_payload("entity", {"type": "disease", "label": "cancer"})
    )
    assert store.all_entity_names() == [
        ("disease", "cancer", second),
        ("gene", "p53", first),
        ("gene", "tp53", first),
    ]
```

- [ ] **Step 2: Write the failing extraction tests**

```python
# tests/test_extract.py
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, replace
from typing import Any

import pytest

from lise.extract import MIN_MENTION_NAME_CHARS, MentionScope, extract_mentions
from lise.kernel import SqliteKernel
from lise.models import Claim, EntityNode, Paper, ValidationError, canonical_payload
from lise.service import attach_claim, attach_entity, attach_paper
from lise.store import SqliteCorpusStore

_QUOTE = "ROCK inhibition raised phagocytosis in TP53-mutant cells"


def _paper(pmid: str = "pmid-1") -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid=pmid)


def _claim(paper_id: str, quote: str = _QUOTE) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(0, len(quote)),
    )


def _mention_targets(kernel: SqliteKernel, claim_id: str) -> set[str]:
    return {link.dst_id for link in kernel.corpus().links_of(claim_id, rel="mentions")}
```

```python
def test_extract_mentions_matches_labels_and_aliases(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    tp53, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
    )
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-1")

    assert _mention_targets(kernel, claim_id) == {tp53, rock}
    assert (report.claims_scanned, report.mentions_written, report.mentions_existing) == (1, 2, 0)
    links = kernel.corpus().links_of(claim_id, rel="mentions")
    assert {link.justification for link in links} == {_QUOTE}
    assert {link.source for link in links} == {paper_id}
    assert {link.resolve_method for link in links} == {"alias"}
    assert {link.run_id for link in links} == {"run-1"}
```

```python
def test_extract_mentions_refuses_substrings_and_short_aliases(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, quote="IL6R signaling and IL-6 in TP53A cells"), session_id="s1"
    )
    attach_entity(kernel, EntityNode(type="gene", label="IL6"), session_id="s1")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    short, _ = attach_entity(
        kernel, EntityNode(type="protein", label="interleukin", aliases=("IL",)), session_id="s1"
    )

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.mentions_written == 0
    assert report.skipped == ()
    assert short not in _mention_targets(kernel, claim_id)
    assert MIN_MENTION_NAME_CHARS == 3
```

```python
def test_extract_mentions_prefers_the_longest_bounded_name(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, quote="IL-6R binds IL-6 but TP53 stays TP53"), session_id="s1"
    )
    il6, _ = attach_entity(kernel, EntityNode(type="protein", label="IL-6"), session_id="s1")
    il6r, _ = attach_entity(kernel, EntityNode(type="protein", label="IL-6R"), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    p53, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")

    extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == {il6, il6r, tp53}
    assert p53 not in _mention_targets(kernel, claim_id)
```

```python
def test_a_name_shared_by_two_types_is_a_human_gate(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id, quote="TP53 is discussed"), session_id="s1")
    gene, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    disease, _ = attach_entity(kernel, EntityNode(type="disease", label="TP53"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.mentions_written == 0
    assert report.ambiguous == (
        {
            "claim_id": claim_id,
            "name": "tp53",
            "candidates": list(sorted((gene, disease))),
        },
    )
```

```python
def test_extract_mentions_is_idempotent_across_runs(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    first = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-1")
    second = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-2")

    assert (first.mentions_written, first.mentions_existing) == (1, 0)
    assert (second.mentions_written, second.mentions_existing) == (0, 1)
    versions = kernel.corpus().link_versions(claim_id, tp53, "mentions")
    assert [link.version for link in versions] == [1]
    assert versions[0].run_id == "run-1"
    actions = [row["action"] for row in kernel.audit_page(20)]
    assert actions.count("extract_mentions") == 2
```

```python
def test_extract_mentions_skips_a_retracted_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    retracted = canonical_payload(
        "paper",
        asdict(replace(_paper(), is_retracted=True, retraction_checked_at="2026-02-01T00:00:00Z")),
    )
    SqliteCorpusStore(kernel).update_payload(paper_id, retracted)

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.claims_scanned == 1
    assert report.skipped == ({"claim_id": claim_id, "reason": "retracted paper"},)
```

```python
def test_extract_mentions_does_not_leak_across_scopes(kernel: SqliteKernel) -> None:
    first_paper = attach_paper(kernel, _paper("pmid-1"), session_id="s1")
    first_claim = attach_claim(kernel, _claim(first_paper), session_id="s1")
    second_paper = attach_paper(kernel, _paper("pmid-2"), session_id="s2")
    second_claim = attach_claim(kernel, _claim(second_paper), session_id="s2")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, first_claim) != set()
    assert _mention_targets(kernel, second_claim) == set()
    assert report.claims_scanned == 1
```

```python
def test_extract_mentions_covers_a_synthetic_corpus(kernel: SqliteKernel) -> None:
    paper = attach_paper(kernel, _paper(), session_id="s1")
    first = attach_claim(kernel, _claim(paper, quote="TP53 and ROCK"), session_id="s1")
    second = attach_claim(kernel, _claim(paper, quote="ROCK only"), session_id="s1")
    third = attach_claim(kernel, _claim(paper, quote="nothing here"), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert report.claims_scanned == 3
    assert report.mentions_written == 3
    assert _mention_targets(kernel, first) == {tp53, rock}
    assert _mention_targets(kernel, second) == {rock}
    assert _mention_targets(kernel, third) == set()


def test_mention_scope_refuses_two_scopes(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="one scope"):
        MentionScope(session_id="s1", topic_id="t1")
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_extract.py tests/test_store.py -q -k "entity_names or extract_mentions or mention_scope"`
Expected: FAIL — `ModuleNotFoundError: No module named 'lise.extract'` and `AttributeError: ... all_entity_names`.

- [ ] **Step 4: Add `all_entity_names` to the store**

In the `CorpusStore` protocol add `def all_entity_names(self) -> list[tuple[str, str, str]]: ...`. In `SqliteCorpusStore`:

```python
def all_entity_names(self) -> list[tuple[str, str, str]]:
    """Return every indexed name as (type, name, node_id), sorted."""
    with self._store.locked() as conn:
        rows = conn.execute(
            "SELECT type, name, node_id FROM corpus_entity_names ORDER BY type, name"
        ).fetchall()
    return [(row["type"], row["name"], row["node_id"]) for row in rows]
```

- [ ] **Step 5: Implement `src/lise/extract.py`**

Public surface as in Interfaces. Private helpers:

```python
def _bounded(text: str, start: int, end: int, name: str) -> bool:
    def is_name_char(char: str) -> bool:
        return char.isalnum() or char == "_"

    if name[0].isalnum() and start > 0 and is_name_char(text[start - 1]):
        return False
    if name[-1].isalnum() and end < len(text) and is_name_char(text[end]):
        return False
    return True
```

Build one trie from `all_entity_names()`; a terminal stores the normalized name and its `(type, node_id)` owners (more than one owner means ambiguity). For each claim in scope, normalize the quote with `normalize_entity_name`; scan left to right; at each start walk the trie and keep the longest terminal that passes `_bounded`; on a match advance to its end, otherwise advance one character. Skip names shorter than `MIN_MENTION_NAME_CHARS` when building the trie.

Scope loading: `paper_id` uses `corpus.links_to(paper_id, rel=REL_CLAIM_PAPER)` and `get_many`; `session_id`/`topic_id`/`None` page `kind="claim"` in batches of 500 with `before_id`; sort claims by `(created_at, id)`. Prefetch their papers with one `get_many`. A claim whose paper is missing or retracted goes to `skipped` (`"unknown paper"` / `"retracted paper"`); it is not an exception.

For every matched owner (deduplicated by node id per claim, first occurrence wins): if `corpus.links_of(claim_id, rel=REL_CLAIM_ENTITY)` already has that destination, count `mentions_existing` and skip; otherwise call `link_mention(store, claim_id, node_id, resolve_method="alias", confidence=1.0, session_id=scope.session_id or claim.session_id or "", audit=f"extract_mentions {run_id or '-'}", run_id=run_id)` and count `mentions_written`. Ambiguous names go to `ambiguous` once per claim and name.

Run the whole extraction inside one `store.write_transaction()`; append one audit row `store.add_audit("agent", "extract_mentions", scope.session_id, f"{written} mentions from {scanned} claims", run_id)`. Return `MentionReport`.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest tests/test_extract.py tests/test_store.py -q && uv run pytest tests/ -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/lise/extract.py src/lise/store.py tests/test_extract.py tests/test_store.py
git commit -m "feat(extract): add deterministic mention extraction over claim quotes"
```

---

### Task 2: Extractor batch contract and CLI

**Files:**
- Modify: `src/lise/extract.py`
- Modify: `src/lise/cli.py`
- Test: `tests/test_extract.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1's module, `attach_claim`, `attach_entity`, `link_mention`, `REL_CLAIM_ENTITY`, `Lineage`, `RESOLVE_METHODS`, `canonical_payload`, `Claim`, `EntityNode`, `ValidationError`.
- Produces:
  - `EXTRACT_VERSION = 1`.
  - `@dataclass(frozen=True) class MentionRequest: claim_index: int; entity_index: int; resolve_method: str = "alias"; confidence: float = 1.0`.
  - `@dataclass(frozen=True) class ExtractBatch: session_id: str; claims: tuple[Mapping[str, Any], ...]; entities: tuple[Mapping[str, Any], ...]; mentions: tuple[MentionRequest, ...]; topic_id: str | None = None; run_id: str | None = None; lineage: Lineage | None = None`.
  - `parse_extract_batch(data: object) -> ExtractBatch` — pure validation.
  - `load_extract_batch(path: Path) -> ExtractBatch` — UTF-8 JSON file, same validation.
  - `@dataclass(frozen=True) class BatchReport: session_id: str; run_id: str | None; claims: tuple[str, ...]; entities: tuple[str, ...]; mentions: tuple[dict[str, Any], ...]; mentions_written: int; mentions_existing: int` with `as_dict()`.
  - `apply_extract_batch(store: LiseStore, batch: ExtractBatch) -> BatchReport`.
  - CLI: `lise extract --db DB --input PATH` (prints the report as JSON, exit 1 on any input/validation error) and `lise mentions --db DB (--session S | --topic T | --paper P) [--run-id R]` (prints `MentionReport.as_dict()` as JSON).

**Batch JSON contract (version 1):**

```json
{
  "version": 1,
  "session_id": "s1",
  "topic_id": null,
  "run_id": "run-1",
  "lineage": {"agent": "extractor", "model": "hy4-flash", "prompt_version": "v1"},
  "claims": [
    {
      "text": "ROCK inhibition raises phagocytosis",
      "paper_id": "paper-1",
      "locator": "p.3:fig2",
      "quote": "ROCK inhibition raised phagocytosis",
      "quote_offsets": [0, 34],
      "facets": {"intervention": "ROCK inhibitor", "direction": "increase"}
    }
  ],
  "entities": [
    {"type": "chemical", "label": "ROCK", "source": "extractor"}
  ],
  "mentions": [
    {"claim": 0, "entity": 0, "resolve_method": "alias", "confidence": 1.0}
  ]
}
```

Rules: `version` is exactly 1; `session_id` is a non-empty string; `topic_id`, `run_id`, `lineage` are optional; `claims`, `entities`, `mentions` are lists (empty allowed); a claim is a canonical claim payload, an entity a canonical entity payload; a mention has integer `claim`/`entity` indices in range, an optional `resolve_method` from `RESOLVE_METHODS` (default `"alias"`) and an optional numeric `confidence` in 0..1 (default 1.0). Unknown top-level keys, duplicate `(claim, entity)` pairs and out-of-range indices are refusals. Error messages carry the JSON path, e.g. `batch claims[1]: a paper needs at least one identifier`.

- [ ] **Step 1: Write the failing batch tests**

```python
# tests/test_extract.py
from lise.extract import (
    BatchReport,
    ExtractBatch,
    MentionRequest,
    apply_extract_batch,
    load_extract_batch,
    parse_extract_batch,
)


def _batch_payload(paper_id: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "session_id": "s1",
        "run_id": "run-1",
        "lineage": {"agent": "extractor"},
        "claims": [
            {
                "text": "ROCK inhibition raises phagocytosis",
                "paper_id": paper_id,
                "locator": "p.3:fig2",
                "quote": _QUOTE,
                "quote_offsets": [0, len(_QUOTE)],
            }
        ],
        "entities": [{"type": "gene", "label": "TP53", "source": "extractor"}],
        "mentions": [{"claim": 0, "entity": 0}],
    }
    payload.update(overrides)
    return payload


def test_apply_extract_batch_creates_claims_entities_and_mentions(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    batch = parse_extract_batch(_batch_payload(paper_id))

    report = apply_extract_batch(kernel, batch)

    assert isinstance(report, BatchReport)
    assert len(report.claims) == 1 and len(report.entities) == 1
    assert report.mentions_written == 1
    claim = kernel.corpus().get(report.claims[0])
    assert claim is not None and claim.kind == "claim"
    assert claim.payload["facets"] is None
    assert claim.payload["lineage"]["run_id"] == "run-1"
    assert claim.payload["lineage"]["agent"] == "extractor"
    assert _mention_targets(kernel, report.claims[0]) == {report.entities[0]}
    assert report.as_dict()["mentions_existing"] == 0


def test_a_failed_batch_rolls_back_every_claim(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    payload = _batch_payload(paper_id)
    payload["claims"].append(
        {
            "text": "orphan",
            "paper_id": "missing-paper",
            "locator": "p.1",
            "quote": "orphan quote",
            "quote_offsets": [0, 12],
        }
    )
    batch = parse_extract_batch(payload)
    before = (kernel.corpus().count(kind="claim"), kernel.corpus().count(kind="entity"))

    with pytest.raises(ValidationError, match="unknown paper"):
        apply_extract_batch(kernel, batch)

    assert (kernel.corpus().count(kind="claim"), kernel.corpus().count(kind="entity")) == before
    assert [row["action"] for row in kernel.audit_page(20)].count("extract_batch") == 0


def test_a_failed_batch_rolls_back_every_entity(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    payload = _batch_payload(paper_id)
    payload["entities"] = [
        {"type": "gene", "label": "TP53", "source": "extractor"},
        {"type": "gene", "label": "BRCA1", "aliases": ["tp53"], "source": "extractor"},
    ]
    payload["mentions"] = []
    batch = parse_extract_batch(payload)
    before = kernel.corpus().count(kind="entity")

    with pytest.raises(ValidationError):
        apply_extract_batch(kernel, batch)

    assert kernel.corpus().count(kind="entity") == before


def test_a_batch_does_not_version_an_existing_mention(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    first = apply_extract_batch(kernel, parse_extract_batch(_batch_payload(paper_id)))
    second = apply_extract_batch(
        kernel, parse_extract_batch(_batch_payload(paper_id, run_id="run-2"))
    )
    assert (first.mentions_written, first.mentions_existing) == (1, 0)
    assert (second.mentions_written, second.mentions_existing) == (0, 1)
    assert len(kernel.corpus().link_versions(first.claims[0], first.entities[0], "mentions")) == 1


def test_parse_extract_batch_refuses_unknown_keys_and_bad_indices() -> None:
    with pytest.raises(ValidationError, match="unknown key"):
        parse_extract_batch({"version": 1, "session_id": "s1", "claims": [], "entities": [], "mentions": [], "extra": 1})
    out_of_range = _batch_payload("paper-1", entities=[], mentions=[{"claim": 0, "entity": 0}])
    with pytest.raises(ValidationError, match="entity index"):
        parse_extract_batch(out_of_range)
    with pytest.raises(ValidationError, match="duplicate"):
        payload = _batch_payload("paper-1")
        payload["mentions"] = [{"claim": 0, "entity": 0}, {"claim": 0, "entity": 0}]
        parse_extract_batch(payload)


def test_load_extract_batch_reads_a_json_file(tmp_path: Path) -> None:
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(_batch_payload("paper-1")), encoding="utf-8")
    batch = load_extract_batch(path)
    assert isinstance(batch, ExtractBatch)
    assert batch.mentions == (MentionRequest(claim_index=0, entity_index=0),)
```

- [ ] **Step 2: Write the failing CLI tests**

```python
# tests/test_cli.py
def test_extract_cli_imports_a_batch(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
    batch_path = tmp_path / "batch.json"
    batch_path.write_text(
        json.dumps(
            {
                "version": 1,
                "session_id": "s1",
                "claims": [
                    {
                        "text": "The result is clear.",
                        "paper_id": paper_id,
                        "locator": "p. 1",
                        "quote": "The result is clear.",
                        "quote_offsets": [0, 20],
                    }
                ],
                "entities": [{"type": "concept", "label": "result", "source": "extractor"}],
                "mentions": [{"claim": 0, "entity": 0}],
            }
        ),
        encoding="utf-8",
    )
    assert main(["extract", "--db", str(db), "--input", str(batch_path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mentions_written"] == 1
    assert len(report["claims"]) == 1


def test_extract_cli_refuses_malformed_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    batch_path = tmp_path / "batch.json"
    batch_path.write_text("{", encoding="utf-8")
    assert main(["extract", "--db", str(db), "--input", str(batch_path)]) == 1
    assert "extract:" in capsys.readouterr().err


def test_mentions_cli_scans_a_session(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        attach_claim(kernel, _claim(paper_id), session_id="s1")
        attach_entity(kernel, EntityNode(type="concept", label="result"), session_id="s1")
    assert main(["mentions", "--db", str(db), "--session", "s1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mentions_written"] == 1
    assert report["claims_scanned"] == 1
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/test_extract.py tests/test_cli.py -q -k "batch or extract_cli or mentions_cli"`
Expected: FAIL — `ImportError: cannot import name 'parse_extract_batch'` and `SystemExit`/unknown command for `extract`.

- [ ] **Step 4: Implement parsing**

`parse_extract_batch` validates the top-level mapping, `version`, keys, `session_id`, optional `topic_id`/`run_id` (non-empty strings or `None`), optional `lineage` (`Lineage(**dict)`, unknown fields become `ValidationError`), then each claim through `canonical_payload("claim", raw)` and each entity through `canonical_payload("entity", raw)`, then each mention's indices/method/confidence. Wrap every failure as `ValidationError(f"batch {path}: {exc}")`. Duplicate `(claim, entity)` pairs are refused. `load_extract_batch` reads UTF-8, catches `OSError`/`json.JSONDecodeError` and re-raises `ValidationError(f"batch file {path}: {exc}")`.

- [ ] **Step 5: Implement `apply_extract_batch`**

Inside one `store.write_transaction()`: build each `Claim` from its validated body with `_claim_from_body` and each `EntityNode` with `_entity_from_body`; compute the effective lineage per payload (per-payload lineage wins, then batch lineage, then `run_id`); call `attach_claim(..., lineage=effective, run_id=batch.run_id)` and `attach_entity(..., lineage=effective, run_id=batch.run_id)`; for each mention, skip when `corpus.links_of(claim_id, rel=REL_CLAIM_ENTITY)` already contains the entity id (count `mentions_existing`), otherwise call `link_mention(..., resolve_method=request.resolve_method, confidence=request.confidence, session_id=batch.session_id, run_id=batch.run_id)` and collect the returned dict. Append one audit row `"extract_batch"`. Any exception rolls the whole transaction back. Return `BatchReport`.

- [ ] **Step 6: Implement the CLI commands**

Add `_cmd_extract` and `_cmd_mentions`; register `extract --input PATH` and `mentions` with a required mutually exclusive `--session/--topic/--paper` group plus `--run-id`. Both print JSON with `sort_keys=True`; input errors print `extract: ...`/`mentions: ...` to stderr and return 1. Do not add a `--json` flag: the output is already the machine contract.

- [ ] **Step 7: Run the full suite and commit**

Run: `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`
Expected: PASS.

```bash
git add src/lise/extract.py src/lise/cli.py tests/test_extract.py tests/test_cli.py
git commit -m "feat(extract): add the transactional extractor batch contract and CLI"
```

---

### Task 3: Contract, spec, README and release metadata

**Files:**
- Modify: `CONTRACT.md`, `examples/LISE_SPEC.md`, `README.md`, `pyproject.toml`, `uv.lock`, `src/lise/__init__.py`

- [ ] **Step 1: Update the contract**

Header: version `0.6.0`, schema `4`. Add a `## lise.extract` section after `lise.service` with the public surface from Tasks 1–2 and the version-1 JSON contract above. In `lise.store`, document `all_entity_names`. In `lise.cli`, document `extract` and `mentions`. In the provenance rules, add: the producer is monotone (never rewrites an existing mention), an ambiguous name is a human gate, matching is normalized/longest/bounded and names shorter than 3 characters are not matched, and the batch is one transaction.

- [ ] **Step 2: Update the spec and README**

`examples/LISE_SPEC.md`: §0.1 gains the producer and the batch contract in the "есть" list and removes "нет producer" from the L2 gap; §7.3 L2 row records deterministic mention extraction + `lise extract` and still lists temporal bounds, contradiction resolution and external KG as missing; §7.7 gains one item for the producer increment (what it closes and why temporal bounds stay next). Replace the stale test count with the number printed by `uv run pytest tests/ -q`.
`README.md`: version line becomes `0.6.0` with schema v4; the feature list gains one bullet for deterministic mentions + the extractor batch contract.

- [ ] **Step 3: Bump the version**

`pyproject.toml` and `src/lise/__init__.py` to `0.6.0`; run `UV_CACHE_DIR="$PWD/.uv-cache" uv lock --offline` and commit the refreshed `uv.lock` (only the project version should move).

- [ ] **Step 4: Run the full verification and commit**

Run: `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`
Expected: PASS.

```bash
git add CONTRACT.md examples/LISE_SPEC.md README.md pyproject.toml uv.lock src/lise/__init__.py
git commit -m "docs(contract): publish the L2 graph producer and the extractor batch contract"
```

---

## Out of scope (recorded, not done)

- **Temporal bounds `valid_from`/`valid_to`:** still v5; the producer writes `mentions` that v5 can date from the claim's paper `published_at` and the edge `created_at`.
- **Contradiction & Scope Resolver (§7.4.Б):** it needs filled `facets` and a populated graph; the batch contract is the entry point that will fill them, not the resolver itself.
- **LLM extractor prompts and a judge:** the contract is model-agnostic; the prompt, model choice and blind facet judge belong to L3/L5.
- **Embedding/LLM entity resolution and external KG imports:** deterministic alias matching lands first; candidates and a human gate stay deferred.
- **Claim facet enrichment on reuse:** `attach_claim` still returns an existing claim without merging new facets; a producer that wants to enrich an existing claim is a separate append-only decision.
- **Mention offsets in the edge:** the edge's justification is the whole quote; per-mention character offsets are not stored.
- **Benchmark:** extraction is a linear trie scan over claims; add a bench scenario only when the corpus makes the number change a decision.

## Outcome (after implementation)

The increment landed on `feat/l2-graph-producer` as five commits, 538 tests green,
`ruff check` / `ruff format --check` / `mypy src` clean, and a final whole-branch
review by Gemini 4 Argon: **READY TO MERGE**, 0 Critical / 0 Important, 2 Minor
(one functional, one documentation). Both minors were fixed before the final
commit.

What changed from the plan while implementing:

- **Task 1 was split.** The first full-Task-1 hy4-flash dispatch aborted before
  touching a file. Task 1a (store name enumeration) went to hy4-flash and Task 1b
  (the extractor core) was implemented in the controller session after the user
  ruled that Gemini may only advise and review. The split changed no interface.
- **A longer ambiguous name deliberately shadows a shorter prefix.** Gemini's
  Task 1 review asked whether an ambiguous longer name should consume its span;
  the ruling is yes (precision-first), and a test pins it. This is the only
  matching decision the plan left implicit.
- **Paper-scope claims are filtered by kind.** The same review found that
  `MentionScope(paper_id=...)` trusted `claim_of` edges without checking the
  source kind; the filter now matches the session/topic branch.
- **Review-driven tests.** Added manual-edge preservation, topic/paper/
  whole-corpus scopes, unknown-paper refusal, multi-page cursor pagination,
  punctuation-edged names, and the ambiguous-longer-name precedence test.
- **The batch accepts an optional `artifact_store`.** The final review found
  that a batch could not create claims for a paper that declares a full-text
  artifact: `attach_claim` correctly refuses without the store, and the batch
  had no way to pass one. `apply_extract_batch(..., artifact_store=...) ` and
  `lise extract --artifacts DIR` now verify the quote before the transaction
  commits; without the store the refusal stays.
- **README command list.** The final review's documentation minor: the CLI
  section now lists `extract` and `mentions` among the writing commands.

Known gaps, unchanged and deliberate: temporal bounds `valid_from`/`valid_to`
(v5 decision), Contradiction & Scope Resolver, LLM extractor prompts and the
blind facet judge, embedding/LLM resolution, external KG imports, claim facet
enrichment on reuse, per-mention offsets in the edge, and a benchmark.
