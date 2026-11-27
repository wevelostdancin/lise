# v0.8 Contradiction & Scope Resolver Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpower-subagent-driven-development (recommended) or superpower-executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Answer "do these two papers actually contradict each other, or are they talking about different conditions?" with a deterministic, read-only matrix over a hypothesis's evidence edges and the claims' facets.

**Architecture:** A new module `lise.resolve` holds one pure function over the store: it reads the hypothesis's `supports`/`refutes`/`neutral` edges, loads the claims, and classifies every pair as `contradiction`, `scope_difference`, `supersession`, `insufficient_scope` or `agree`. Nothing is written, no schema change: the verdict is a read model, and a persisted verdict stays a later decision.

**Tech Stack:** Python 3.11+, stdlib only, SQLite (read only), pytest, ruff, mypy.

**Spec:** `examples/LISE_SPEC.md` §7.4.Б (the divergence matrix) and §7.3 L2 row ("нет разрешения противоречий"); `docs/superpowers/plans/2026-11-27-v5-temporal-bounds.md` (the bounds the supersession verdict uses).

## Global Constraints

- stdlib only; no new dependency; no schema change (`SCHEMA_VERSION` stays 5).
- Read-only: the resolver must not write, audit, or open a write transaction.
- Never guess: a missing facet is `insufficient_scope`, not a default value.
- Deterministic output: claims sorted by id, pairs sorted by (a, b), summary with all five verdict keys always present.
- Version becomes `0.8.0`; `CONTRACT.md` gains a `## lise.resolve` section and a `lise.cli` entry.
- Commits: conventional commits, English.
- Verification: `uv run pytest tests/ -q && uv run ruff check src tests bench && uv run ruff format --check src tests bench && uv run mypy src`.

## Review Focus

- **A hypothesis with one evidence edge**: no pairs, empty summary values, exit 0 — not a crash and not "no contradiction" claimed as a finding.
- **Claims without facets** (the current corpus): everything is `insufficient_scope`; the output must say which facets are missing.
- **A closed earlier edge vs an open later one**: that is `supersession`, not `contradiction` — the v5 bounds decide it.
- **Neutral evidence**: a `neutral` edge never turns a pair into a contradiction.
- **Non-hypothesis or unknown id**: `ValidationError` from the Python API, exit 1 from the CLI, never an empty matrix.

---

### Task 1: `lise.resolve.contradiction_matrix`

**Files:**
- Create: `src/lise/resolve.py`
- Test: `tests/test_resolve.py`

**Interfaces:**
- Consumes: `LiseStore`, `corpus.links_of(hypothesis_id)` (edges with `valid_from`/`valid_to`), `corpus.get(claim_id)`, `models.EVIDENCE_RELATIONS`.
- Produces:
  ```python
  def contradiction_matrix(store: LiseStore, hypothesis_id: str) -> dict[str, Any]
  ```
  with the shape:

  ```python
  {
    "hypothesis_id": str,
    "claims": [  # sorted by claim_id
      {"claim_id": str, "paper_id": str | None, "relation": str, "confidence": float,
       "valid_from": str | None, "valid_to": str | None,
       "facets": dict[str, str], "missing_facets": list[str]},
    ],
    "pairs": [  # sorted by (a, b), one entry per unordered pair
      {"a": str, "b": str, "verdict": str, "differs": list[str], "reason": str},
    ],
    "summary": {"contradiction": int, "scope_difference": int, "supersession": int,
                "insufficient_scope": int, "agree": int},
  }
  ```

- [ ] **Step 1: Write the failing tests**

Pin at least: two claims, identical facets, `direction` `increase` vs `decrease`, one `supports` one `refutes` -> `contradiction`; facets differing in `study_type` -> `scope_difference` with `differs == ["study_type"]`; an earlier closed edge vs a later open one -> `supersession`; claims without facets -> `insufficient_scope` with the missing keys named; both `supports` -> `agree`; `neutral` plus `refutes` -> `agree`; a one-edge hypothesis -> `pairs == []` and a summary of zeros; unknown and non-hypothesis ids -> `ValidationError`; determinism (two calls give the same JSON).

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_resolve.py -q`
Expected: FAIL (`ModuleNotFoundError: lise.resolve`).

- [ ] **Step 3: Implement `contradiction_matrix`**

Read the hypothesis and refuse a wrong kind. Load `links_of(hypothesis_id)` filtered by `EVIDENCE_RELATIONS`, then each `dst_id` claim. Classification order for a pair:
1. same relation, or either relation is `neutral` -> `agree`;
2. exactly one edge closed and the closed edge's `valid_from` is earlier than the open edge's -> `supersession`;
3. any comparable facet present in both and different -> `scope_difference`, `differs` = those keys (`system`, `intervention`, `outcome`, `study_type`);
4. any of `system`, `intervention`, `outcome`, `direction`, `study_type` missing in either claim -> `insufficient_scope` (`sample_size` is reported but never gates a verdict);
5. otherwise -> `contradiction` (same conditions, opposite evidence; the reason names both `direction` values).

`reason` is one short human sentence; never empty.

- [ ] **Step 4: Run the whole suite**

Run: `uv run pytest tests/ -q` (574 baseline + new). Fix everything red.

- [ ] **Step 5: Commit**

```bash
git add src/lise/resolve.py tests/test_resolve.py
git commit -m "feat(resolve): classify evidence pairs by scope, time and direction"
```

---

### Task 2: CLI, contract, spec, README, version

**Files:**
- Modify: `src/lise/cli.py`, `CONTRACT.md`, `examples/LISE_SPEC.md`, `README.md`, `pyproject.toml`, `uv.lock`, `src/lise/__init__.py`
- Test: `tests/test_cli.py`

- [ ] **Step 1: Add the CLI command**

`lise contradictions --hypothesis ID` prints the matrix as JSON (`ensure_ascii=False, indent=2, sort_keys=True`) and exits 1 with `contradictions: ...` on stderr for an unknown or non-hypothesis id. Register it next to `check`.

- [ ] **Step 2: Tests for the CLI**

Pin: a hypothesis with two conflicting claims prints the verdict and exits 0; an unknown id exits 1 and writes to stderr; output is valid JSON.

- [ ] **Step 3: Document and bump**

`CONTRACT.md`: version `0.8.0`, schema `5`, a `## lise.resolve` section with the signature, the five verdicts, the classification order and the "never guess" rule; a `lise.cli` entry for `contradictions`.
`examples/LISE_SPEC.md`: §7.3 L2 row says contradictions are now classified (scope/time/direction), §7.7 records the increment and what remains (facet extraction, then L5).
`README.md`: version `0.8.0`, one bullet.
`pyproject.toml` + `src/lise/__init__.py` -> `0.8.0`; `UV_CACHE_DIR="$PWD/.uv-cache" uv lock --offline`.

- [ ] **Step 4: Verify and commit**

Run the four commands from Global Constraints.

```bash
git add src/lise/cli.py tests/test_cli.py CONTRACT.md examples/LISE_SPEC.md README.md pyproject.toml uv.lock src/lise/__init__.py
git commit -m "docs(contract): publish the contradiction matrix"
```

---

## Out of scope (recorded, not done)

- **Persisting a verdict**: a `contradiction` entity kind with provenance and a human gate is a schema decision (v6); the read model comes first because nothing can judge yet.
- **Filling facets**: the LLM facet extractor (L3) is the next increment; until then the honest answer is `insufficient_scope`.
- **Embedding/LLM comparison of free-text facets**: deterministic equality on normalized strings only; `system` values are compared verbatim, and a near-miss is `scope_difference`, which a human reads.
- **Topic-wide matrices and `as_of`**: hypothesis scope only; a temporal slice of the matrix lands when L5 needs it.
