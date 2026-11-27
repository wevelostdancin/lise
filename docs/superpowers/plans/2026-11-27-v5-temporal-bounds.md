# v5 Temporal Bounds Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpower-subagent-driven-development (recommended) or superpower-executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every corpus edge a day-granular validity interval so the graph can be sliced "as of" a date: `valid_from` = the source paper's `published_at`, `valid_to` = NULL until the assertion is retracted or superseded.

**Architecture:** The bounds live on `corpus_links` (edges), not on `corpus_entities`: an assertion is what gets dated, and its date comes from the paper that made it. Because links are append-only, closing an edge appends a new version with `valid_to` set; nothing is ever UPDATEd. Schema v5 rebuilds the links table (the v3 pattern) to add the columns, a coarse CHECK and a backfill, then recreates the append-only triggers.

**Tech Stack:** Python 3.11+, stdlib only, SQLite, pytest, ruff, mypy.

**Spec:** `examples/LISE_SPEC.md` §7.3 L2 row and §7.7 item 7 (the v5 decision); `docs/superpowers/plans/2026-11-27-l2-graph-producer.md` "Out of scope".

## Global Constraints

- stdlib only; no new runtime dependency.
- `SCHEMA_VERSION = 5`; migrations are idempotent, ordered, and upgrade an existing DB in one transaction; a DB newer than the code is refused with `SchemaError`.
- Append-only is not weakened: no UPDATE/DELETE on `corpus_links`, ever; a closed edge is a new version.
- Provenance rules stay: a new edge still needs non-empty `justification` and `source`.
- Day granularity is `YYYY-MM-DD`; NULL means unknown. `valid_to` NULL means still open.
- Public signatures change only where this plan says so; `CONTRACT.md` is updated in the same increment.
- Commits: conventional commits, English.
- Verification before any "done": `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`.

## Review Focus

- **A paper with no usable `published_at`** (empty, `"2026"`, `"in press"`): the edge must be written with `valid_from = NULL`, never today's date and never a crash.
- **Closing an edge twice**: the second close must be a no-op, not version 3 of the same edge.
- **as-of on the boundary days**: an edge valid `2020-01-01..2020-06-30` is visible on 2020-01-01 and on 2020-06-29, and gone on 2020-06-30 (half-open interval).
- **An undated edge under as-of**: `valid_from IS NULL` must not appear in any historical slice — that is the same anti-leak rule as `published_before`; it stays visible only in an unfiltered `links_of()`.
- **A v4 database with edges written before `source` existed**: backfill must find the paper through `claim_of`, not silently leave everything NULL.
- **Malformed bound**: `2026-13-01` and `2026-1-1` are refused with `ValidationError` before SQLite sees them.

---

### Task 1: Schema v5 — columns, backfill, triggers

**Files:**
- Modify: `src/lise/kernel.py` (`SCHEMA_VERSION`, a `V5_STATEMENTS` tuple, registration in the migration map)
- Test: `tests/test_kernel.py` (or `tests/test_store.py` if the fixture lives there)

**Interfaces:**
- Produces: `corpus_links.valid_from TEXT`, `corpus_links.valid_to TEXT` (both nullable, `YYYY-MM-DD`); `SCHEMA_VERSION == 5`.

- [ ] **Step 1: Write the failing tests**

```python
def test_v5_adds_temporal_bounds_and_backfills_from_the_source_paper(tmp_path):
    db = tmp_path / "corpus.db"
    with SqliteKernel(db) as kernel:                      # fresh DB is v5
        assert kernel.schema_version == 5
    # build a v4-shaped DB by hand is not needed: write through the v5 API,
    # then assert the columns exist and are null until a producer sets them.
    ...
```

Pin at least: fresh DB reports 5 and has both columns; an edge inserted with `valid_from='2020-01-01'` reads back; `INSERT` with `valid_from='2026-1-1'` raises `sqlite3.IntegrityError` (CHECK); the append-only triggers still refuse UPDATE and DELETE after the rebuild; upgrading a v4 DB keeps every row and fills `claim_of`/`mentions` `valid_from` from the paper's `published_at`, leaving NULL where the paper has none.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_kernel.py -q -k v5`
Expected: FAIL (no such column / schema 4).

- [ ] **Step 3: Implement the migration**

In `kernel.py`: bump `SCHEMA_VERSION` to 5 and add `V5_STATEMENTS`:

```python
V5_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE corpus_links_v5 (
  src_id TEXT NOT NULL REFERENCES corpus_entities(id),
  dst_id TEXT NOT NULL REFERENCES corpus_entities(id),
  rel TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  reviewer_id TEXT NOT NULL DEFAULT 'agent',
  run_id TEXT,
  created_at TEXT NOT NULL,
  justification TEXT,
  source TEXT,
  resolve_method TEXT,
  valid_from TEXT CHECK (valid_from IS NULL OR valid_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  valid_to TEXT CHECK (valid_to IS NULL OR valid_to GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
  PRIMARY KEY (src_id, dst_id, rel, version),
  CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from)
)""",
    # copy every row; date it from the paper the edge points at, else from the
    # claim's claim_of paper (legacy rows predate the source column)
    """INSERT INTO corpus_links_v5 (...)
SELECT ..., COALESCE(
  (SELECT p.published_at FROM corpus_entities AS p WHERE p.id = l.source),
  (SELECT p.published_at FROM corpus_links AS co JOIN corpus_entities AS p ON p.id = co.dst_id
     WHERE co.src_id = l.src_id AND co.rel = 'claim_of'),
  CASE WHEN l.rel = 'claim_of'
       THEN (SELECT p.published_at FROM corpus_entities AS p WHERE p.id = l.src_id) END
) ... FROM corpus_links AS l""",
    "DROP TABLE corpus_links",
    "ALTER TABLE corpus_links_v5 RENAME TO corpus_links",
    # recreate idx_corpus_links_dst and all four triggers from V3/V4 verbatim
)
```

Recreate exactly: `idx_corpus_links_dst`, `corpus_links_no_update`, `corpus_links_no_delete`, `corpus_links_no_duplicate_version`, `corpus_links_require_provenance`.

- [ ] **Step 4: Run the whole suite**

Run: `uv run pytest tests/ -q`
Expected: PASS. Fix every red test, including ones the new column surfaces.

- [ ] **Step 5: Commit**

```bash
git add src/lise/kernel.py tests/test_kernel.py
git commit -m "feat(store): add schema v5 temporal bounds on links"
```

---

### Task 2: Store and service — write, close, slice

**Files:**
- Modify: `src/lise/store.py` (`Link`, `_as_link`, `link`, `links_of`, `links_to`, `link_versions`, a `_day` validator)
- Modify: `src/lise/service.py` (`link_mention`, `attach_claim`, a new `expire_edges_of`)
- Test: `tests/test_store.py`, `tests/test_service.py`, `tests/test_extract.py`

**Interfaces:**
- Consumes: `corpus_links.valid_from/valid_to` from Task 1.
- Produces:
  - `Link.valid_from: str | None`, `Link.valid_to: str | None`
  - `CorpusStore.link(..., valid_from: str | None = None, valid_to: str | None = None)`
  - `CorpusStore.links_of(entity_id, *, rel=None, as_of: str | None = None)`, same for `links_to`; with `as_of`, only dated edges are returned (`valid_from IS NOT NULL AND valid_from <= as_of` and `valid_to IS NULL OR valid_to > as_of`)
  - `service.expire_edges_of(store, paper_id, *, day: str, session_id: str, run_id: str | None = None) -> int`

- [ ] **Step 1: Write the failing tests**

Pin at least: `link()` stores the bounds and `links_of` returns them; changing only `valid_to` appends version 2 and `link_versions` keeps version 1 with `valid_to IS NULL`; `link()` raises `ValidationError` for `2026-13-01`, `2026-1-1`, and `valid_to < valid_from`; `links_of(as_of='2020-06-30')` hides an edge closed on that day while `as_of='2020-06-29'` shows it; an edge with `valid_from IS NULL` is hidden by `as_of` but returned without it; `link_mention` dates the edge from the paper's `published_at` and leaves NULL when the paper has none; `attach_claim` and `add_evidence` date their edges the same way; `expire_edges_of` closes every latest edge the paper asserted, is idempotent, reports provenance-less legacy edges in the audit detail instead of skipping them silently, and `as_of` past the day no longer returns the closed edges.

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_store.py tests/test_service.py -q -k "valid or as_of or expire"`
Expected: FAIL (TypeError: unexpected keyword / no attribute).

- [ ] **Step 3: Implement**

`_day(value)` mirrors `_check_published_before`: `None` passes through, otherwise `len == 10` and `date.fromisoformat` must succeed, else `ValidationError`. In `link()`, validate both bounds, include them in the same-state comparison, and insert them. In `links_of/links_to`, add `as_of` to the SQL after `_LATEST_VERSION`: `AND l.valid_from IS NOT NULL AND l.valid_from <= ?` and `AND (l.valid_to IS NULL OR l.valid_to > ?)` — an undated edge is not part of a historical slice. Promote the day normalizer to `models.published_day(payload)` and use it in `link_mention`, `attach_claim` and `add_evidence`. `expire_edges_of` walks `links_to(paper_id)` and `links_of(claim)` of that paper's claims, and re-asserts each latest edge with `valid_to=day`, the caller's `run_id` and the same justification/source/confidence/reviewer/resolve_method, so `link()` appends a version; a provenance-less legacy edge is counted in the audit detail instead of being skipped silently; return the number of edges closed.

- [ ] **Step 4: Run the whole suite**

Run: `uv run pytest tests/ -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lise/store.py src/lise/service.py tests/test_store.py tests/test_service.py tests/test_extract.py
git commit -m "feat(service): date edges from their paper and close them on expiry"
```

---

### Task 3: Contract, spec, README, version

**Files:**
- Modify: `CONTRACT.md`, `examples/LISE_SPEC.md`, `README.md`, `pyproject.toml`, `uv.lock`, `src/lise/__init__.py`

- [ ] **Step 1: Update the contract**

Header: version `0.7.0`, schema `5`. In `lise.store`: document `Link.valid_from/valid_to`, the `link()` parameters, the `as_of` half-open semantics, and the `_day` refusal. In `lise.service`: document `expire_edges_of` and that `link_mention`/`attach_claim` date edges from `published_at`. In the provenance rules: temporal bounds are never rewritten in place (a close is a new version), and an unknown `published_at` yields NULL, not today.

- [ ] **Step 2: Update the spec and README**

`examples/LISE_SPEC.md`: §7.3 L2 row moves temporal bounds from "missing" to "done" with the exact semantics; §7.7 item 7 records the v5 increment; the status line and test count are refreshed from `uv run pytest tests/ -q`. `README.md`: version `0.7.0`, schema v5, one bullet for temporal bounds.

- [ ] **Step 3: Bump the version**

`pyproject.toml` and `src/lise/__init__.py` to `0.7.0`; `UV_CACHE_DIR="$PWD/.uv-cache" uv lock --offline`.

- [ ] **Step 4: Verify and commit**

Run: `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`

```bash
git add CONTRACT.md examples/LISE_SPEC.md README.md pyproject.toml uv.lock src/lise/__init__.py
git commit -m "docs(contract): publish schema v5 temporal bounds"
```

---

## Out of scope (recorded, not done)

- **Entity-level `valid_from/valid_to`** (the product spec's unified node schema): an entity node is a canonical concept, not an assertion; nothing in ingest supplies its lifetime. Edge bounds are what L5 temporal held-out slices.
- **Automatic retraction wiring in `lise.ingest`**: `expire_edges_of` is the seam; the L0 retraction path calls it in a later increment.
- **Replacement semantics** (a newer claim superseding an older one): the resolver owns it; v5 only makes closing expressible.
- **CLI `--as-of` flags**: the store/service API is the contract; a flag lands with the first consumer.
- **Indexes on `valid_from/valid_to`**: measure before adding; the as-of filter is applied to the latest-version scan, which is already indexed by `idx_corpus_links_dst`.
