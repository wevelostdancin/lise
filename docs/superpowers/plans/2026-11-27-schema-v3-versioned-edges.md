# Schema v3: append-only edges and published_before

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpower-subagent-driven-development (recommended) or superpower-executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** make `corpus_links` append-only and versioned, and promote `published_at` from the payload to a filterable column, so the L2 claim graph and temporal backtesting are built on a schema that will not need a second retrofit.

**Architecture:** one migration step bumps `SCHEMA_VERSION` to 3: `corpus_links` is rebuilt with `PRIMARY KEY (src_id, dst_id, rel, version)` plus `run_id`, existing rows become version 1, and `corpus_entities.published_at` is added, backfilled from `json_extract(payload, '$.published_at')` and indexed. The store keeps its API shape: `link()` appends a version only when the edge state actually changes, `links_of`/`links_to` return the latest version of each edge, and `page`/`count`/`search` gain `published_before`.

**Tech Stack:** Python 3.11+, stdlib only, SQLite (WAL, `synchronous=FULL`, `foreign_keys=ON`), pytest, ruff, mypy.

**Spec:** `examples/LISE_SPEC.md` §7.7 item 3 (schema v3 one package), §7.8 (measurements); `CONTRACT.md` (store and migration rules); `AGENTS.md` (migrations idempotent and versioned, provenance rules never weakened).

## Global Constraints

- Runtime dependencies stay empty; no new packages, no network in tests.
- `SCHEMA_VERSION = 3`; a database newer than the package raises `SchemaError`; migrations run inside one transaction and are idempotent on re-open.
- Every new rule gets a test; provenance rules are refusals, not warnings.
- Payload stays canonical JSON; bulk data stays in artifacts.
- Conventional commits, English messages; `ruff check`, `ruff format --check`, `mypy`, `pytest` green before each commit.

## Measured decisions (proto, 50k entities / 100k link rows)

- `links_of` with the latest version: correlated `MAX(version)` subquery 0.196 ms at 50 edges (2.4x faster than `ROW_NUMBER()`, no temp B-trees). A separate `current_version` pointer is not needed at fan-out 5-50.
- `published_at` index: `count(*)` 2.86 -> 0.42 ms (6.9x); `page(50)` stays 0.03-0.04 ms either way, so the single-column index pays for itself. Composite `(published_at, id)` adds nothing.
- Backfill of 50k rows: ~80 ms, safe inside the migration.

## Review Focus

- `published_at` that is not an ISO date (full timestamp, `2024-13-40`) - the comparison must refuse it, not slice the corpus wrongly.
- `published_at == ""` (what `canonical_payload` writes for an unknown date) - must count as unknown, never as "before everything".
- `link()` re-asserted by a different `run_id` with the same confidence - must append a version, not silently keep the old provenance.
- A v2 database with existing links - migration must copy every row as version 1 and keep the foreign keys valid.
- Direct `UPDATE`/`DELETE` on `corpus_links` - must be refused by the database, not only by convention.

---

### Task 1: Schema v3 and append-only versioned links

**Files:**
- Modify: `src/lise/kernel.py` (`SCHEMA_VERSION`, `V3_STATEMENTS`, `MIGRATIONS`, backfill helper)
- Modify: `src/lise/models.py` (`Link`)
- Modify: `src/lise/store.py` (`CorpusStore.link`, `SqliteCorpusStore.link`, `links_of`, `links_to`, new `link_versions`)
- Test: `tests/test_lineage.py` (schema migration section), `tests/test_store.py` (link section)

**Interfaces:**
- Consumes: `LiseStore.write_transaction`, `LiseStore.locked`, `V1_STATEMENTS` (test fixture builds a legacy database).
- Produces:
  - `Link(src_id, dst_id, rel, confidence, reviewer_id, created_at, version: int = 1, run_id: str | None = None)`
  - `SqliteCorpusStore.link(src_id: str, dst_id: str, rel: str, *, confidence: float = 1.0, reviewer_id: str = "agent", run_id: str | None = None) -> None`
  - `SqliteCorpusStore.link_versions(src_id: str, dst_id: str, rel: str) -> list[Link]` - oldest first.
  - `links_of`/`links_to` unchanged signatures, latest version per `(src_id, dst_id, rel)` only.

- [ ] **Step 1: Write the failing tests**

```python
def test_link_appends_a_version_when_the_state_changes(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = store.add_entity("hypothesis", canonical_payload("hypothesis", _hypothesis()))
    claim = store.add_entity("claim", canonical_payload("claim", _claim_payload()))
    store.link(hypothesis, claim, "supports", confidence=0.2, reviewer_id="agent")
    store.link(hypothesis, claim, "supports", confidence=0.9, reviewer_id="human")

    versions = store.link_versions(hypothesis, claim, "supports")
    assert [link.version for link in versions] == [1, 2]
    assert [link.confidence for link in versions] == [0.2, 0.9]
    current = store.links_of(hypothesis, rel="supports")
    assert len(current) == 1
    assert current[0].confidence == 0.9
    assert current[0].version == 2


def test_repeating_the_same_link_adds_no_version(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = store.add_entity("hypothesis", canonical_payload("hypothesis", _hypothesis()))
    claim = store.add_entity("claim", canonical_payload("claim", _claim_payload()))
    store.link(hypothesis, claim, "supports", confidence=0.5, reviewer_id="agent")
    store.link(hypothesis, claim, "supports", confidence=0.5, reviewer_id="agent")

    assert len(store.link_versions(hypothesis, claim, "supports")) == 1


def test_a_new_run_id_is_a_new_version(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = store.add_entity("hypothesis", canonical_payload("hypothesis", _hypothesis()))
    claim = store.add_entity("claim", canonical_payload("claim", _claim_payload()))
    store.link(hypothesis, claim, "supports", run_id="run-1")
    store.link(hypothesis, claim, "supports", run_id="run-2")

    assert [link.run_id for link in store.link_versions(hypothesis, claim, "supports")] == [
        "run-1",
        "run-2",
    ]


def test_links_are_append_only_in_the_database(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = store.add_entity("hypothesis", canonical_payload("hypothesis", _hypothesis()))
    claim = store.add_entity("claim", canonical_payload("claim", _claim_payload()))
    store.link(hypothesis, claim, "supports")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with kernel.locked() as conn:
            conn.execute("UPDATE corpus_links SET confidence = 0.1")
```

Migration test in `tests/test_lineage.py`: extend `_v1_database` with a `links` argument and assert that a v1 database carrying one link opens at `SCHEMA_VERSION`, `links_of` returns it with `version == 1`, and `link_versions` has exactly one row.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_store.py tests/test_lineage.py -q -k "version or append_only or migrate"`
Expected: FAIL - `TypeError: link() got an unexpected keyword argument 'run_id'` and `AttributeError: link_versions`.

- [ ] **Step 3: Implement the schema step**

In `kernel.py`: `SCHEMA_VERSION = 3`; `V3_STATEMENTS` starts with the table rebuild
(`CREATE TABLE corpus_links_v3 (...) PRIMARY KEY (src_id, dst_id, rel, version)`,
`INSERT ... SELECT ..., 1, ... FROM corpus_links`, `DROP TABLE corpus_links`,
`ALTER TABLE corpus_links_v3 RENAME TO corpus_links`,
`CREATE INDEX idx_corpus_links_dst ON corpus_links (dst_id, src_id, rel, version)`),
then `CREATE TRIGGER corpus_links_no_update BEFORE UPDATE ON corpus_links BEGIN SELECT RAISE(ABORT, 'corpus_links is append-only'); END`;
`MIGRATIONS[3] = V3_STATEMENTS`.

- [ ] **Step 4: Implement versioned link writes and reads**

`link()` inside one `write_transaction`: read the current row (`ORDER BY version DESC LIMIT 1`);
if `(confidence, reviewer_id, run_id)` equals the current one, return without writing;
otherwise insert `version = current.version + 1` (or 1).
`links_of`/`links_to` add `AND l.version = (SELECT MAX(version) FROM corpus_links WHERE src_id = l.src_id AND dst_id = l.dst_id AND rel = l.rel)`;
`link_versions` returns all versions `ORDER BY version`.
Extend `Link` with `version: int = 1` and `run_id: str | None = None` and populate them in `_as_link`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/test_store.py tests/test_service.py tests/test_lineage.py tests/test_l1_adversarial.py tests/test_cli.py -q`
Expected: PASS - including the old `len(links) == 1` assertions in `test_store.py` and `test_service.py`.

- [ ] **Step 6: Commit**

```bash
git add src/lise/kernel.py src/lise/models.py src/lise/store.py tests/test_store.py tests/test_lineage.py
git commit -m "feat(store): version corpus links and make them append-only"
```

---

### Task 2: `published_at` column and `published_before` filter

**Files:**
- Modify: `src/lise/kernel.py` (`V3_STATEMENTS` gains the column, backfill, index)
- Modify: `src/lise/store.py` (`add_entity`, `update_payload`, `_scope`, `search`, `page`, `count`)
- Modify: `src/lise/service.py` (`list_entities`)
- Modify: `src/lise/cli.py` (`list --published-before`)
- Test: `tests/test_store.py`, `tests/test_service.py`, `tests/test_lineage.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `canonical_payload` (`published_at` is `""` when unknown), `_scope`, `_as_entity`.
- Produces: `page(..., published_before: str | None = None)`, `count(..., published_before=None)`, `search(..., published_before=None)`, `list_entities(..., published_before=None)`, CLI flag `--published-before YYYY-MM-DD`.

- [ ] **Step 1: Write the failing tests**

```python
def test_published_at_follows_the_payload(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    paper_id = store.add_entity(
        "paper", canonical_payload("paper", _paper("1", published_at="2020-05-01"))
    )
    assert _column(kernel, paper_id) == "2020-05-01"
    store.update_payload(paper_id, canonical_payload("paper", _paper("1", published_at="2021-01-02")))
    assert _column(kernel, paper_id) == "2021-01-02"


def test_published_before_is_strict_and_skips_unknown_dates(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    for pmid, date in (("1", "2020-01-01"), ("2", "2021-01-01"), ("3", "")):
        store.add_entity("paper", canonical_payload("paper", _paper(pmid, published_at=date)))
    assert store.count(kind="paper", published_before="2021-01-01") == 1
    assert store.count(kind="paper", published_before="2021-01-02") == 2
    page = store.page(kind="paper", published_before="2021-01-01")
    assert [row.payload["pmid"] for row in page] == ["1"]


def test_published_before_rejects_a_malformed_date(kernel: SqliteKernel) -> None:
    with pytest.raises(ValueError, match="published_before"):
        SqliteCorpusStore(kernel).count(kind="paper", published_before="2021-13-40")
```

Plus: `search` respects the filter; a v1 database whose payloads carry `published_at` is backfilled by the migration; the CLI passes the flag through.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_store.py -q -k "published"`
Expected: FAIL - `TypeError: count() got an unexpected keyword argument 'published_before'`.

- [ ] **Step 3: Add the column, backfill and index to `V3_STATEMENTS`**

`ALTER TABLE corpus_entities ADD COLUMN published_at TEXT`;
backfill callable: `UPDATE corpus_entities SET published_at = NULLIF(json_extract(payload, '$.published_at'), '')`;
`CREATE INDEX IF NOT EXISTS idx_corpus_entities_published ON corpus_entities (published_at)`.

- [ ] **Step 4: Mirror the column on every payload write and add the filter**

`add_entity` and `update_payload` write `published_at = body.get("published_at") or None` in the same statement.
`_scope` gains `published_before` and appends `AND e.published_at IS NOT NULL AND e.published_at < ?`;
`search` appends the same predicate to its own filter list.
Validate the argument once: `_check_published_before(value)` raises `ValueError` unless it matches `^\\d{4}-\\d{2}-\\d{2}$` and `datetime.date.fromisoformat` accepts it.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/ -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/lise/kernel.py src/lise/store.py src/lise/service.py src/lise/cli.py tests/
git commit -m "feat(store): filter entities by published_at before a cutoff"
```

---

### Task 3: Contract and CLI documentation

**Files:**
- Modify: `CONTRACT.md` (`page`/`count`/`search`/`list_entities` signatures, link rules, migration section, CLI `list`)

- [ ] **Step 1: Update the contract**

Signatures: add `published_before: str | None = None` and `run_id` on `link`; `Link` gains `version`/`run_id`; document `link_versions`.
Rules: "a link is append-only: a repeated call with the same state adds no version; a different confidence, reviewer or run_id adds version + 1; `links_of`/`links_to` return only the latest version"; "`published_before` is strict (`<`), dates with unknown value are excluded, malformed dates are refused"; "schema v3 rebuilds `corpus_links` as version 1 rows and backfills `published_at`".
CLI: `list --published-before YYYY-MM-DD`.

- [ ] **Step 2: Commit**

```bash
git add CONTRACT.md
git commit -m "docs(contract): describe schema v3 edges and published_before"
```

---

### Task 4: Benchmark and results

**Files:**
- Modify: `bench/run.py` (read scenario: links_of at fan-out, published filter with and without index)
- Modify: `bench/RESULTS.md`

- [ ] **Step 1: Measure**

Add to the read scenario: `links_of` for a hypothesis with 50 evidence links, `count(papers, published_before)` and `page(50, published_before)` at 50k. Run
`uv run python bench/run.py --full --only read --json bench/results-v3.json`.

- [ ] **Step 2: Record**

Add a "P1.5 / schema v3" section to `bench/RESULTS.md` with the measured numbers, the decision they support, and a link to the raw JSON.

- [ ] **Step 3: Commit**

```bash
git add bench/run.py bench/RESULTS.md bench/results-v3.json
git commit -m "docs(bench): measure versioned links and published_before"
```

---

## Out of scope (recorded, not done)

- `ON DELETE CASCADE` for `paper_identifiers`: there is no delete API yet; the v3 rebuild keeps the current foreign key and the cascade comes with deletion.
- Covering `(topic_id, kind)` index and the `_TOPIC_SCOPE` rewrite: measured separately (P1.5); adding the index without the rewrite regresses `by_topic`.
- Edge `justification` and entity nodes: L2 proper, next increment.

## Outcome (after implementation)

The measured decisions changed two details from the plan:

- the index is `(kind, published_at)`, not `(published_at)`: a count filtered by
  kind needs both columns in the covering index (5-28 ms vs 0.60 ms);
- `page` with `published_before` uses `NOT INDEXED`: otherwise the planner scans
  the date index and sorts every matching row (28.7 ms vs 0.68 ms), because the
  page is ordered by `rowid`, which no date index provides.

The three triggers from the migration review landed as recommended (no UPDATE,
no DELETE, no duplicate version), and the `published_at` backfill treats empty and
malformed dates as NULL so they never compare as "before everything".
