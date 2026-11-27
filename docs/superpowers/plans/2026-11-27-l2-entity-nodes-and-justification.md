# Schema v4: canonical entity nodes and provenanced edges

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpower-subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** close L2 proper — canonical entity nodes with deterministic resolution, and every new edge carrying its own justification and source — on a schema that will not need a second retrofit when temporal bounds arrive.

**Architecture:** one migration bumps `SCHEMA_VERSION` to 4: a new sidecar index `corpus_entity_names(type, name, node_id)` makes label/alias resolution an indexed lookup, and `corpus_links` gains nullable `justification`, `source` and `resolve_method` columns. Legacy v3 edges keep NULL provenance (they were written before the rule existed); a `BEFORE INSERT` trigger refuses every new edge without justification and source. Entity nodes are ordinary `corpus_entities` rows of kind `entity`, so they reuse the append-only link table, FTS5 and the existing identity index. Resolution is deterministic only (CURIE, then unique normalized name); ambiguity is a human gate, never a silent merge. `valid_from`/`valid_to` are deliberately absent: their granularity is undecided, and a nullable column added now would outlive the decision it was supposed to serve.

**Tech Stack:** Python 3.11+, stdlib only, SQLite (WAL, `foreign_keys=ON`), pytest, ruff, mypy.

**Spec:** `examples/LISE_SPEC.md` §2 L2 (entities/edges schema), §7.3 L2 row, §7.7 item 3; `CONTRACT.md` (store, service, provenance, migration); `AGENTS.md` (provenance rules never weakened; migrations idempotent and versioned).

## Global Constraints

- Runtime dependencies stay empty; no new packages, no network in tests.
- `SCHEMA_VERSION = 4`; a newer database raises `SchemaError`; the migration runs inside one transaction and is idempotent on re-open.
- Every new rule gets a test; provenance rules are refusals, not warnings.
- Payload stays canonical JSON, at most `MAX_PAYLOAD_BYTES`; bulk data stays in artifacts.
- Conventional commits in English; `ruff check`, `ruff format --check`, `mypy src`, `pytest` green before each commit.

## Design rulings (recorded, not up for re-debate inside tasks)

1. **Entity nodes are `corpus_entities` rows with `kind = "entity"`**, not a separate table: `corpus_links` already has foreign keys to `corpus_entities(id)`, and a separate table would need a polymorphic FK or a parallel link table for `claim -> entity` edges. FTS5, `dedupe_key`, `get_many`, `list_entities(kind="entity")` and `lise show` then work without new plumbing.
2. **The name index is store-owned.** `add_entity` and `update_payload` write `corpus_entity_names` inside the same transaction as the payload, mirroring how `paper_identifiers` is kept in sync. A caller cannot create an entity whose names are not indexed.
3. **Resolution is deterministic only:** CURIE exact, then a unique normalized label/alias. Embedding candidates and LLM disambiguation are deferred. Ambiguity raises `EntityConflictError` carrying candidate ids (human gate). A CURIE is never assigned automatically to an existing un-CURIEd node: a human does that through `update_payload`, because a wrong merge is worse than a missing CURIE.
4. **Every new edge carries `justification` and `source`**, enforced by a database trigger. Legacy v3 rows keep NULLs and are reported as such; `citecheck(require_edge_provenance=True)` flags them, the default mode stays readable on migrated corpora.
5. **`valid_from`/`valid_to` are not added in v4.** The spec asks for temporal bounds on edges, but their granularity (publication date vs assertion validity vs ingestion time) is not decided; adding guess-shaped columns now would create dead schema. v5 adds them with the decision.
6. **Package version becomes 0.5.0** (schema 4): public signatures change (`link`, `add_evidence`), so the contract version and lock file move with it.

## Review Focus

- A v3 database with legacy links must open at v4, keep those links readable with `justification is None`, and refuse a new edge without provenance.
- A name collision must roll back the whole entity insert: neither the entity row nor earlier aliases may survive.
- A CURIE that matches one node while a name matches another is a human gate, not a merge and not a silent drop of the alias.
- `link()` must treat a changed justification/source/resolve_method as a new version, not as a no-op.
- Same name under different types (`gene` vs `disease`) stays two nodes; same name under one type is refused, not duplicated.

---

### Task 1: Schema v4 and provenanced edges

**Files:**
- Modify: `src/lise/kernel.py` (`SCHEMA_VERSION`, `V4_STATEMENTS`, `MIGRATIONS`)
- Modify: `src/lise/store.py` (`Link`, `_as_link`, `link`, protocol)
- Modify: `src/lise/service.py` (`attach_claim` link call, `add_evidence`, `_evidence_rows`)
- Test: `tests/test_kernel.py`, `tests/test_lineage.py`, `tests/test_store.py`, `tests/test_service.py`
- Mechanical test updates: every existing `store.link(...)` and `add_evidence(...)` call in `tests/` (50 call sites; find them with the grep tool)

**Interfaces:**
- Consumes: `V1_STATEMENTS`, `V2_STATEMENTS`, `V3_STATEMENTS`, `LiseStore.write_transaction`, existing `link()` versioning.
- Produces:
  - `SCHEMA_VERSION = 4`; `V4_STATEMENTS`; `MIGRATIONS[4] = V4_STATEMENTS`.
  - `Link(src_id, dst_id, rel, confidence, reviewer_id, created_at, version=1, run_id=None, justification=None, source=None, resolve_method=None)`.
  - `CorpusStore.link(src_id, dst_id, rel, *, justification: str, source: str, confidence: float = 1.0, reviewer_id: str = "agent", run_id: str | None = None, resolve_method: str | None = None) -> None`.
  - `add_evidence(..., justification: str, ...)` — required keyword-only; `source` is derived from the claim's `paper_id`.
  - `evidence_of(...)` rows gain `justification`, `source`, `resolve_method`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_kernel.py
def test_schema_version_is_four() -> None:
    assert SCHEMA_VERSION == 4
```

```python
# tests/test_lineage.py — a v3 database with one legacy link
def _v3_database(
    path: Path,
    rows: list[tuple[str, str, dict[str, object]]],
    links: list[tuple[str, str, str]] | None = None,
) -> None:
    """Build a schema v3 database the way lise 0.4 left it."""
    conn = sqlite3.connect(path)
    for statement in (*V1_STATEMENTS, *V2_STATEMENTS, *V3_STATEMENTS):
        if callable(statement):
            statement(conn)
        else:
            conn.execute(statement)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 3)")
    for entity_id, kind, payload in rows:
        conn.execute(
            "INSERT INTO corpus_entities"
            " (id, kind, topic_id, session_id, created_at, payload)"
            " VALUES (?, ?, NULL, 's1', '2026-01-01T00:00:00+00:00', ?)",
            (entity_id, kind, json.dumps(payload, sort_keys=True)),
        )
    for src_id, dst_id, rel in links or []:
        conn.execute(
            "INSERT INTO corpus_links"
            " (src_id, dst_id, rel, confidence, reviewer_id, created_at)"
            " VALUES (?, ?, ?, 1.0, 'agent', '2026-01-01T00:00:00+00:00')",
            (src_id, dst_id, rel),
        )
    conn.commit()
    conn.close()


def test_v3_database_upgrades_to_provenanced_edges(tmp_path: Path) -> None:
    path = tmp_path / "v3.db"
    _v3_database(
        path,
        [
            ("paper-1", "paper", {"title": "T", "authors": ["A"], "year": 2020, "pmid": "1"}),
            (
                "claim-1",
                "claim",
                {
                    "text": "C",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                },
            ),
        ],
        links=[("claim-1", "paper-1", "claim_of")],
    )
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        corpus = kernel.corpus()
        (legacy,) = corpus.links_of("claim-1")
        assert (legacy.version, legacy.justification, legacy.source) == (1, None, None)
        with pytest.raises(sqlite3.DatabaseError, match="requires non-empty justification and source"):
            with kernel.locked() as conn:
                conn.execute(
                    "INSERT INTO corpus_links"
                    " (src_id, dst_id, rel, version, confidence, reviewer_id, created_at)"
                    " VALUES ('claim-1', 'paper-1', 'claim_of', 2, 1.0, 'agent', 'now')"
                )
        corpus.link(
            "claim-1", "paper-1", "claim_of", justification="the quote", source="paper-1"
        )
        latest = corpus.links_of("claim-1")[0]
        assert (latest.version, latest.justification, latest.source) == (2, "the quote", "paper-1")
```

```python
# tests/test_store.py
def test_link_requires_justification_and_source(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = store.add_entity("hypothesis", canonical_payload("hypothesis", {"text": "H"}))
    claim = store.add_entity("claim", canonical_payload("claim", claim("C")))
    with pytest.raises(ValidationError, match="justification"):
        store.link(hypothesis, claim, "supports", justification="  ", source="paper-1")
    with pytest.raises(ValidationError, match="source"):
        store.link(hypothesis, claim, "supports", justification="why", source="")


def test_a_new_justification_is_a_new_version(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    hypothesis = store.add_entity("hypothesis", canonical_payload("hypothesis", {"text": "H"}))
    claim = store.add_entity("claim", canonical_payload("claim", claim("C")))
    store.link(hypothesis, claim, "supports", justification="first", source="paper-1")
    store.link(hypothesis, claim, "supports", justification="second", source="paper-1")

    versions = store.link_versions(hypothesis, claim, "supports")
    assert [link.version for link in versions] == [1, 2]
    assert [link.justification for link in versions] == ["first", "second"]
```

```python
# tests/test_service.py
def _claim_and_hypothesis(kernel: SqliteKernel) -> tuple[str, str]:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    return hypothesis_id, claim_id


def test_add_evidence_requires_justification(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _claim_and_hypothesis(kernel)
    with pytest.raises(ValidationError, match="justification"):
        add_evidence(kernel, hypothesis_id, claim_id, justification="", session_id="s1")


def test_evidence_rows_carry_edge_provenance(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _claim_and_hypothesis(kernel)
    add_evidence(
        kernel, hypothesis_id, claim_id, justification="the trial supports it", session_id="s1"
    )
    (row,) = evidence_of(kernel, hypothesis_id)
    paper_id = kernel.corpus().get(claim_id).payload["paper_id"]
    assert row["justification"] == "the trial supports it"
    assert row["source"] == paper_id
    assert row["resolve_method"] is None
```

**Mechanical update rule for existing tests:** every existing `add_evidence(...)` call gains `justification="<a short honest sentence>"`; every existing `store.link(...)` call gains `justification="<text>"` and `source="<text>"`. Do not weaken any assertion; only satisfy the new required arguments. The grep tool with pattern `add_evidence\(|\.link\(` over `tests/` lists all call sites.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_kernel.py tests/test_store.py tests/test_service.py tests/test_lineage.py -q`
Expected: FAIL — `SCHEMA_VERSION == 3`, `TypeError: link() missing 2 required keyword-only arguments`, `TypeError: add_evidence() missing ... justification`.

- [ ] **Step 3: Add the v4 migration to `kernel.py`**

```python
SCHEMA_VERSION = 4

V4_STATEMENTS: tuple[MigrationStep, ...] = (
    """CREATE TABLE IF NOT EXISTS corpus_entity_names (
  type TEXT NOT NULL,
  name TEXT NOT NULL,
  node_id TEXT NOT NULL REFERENCES corpus_entities(id),
  created_at TEXT NOT NULL,
  PRIMARY KEY (type, name)
)""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entity_names_node ON corpus_entity_names (node_id)",
    "ALTER TABLE corpus_links ADD COLUMN justification TEXT",
    "ALTER TABLE corpus_links ADD COLUMN source TEXT",
    "ALTER TABLE corpus_links ADD COLUMN resolve_method TEXT",
    """CREATE TRIGGER IF NOT EXISTS corpus_links_require_provenance
BEFORE INSERT ON corpus_links
WHEN NEW.justification IS NULL OR trim(NEW.justification) = ''
  OR NEW.source IS NULL OR trim(NEW.source) = ''
BEGIN
  SELECT RAISE(ABORT, 'corpus_links requires non-empty justification and source');
END""",
)

MIGRATIONS[4] = V4_STATEMENTS
```

No table rebuild and no backfill: legacy rows keep NULL provenance, the trigger fires only on INSERT. `ALTER TABLE ... ADD COLUMN` is metadata-only in SQLite, so opening a large v3 corpus stays O(1).

- [ ] **Step 4: Carry provenance through `store.Link` and `store.link`**

Add the three fields to `Link` (defaults `None`) and to `_as_link`. In `link()`: strip and validate `justification` (non-empty, at most 2000 characters) and `source` (non-empty, at most 200 characters) before opening the transaction; include both plus `resolve_method` in the state-equality check that decides whether a version is appended; insert all three columns. Keep the existing confidence check first.

- [ ] **Step 5: Pass provenance from the service layer**

`attach_claim`: `corpus.link(entity_id, claim.paper_id, REL_CLAIM_PAPER, justification=claim.quote, source=claim.paper_id, run_id=run_id)`.
`add_evidence`: new required keyword-only `justification: str`; validate non-empty; derive `source = claim.payload["paper_id"]`; pass both to `corpus.link`; include `justification` in the returned dict.
`_evidence_rows`: add `"justification": link.justification`, `"source": link.source`, `"resolve_method": link.resolve_method`.

- [ ] **Step 6: Update the mechanical call sites and run the full suite**

Run: `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`
Expected: PASS, 0 failures.

- [ ] **Step 7: Commit**

```bash
git add src/lise/kernel.py src/lise/store.py src/lise/service.py tests/
git commit -m "feat(store): require justification and source on every new edge"
```

---

### Task 2: Entity model, CURIE and name normalization

**Files:**
- Modify: `src/lise/models.py`
- Test: `tests/test_models.py`

**Interfaces:**
- Consumes: `_text`, `_lineage`, `ValidationError`, `ENTITY_MODELS`, `_VALIDATORS`, `identity_key`.
- Produces:
  - `ENTITY_TYPES: frozenset[str]` = `{"gene", "protein", "chemical", "disease", "phenotype", "pathway", "cell_type", "anatomy", "organism", "dataset", "concept"}`.
  - `RESOLVE_METHODS: frozenset[str]` = `{"curie", "label", "alias", "manual"}`.
  - `MAX_ENTITY_NAME_CHARS = 200`, `MAX_ENTITY_ALIASES = 16`, `MAX_CURIE_CHARS = 128`, `MAX_ENTITY_SOURCE_CHARS = 200`.
  - `EntityNode(type: str, label: str, curie: str | None = None, aliases: tuple[str, ...] = (), source: str = "manual", license: str = "", lineage: Lineage | None = None)`.
  - `normalize_entity_name(value: str) -> str` — NFKC, whitespace collapsed, casefolded, stripped; empty input raises `ValidationError`.
  - `normalize_curie(value: str) -> str` — NFKC, optional `https://identifiers.org/` prefix removed, prefix uppercased, local reference case preserved, duplicate prefix collapsed; anything without `PREFIX:REF` raises `ValidationError`.
  - `canonical_entity_names(payload: Mapping[str, Any]) -> tuple[str, ...]` — normalized `(label, *aliases)`, deduplicated in order, label first.
  - `EntityKind` gains `"entity"`; `identity_key("entity", payload)` is `f"entity:{type}:{curie}"` when a CURIE is present and `None` otherwise.

- [ ] **Step 1: Write the failing tests**

```python
def test_entity_name_normalization_keeps_internal_punctuation() -> None:
    assert normalize_entity_name("  TP53  ") == "tp53"
    assert normalize_entity_name("IL-6") != normalize_entity_name("IL6")
    assert normalize_entity_name("β-catenin") == normalize_entity_name("β-CATENIN")


def test_curie_normalization_uppercases_the_prefix_only() -> None:
    assert normalize_curie("hgnc:11998") == "HGNC:11998"
    assert normalize_curie("https://identifiers.org/HGNC:11998") == "HGNC:11998"
    assert normalize_curie("HGNC:HGNC:11998") == "HGNC:11998"
    with pytest.raises(ValidationError, match="curie"):
        normalize_curie("not-a-curie")


def test_entity_payload_dedupes_aliases_and_drops_the_label() -> None:
    body = canonical_payload(
        "entity",
        {"type": "gene", "label": "TP53", "aliases": ["p53", "P53", " TP53 "]},
    )
    assert body["aliases"] == ["p53"]
    assert body["source"] == "manual"


def test_entity_payload_requires_a_known_type_and_a_label() -> None:
    with pytest.raises(ValidationError, match="unknown entity type"):
        canonical_payload("entity", {"type": "starship", "label": "X"})
    with pytest.raises(ValidationError, match="label"):
        canonical_payload("entity", {"type": "gene", "label": "   "})


def test_entity_payload_refuses_more_than_sixteen_aliases() -> None:
    aliases = [f"alias-{index}" for index in range(MAX_ENTITY_ALIASES + 1)]
    with pytest.raises(ValidationError, match="aliases"):
        canonical_payload("entity", {"type": "gene", "label": "X", "aliases": aliases})


def test_entity_identity_is_the_curie_only() -> None:
    assert identity_key("entity", {"type": "gene", "curie": "HGNC:11998"}) == (
        "entity:gene:HGNC:11998"
    )
    assert identity_key("entity", {"type": "gene", "label": "TP53"}) is None


def test_canonical_entity_names_are_normalized_and_ordered() -> None:
    body = canonical_payload(
        "entity", {"type": "gene", "label": "TP53", "aliases": ["p53", "TRP53"]}
    )
    assert canonical_entity_names(body) == ("tp53", "p53", "trp53")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_models.py -q -k entity`
Expected: FAIL — `ImportError`/`AttributeError` for the new names; unknown kind `entity`.

- [ ] **Step 3: Implement the model and normalizers**

Add the constants, `EntityNode`, the two normalizers and `canonical_entity_names`; register `EntityNode` in `ENTITY_MODELS` and `_validate_entity` in `_VALIDATORS`. Validation: `type` must be in `ENTITY_TYPES` (casefolded before the check); `label` is `_text(..., limit=MAX_ENTITY_NAME_CHARS)`; `curie` is optional and normalized through `normalize_curie`; `aliases` is a list/tuple of strings, each `_text(..., limit=MAX_ENTITY_NAME_CHARS)`, deduplicated by normalized form, the label dropped, at most `MAX_ENTITY_ALIASES` after dedupe (more input than the cap is a refusal); `source` is a non-empty string up to `MAX_ENTITY_SOURCE_CHARS`; `license` is a string up to 200 characters; `lineage` goes through `_lineage`. Return aliases as a JSON list and keep `curie` `None` when absent. Add `identity_key` branch and export every new name in `__all__`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_models.py -q && uv run pytest tests/ -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lise/models.py tests/test_models.py
git commit -m "feat(models): add canonical entity nodes and name normalization"
```

---

### Task 3: Store name index and entity payload sync

**Files:**
- Modify: `src/lise/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `canonical_entity_names`, `DuplicateKeyError`, `_now`, the `corpus_entity_names` table from Task 1.
- Produces:
  - `CorpusStore.find_entities_by_names(entity_type: str, names: Sequence[str]) -> dict[str, str]` — normalized name -> node id, only names that exist.
  - `CorpusStore.names_of_entity(node_id: str) -> list[str]` — normalized names owned by one node, sorted.
  - `add_entity` indexes `canonical_entity_names(body)` for `kind == "entity"` inside the same transaction; a name owned by another node raises `DuplicateKeyError`.
  - `update_payload` for `kind == "entity"` replaces the node's name rows; a name owned by another node raises `ValidationError` naming the owner and leaves the transaction rolled back.
  - `update_payload` also keeps `dedupe_key` in sync for entities: it sets the column to `identity_key("entity", body)` even when that is `None`, so removing a CURIE clears the old key instead of leaving a stale one.

- [ ] **Step 1: Write the failing tests**

```python
def test_add_entity_registers_its_names(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    node = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    assert store.names_of_entity(node) == ["p53", "tp53"]
    assert store.find_entities_by_names("gene", ["tp53", "missing"]) == {"tp53": node}
    assert store.find_entities_by_names("disease", ["tp53"]) == {}


def test_the_same_name_is_refused_under_one_type(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "TP53"}))
    with pytest.raises(DuplicateKeyError, match="name"):
        store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "tp53"}))


def test_a_name_conflict_rolls_back_the_whole_entity(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "TP53"}))
    before = store.count(kind="entity")
    with pytest.raises(DuplicateKeyError):
        store.add_entity(
            "entity",
            canonical_payload(
                "entity", {"type": "gene", "label": "BRCA1", "aliases": ["tp53"]}
            ),
        )
    assert store.count(kind="entity") == before
    assert store.find_entities_by_names("gene", ["brca1"]) == {}


def test_update_payload_replaces_entity_names(kernel: SqliteKernel) -> None:
    store = SqliteCorpusStore(kernel)
    node = store.add_entity(
        "entity",
        canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["p53"]}),
    )
    store.update_payload(
        node, canonical_payload("entity", {"type": "gene", "label": "TP53", "aliases": ["TRP53"]})
    )
    assert store.names_of_entity(node) == ["tp53", "trp53"]
    store.add_entity("entity", canonical_payload("entity", {"type": "gene", "label": "p53"}))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_store.py -q -k entity`
Expected: FAIL — `AttributeError: ... names_of_entity`, and entity names are not indexed.

- [ ] **Step 3: Implement the index writes and reads**

Add a private `_write_entity_names(conn, node_id, entity_type, names)`: for each name, `SELECT node_id FROM corpus_entity_names WHERE type = ? AND name = ?`; if an owner exists and differs, raise `DuplicateKeyError(f"entity name {name!r} already belongs to {owner}") `; otherwise `INSERT ... ON CONFLICT(type, name) DO NOTHING`. Call it from `add_entity` after the entity insert when `kind == "entity"`. In `update_payload`, after the payload update, `DELETE FROM corpus_entity_names WHERE node_id = ?` and re-insert; on conflict raise `ValidationError(f"entity name {name!r} already belongs to {owner}") ` so the savepoint rolls back. Implement `find_entities_by_names` with one `IN (...)` query over normalized names (chunk at 500 like `get_many`), and `names_of_entity` with `ORDER BY name`. Add both to the `CorpusStore` protocol.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_store.py -q && uv run pytest tests/ -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lise/store.py tests/test_store.py
git commit -m "feat(store): index entity names and keep them in sync"
```

---

### Task 4: Deterministic resolution, entity attach and mention edges

**Files:**
- Modify: `src/lise/service.py`
- Modify: `src/lise/topics.py` (`COUNTER_KINDS`)
- Modify: `src/lise/cli.py` (`_cmd_list` shows the entity `label` in the body column)
- Test: `tests/test_entities.py` (new), `tests/test_service.py`, `tests/test_cli.py`, `tests/test_lineage.py`

**Interfaces:**
- Consumes: `EntityNode`, `ENTITY_TYPES`, `RESOLVE_METHODS`, `normalize_curie`, `normalize_entity_name`, `identity_key`, `find_entities_by_names`, `names_of_entity`, `update_payload`, Task 1's `link`.
- Produces:
  - `REL_CLAIM_ENTITY = "mentions"`.
  - `class EntityConflictError(ValidationError): candidates: tuple[str, ...]`.
  - `@dataclass(frozen=True) class EntityResolution: entity_id: str | None; method: str | None; candidates: tuple[str, ...]` — invariant: `entity_id is not None` means `candidates == ()`; `candidates` non-empty means human gate; both `None` and empty means no match.
  - `resolve_entity(store, *, entity_type: str, label: str, curie: str | None = None, aliases: Sequence[str] = ()) -> EntityResolution` — read-only.
  - `attach_entity(store, entity: EntityNode, *, session_id: str, topic_id: str | None = None, audit: str = "", lineage: Lineage | None = None, run_id: str | None = None) -> tuple[str, str]` — returns `(entity_id, method)`; method is `"curie"`, `"label"` or `"alias"` for an existing node and `"curie"`/`"label"` for a newly created one.
  - `link_mention(store, claim_id: str, entity_id: str, *, resolve_method: str, justification: str | None = None, confidence: float = 1.0, reviewer: str = "agent", session_id: str, audit: str = "", run_id: str | None = None) -> dict[str, Any]`.
  - `citecheck(..., require_edge_provenance: bool = False)`.
  - `COUNTER_KINDS["entity"] = "entities"`.

**Resolution table** (`S` = normalized label plus aliases; `A` = CURIE owner; `owners` = distinct nodes owning names in `S`):

| CURIE | owners | result |
|---|---|---|
| matches A | `{A}` or empty | `EntityResolution(A, "curie", ())` |
| matches A | any node B != A | `EntityResolution(None, None, sorted({A} | owners))` — human gate |
| no owner | non-empty | `EntityResolution(None, None, sorted(owners))` — a new CURIE never merges itself into an un-CURIEd node |
| absent | exactly one A | `EntityResolution(A, "label" if norm(label) is A's label else "alias", ())` |
| absent | more than one | `EntityResolution(None, None, sorted(owners))` — human gate |
| absent | empty | `EntityResolution(None, None, ())` — safe to create |

**Attach guard (added during implementation, ruling):** `resolve_entity` follows the table exactly, but `attach_entity` treats an alias-only match as a human gate when the incoming normalized label is not already a name of the matched node. A new label must not silently rename or absorb somebody else's node (`EntityConflictError` with `(node_id,)`). A caller that really means "this is a synonym" attaches the existing label, not a new one.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_entities.py
_QUOTE = "ROCK inhibition raised phagocytosis"


def _paper() -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid="pmid-paper")


def _claim(paper_id: str) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(812, 812 + len(_QUOTE)),
    )


def _claim_and_hypothesis(kernel: SqliteKernel) -> tuple[str, str]:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    return hypothesis_id, claim_id


def test_attach_entity_creates_then_reuses_by_label(kernel: SqliteKernel) -> None:
    node = EntityNode(type="gene", label="TP53", aliases=("p53",))
    first, method = attach_entity(kernel, node, session_id="s1")
    second, again = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    assert (first, method) == (second, "label")
    assert again == "label"
    assert kernel.corpus().names_of_entity(first) == ["p53", "tp53"]


def test_resolve_entity_finds_the_curie_and_reports_the_method(kernel: SqliteKernel) -> None:
    node, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
    )
    match = resolve_entity(kernel, entity_type="gene", label="tp53")
    assert (match.entity_id, match.method, match.candidates) == (node, "label", ())
    match = resolve_entity(kernel, entity_type="gene", label="whatever", curie="hgnc:11998")
    assert (match.entity_id, match.method) == (node, "curie")


def test_a_label_and_an_alias_that_point_at_two_nodes_are_a_human_gate(
    kernel: SqliteKernel,
) -> None:
    first, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    second, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")
    match = resolve_entity(kernel, entity_type="gene", label="TP53", aliases=["p53"])
    assert match.entity_id is None
    assert match.candidates == tuple(sorted((first, second)))
    with pytest.raises(EntityConflictError) as excinfo:
        attach_entity(
            kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
        )
    assert excinfo.value.candidates == tuple(sorted((first, second)))


def test_a_curie_that_matches_another_node_is_a_human_gate(kernel: SqliteKernel) -> None:
    first, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
    )
    second, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")
    match = resolve_entity(kernel, entity_type="gene", label="P53", curie="HGNC:11998")
    assert match.entity_id is None
    assert match.candidates == tuple(sorted((first, second)))


def test_a_new_curie_never_merges_into_a_known_label(kernel: SqliteKernel) -> None:
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    with pytest.raises(EntityConflictError) as excinfo:
        attach_entity(
            kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
        )
    assert excinfo.value.candidates == (node,)


def test_link_mention_writes_a_provenanced_mentions_edge(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    node, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    link_mention(kernel, claim_id, node, resolve_method=method, session_id="s1")
    (link,) = kernel.corpus().links_of(claim_id, rel="mentions")
    paper_id = kernel.corpus().get(claim_id).payload["paper_id"]
    assert (link.dst_id, link.resolve_method) == (node, "label")
    assert link.justification == _QUOTE
    assert link.source == paper_id


def test_link_mention_refuses_an_unknown_resolve_method(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    with pytest.raises(ValidationError, match="resolve_method"):
        link_mention(kernel, claim_id, node, resolve_method="vibes", session_id="s1")


# This one lives in tests/test_lineage.py, next to the existing _v3_database helper.
def test_citecheck_flags_a_legacy_edge_only_in_strict_mode(tmp_path: Path) -> None:
    path = tmp_path / "v3.db"
    _v3_database(
        path,
        [
            ("paper-1", "paper", {"title": "T", "authors": ["A"], "year": 2020, "pmid": "1"}),
            (
                "claim-1",
                "claim",
                {
                    "text": "C",
                    "paper_id": "paper-1",
                    "locator": "p.1",
                    "quote": "q",
                    "quote_offsets": [0, 1],
                    "citation_token": citation_token("paper-1", (0, 1), "q"),
                },
            ),
            ("hypothesis-1", "hypothesis", {"text": "H", "status": "open", "version": 1}),
        ],
        links=[("hypothesis-1", "claim-1", "supports")],
    )
    with SqliteKernel(path) as kernel:
        assert citecheck(kernel, "hypothesis-1").ok
        strict = citecheck(kernel, "hypothesis-1", require_edge_provenance=True)
        assert not strict.ok
        assert any("justification" in problem for problem in strict.problems)
        assert any("source" in problem for problem in strict.problems)
```

The v3 fixture must include the claim's `citation_token` (computed with `lise.models.citation_token`) so the default citecheck has no unrelated token problem.

Plus tests in `tests/test_entities.py`: enrichment accumulates aliases without overwriting the label; `update_payload` can assign a CURIE after the human gate (then resolution by CURIE works); attaching an entity with a colliding alias rolls back (count unchanged); `topics` counts `entities`; `link_mention` refuses a non-claim, a non-entity and a mismatched source.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_entities.py -q`
Expected: FAIL — `ImportError: cannot import name 'attach_entity'`.

- [ ] **Step 3: Implement resolution and attach**

Implement the table above in `resolve_entity` using `find_by_dedupe_key(f"entity:{type}:{curie}") ` and `find_entities_by_names`. `attach_entity` runs inside `store.write_transaction()`: validate through `canonical_payload`; resolve; on candidates raise `EntityConflictError` with them; on a match merge the payload (union of aliases deduplicated by `normalize_entity_name`, the incoming label appended as an alias when it differs, `source`/`license`/lineage filled only when the existing value is empty) and call `update_payload` only when the merged payload differs; on no match `add_entity(..., dedupe_key=identity_key("entity", body), run_id=run_id)`. Catch `DuplicateKeyError` from the write, re-run `resolve_entity`, and either return the winner or raise `EntityConflictError` — never leave the caller guessing. Audit every path.

- [ ] **Step 4: Implement `link_mention` and strict citecheck**

`link_mention` validates `resolve_method in RESOLVE_METHODS`, the claim kind and the entity kind, defaults `justification` to the claim's `quote`, derives `source` from the claim's `paper_id`, calls `corpus.link(..., rel=REL_CLAIM_ENTITY)` and audits. `citecheck` gains `require_edge_provenance`: when true, an evidence edge with no justification or no source is a problem; in both modes a non-NULL source that differs from the claim's paper id is a problem.

- [ ] **Step 5: Update the topic counters and run the full suite**

Add `"entity": "entities"` to `COUNTER_KINDS`; run `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`.
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/lise/service.py src/lise/topics.py src/lise/cli.py tests/test_entities.py tests/test_service.py tests/test_cli.py tests/test_lineage.py
git commit -m "feat(service): resolve entity nodes and justify mention edges"
```

---

### Task 5: Contract, spec and release metadata

**Files:**
- Modify: `CONTRACT.md`, `examples/LISE_SPEC.md`, `README.md`, `AGENTS.md`, `pyproject.toml`, `uv.lock`, `src/lise/__init__.py`

- [ ] **Step 1: Update the contract**

Header: version `0.5.0`, schema `4`.
`lise.models`: `EntityKind` gains `entity`; add `EntityNode`, `ENTITY_TYPES`, `RESOLVE_METHODS`, `MAX_ENTITY_NAME_CHARS`, `MAX_ENTITY_ALIASES`, `normalize_entity_name`, `normalize_curie`, `canonical_entity_names`; document that entity identity is the CURIE only and that names are normalized (NFKC, collapsed whitespace, casefold; punctuation preserved).
`lise.kernel`: `SCHEMA_VERSION = 4`; describe `corpus_entity_names` and the provenance columns/trigger in the migration section.
`lise.store`: `Link` gains `justification`/`source`/`resolve_method`; `link` requires justification and source; `find_entities_by_names`, `names_of_entity`; `update_payload` supports entity and re-indexes names.
`lise.service`: `REL_CLAIM_ENTITY`, `EntityConflictError`, `EntityResolution`, `resolve_entity`, `attach_entity`, `link_mention`, `add_evidence(justification=...) `, `citecheck(require_edge_provenance=...)`; `evidence_of` rows carry edge provenance.
Rules: every new edge carries a non-empty justification and source (DB trigger); a re-assertion with a different justification/source/resolve_method is a new version; legacy v3 edges keep NULL provenance and are never silently treated as justified; an ambiguous name or a CURIE/name mismatch raises `EntityConflictError` with candidates and is resolved by a human via `update_payload`; `valid_from`/`valid_to` are not in schema v4 because their granularity is undecided.

- [ ] **Step 2: Update the spec and README**

`examples/LISE_SPEC.md`: in §7.3 move the L2 row from ~15% to the implemented state (canonical entity nodes with deterministic resolution, justified edges, mention edges; temporal bounds and embedding resolution still missing) and add one item to §7.7 recording the L2 increment and the temporal deferral with its reason.
`README.md`: the version line becomes `0.5.0` with schema v4, and the feature list gains one bullet for canonical entity nodes + justified edges. `AGENTS.md`: the rule line `SCHEMA_VERSION = 3` becomes `SCHEMA_VERSION = 4`.

- [ ] **Step 3: Bump the version everywhere**

`pyproject.toml` and `src/lise/__init__.py` to `0.5.0`; run `UV_CACHE_DIR="$PWD/.uv-cache" uv lock --offline` and commit the refreshed `uv.lock` (only the project version should move). Export `EntityNode` from `lise/__init__.py`.

- [ ] **Step 4: Run the full verification and commit**

Run: `uv run pytest tests/ -q && uv run ruff check src tests && uv run ruff format --check src tests && uv run mypy src`
Expected: PASS.

```bash
git add CONTRACT.md examples/LISE_SPEC.md README.md pyproject.toml uv.lock src/lise/__init__.py
git commit -m "docs(contract): publish schema v4 entity nodes and provenanced edges"
```

---

## Out of scope (recorded, not done)

- **Temporal bounds `valid_from`/`valid_to`:** deferred until their granularity is decided; v4 adds no columns, so v5 can choose between publication time, assertion validity and ingestion time without carrying a dead guess.
- **Embedding/LLM entity resolution and external KG imports:** the deterministic stages land first; the spec's embedding-candidate stage and human gate over them come with the extractor that needs them.
- **Entity-to-entity and hypothesis-to-entity edges:** `mentions` is the only new relation; the schema already supports more, but no writer needs them yet.
- **`display_relation` and per-edge `license` from the spec's edge schema:** no reader uses them yet; adding them now would be unvalidated schema.
- **A merge API:** the human gate resolves conflicts through `update_payload`; a dedicated merge that rewrites links is a separate append-only problem.
- **CLI resolution command and benchmark:** entity resolution is a single indexed lookup and no design decision depends on measuring it; add a bench scenario when the graph crosses a million edges.

## Outcome (after implementation)

The increment landed as schema v4 and `lise 0.5.0`: 19 commits on `feat/l2-claim-graph`, 513 tests green, `ruff check` / `ruff format --check` / `mypy src` clean, final whole-branch review by Gemini 4 Argon: **READY TO MERGE**, 0 Critical / 0 Important.

What changed from the plan while implementing:

- **Attach guard.** The resolution table treats a unique alias match as a match, but `attach_entity` now refuses an alias-only match when the incoming label is new (`EntityConflictError` with `(node_id,)`): a new label must not silently rename or absorb somebody else's node. `resolve_entity` itself stays on the table. Recorded in Task 4 and in the contract.
- **Task 4 ran as 4a + 4b** (resolution/attach, then mentions/strict citecheck/topic/CLI) to keep each dispatch small; the split changed no interface.
- **Stored spelling.** The first models pass stored the normalized label and aliases; the review caught that display provenance was being lost. The payload now keeps the original spelling and only the name index/matching normalizes.
- **CLI parity.** `topics` needed its own `_COUNT_FIELDS["entity"]` (not just `topics.COUNTER_KINDS`) to print `entities=N`; the final review then asked for `check --require-edge-provenance` and a retraction guard in `link_mention`, both added.
- **No benchmark task.** Entity resolution is a single indexed lookup and no index/plan choice depended on measuring it; a bench scenario is deferred until the graph is large enough for the number to change a decision.

Known gaps, unchanged and deliberate: temporal bounds `valid_from`/`valid_to` (granularity undecided, no v4 columns), embedding/LLM resolution and external KG imports, entity-to-entity edges, `display_relation`/per-edge `license`, a dedicated merge API, and a CLI resolution command.
