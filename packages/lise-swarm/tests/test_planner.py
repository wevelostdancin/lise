"""Planner and Tier0: deterministic plan, one coverage query per pool."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Paper, ValidationError
from lise.service import attach_paper
from lise.store import CoverageRecord
from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.models import ResearchQuery
from lise_swarm.planner import QueryPlanner, Tier0Selector

TEXT = (
    "Methods: mice received a ketogenic diet.\n"
    "Results: ketogenic diet reduced tumour volume to 140 mm3.\n"
)


def _paper(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    *,
    doi: str,
    year: int = 2020,
    retracted: bool = False,
    text: str = TEXT,
) -> str:
    return attach_paper(
        kernel,
        Paper(
            title=f"Study {doi}",
            authors=("A",),
            year=year,
            doi=doi,
            published_at=f"{year}-01-01",
            allowed_use="open",
            license="cc-by",
            is_retracted=retracted,
            retraction_checked_at="2026-01-01" if retracted else None,
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )


def _coverage(kernel: SqliteKernel, paper_id: str, kind: str) -> None:
    paper = kernel.corpus().get(paper_id)
    assert paper is not None
    kernel.corpus().record_coverage(
        CoverageRecord(
            paper_id=paper_id,
            artifact_sha256=str(paper.payload["artifact_sha256"]),
            pass_kind=kind,
            scope_key="full" if kind == "canonical_fulltext" else "abstract",
            domain="biomed",
            schema_sha256="schema",
            prompt_version="prompt",
            model="fake",
            claims_written=1,
        )
    )


def test_plan_is_deterministic_and_drops_question_words() -> None:
    planner = QueryPlanner()
    query = ResearchQuery("Does the ketogenic diet reduce tumour volume?", year_from=2000)
    first = planner.build(query)
    second = planner.build(query)
    assert first == second
    assert {"ketogenic", "diet", "reduce", "tumour", "volume"} <= set(first.terms)
    assert "does" not in first.terms
    assert first.domain == "biomed"
    assert any("biomed" in item for item in first.inclusion)
    assert first.exclusion
    with pytest.raises(ValidationError, match="question"):
        planner.build(ResearchQuery("   "))


def test_plan_expands_a_term_through_the_ontology(tmp_path: Path) -> None:
    terms = tmp_path / "terms.json"
    terms.write_text(
        json.dumps(
            {
                "ontology": "test",
                "terms": [
                    {"curie": "TST:1", "label": "tumour", "synonyms": ["tumor"], "ontology": "TST"}
                ],
            }
        )
    )
    db = tmp_path / "ontology.db"
    build_ontology([terms], db)
    with OntologyGrounder(db) as grounder:
        plan = QueryPlanner().build(ResearchQuery("tumor growth"), grounder=grounder)
    assert plan.entities == ("TST:1",)
    assert "tumour" in plan.terms


def test_tier0_splits_by_memory_and_records_reasons(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    with SqliteKernel(tmp_path / "swarm.db") as kernel:
        covered = _paper(kernel, artifacts, doi="10.1/covered")
        abstract = _paper(kernel, artifacts, doi="10.1/abstract")
        fresh = _paper(kernel, artifacts, doi="10.1/fresh")
        retracted = _paper(kernel, artifacts, doi="10.1/retracted", retracted=True)
        old = _paper(kernel, artifacts, doi="10.1/old", year=1990)
        _coverage(kernel, covered, "canonical_fulltext")
        _coverage(kernel, abstract, "abstract_triage")
        split = Tier0Selector(kernel.corpus()).split(
            [covered, abstract, fresh, retracted, old], year_from=2000
        )
        assert split.covered == (covered,)
        assert split.abstract_only == (abstract,)
        assert split.fresh == (fresh,)
        assert set(split.deep_read) == {abstract, fresh}
        assert split.excluded_retracted == (retracted,)
        assert split.excluded_year == (old,)
        stages = {(entry.paper_id, entry.stage) for entry in split.decisions}
        assert (retracted, "excluded_retracted") in stages
        assert (old, "excluded_year") in stages
        assert (covered, "excluded_covered") in stages


def test_tier0_finds_zoom_candidates_in_covered_papers(tmp_path: Path) -> None:
    artifacts = InMemoryArtifactStore()
    with SqliteKernel(tmp_path / "swarm.db") as kernel:
        covered = _paper(kernel, artifacts, doi="10.1/zoom")
        _coverage(kernel, covered, "canonical_fulltext")
        start = TEXT.index("ketogenic diet reduced tumour volume to 140 mm3")
        body = "ketogenic diet reduced tumour volume to 140 mm3"
        kernel.corpus().index_paper_blocks(
            covered, [("Table 1", "table", start, start + len(body), body)]
        )
        split = Tier0Selector(kernel.corpus()).split([covered], zoom_terms=["volume", "140"])
        assert split.zoom_candidates == ((covered, "Table 1"),)


def test_tier0_never_zooms_a_block_twice(tmp_path: Path) -> None:
    """A section read in an earlier run is memory, like a deep read."""
    from lise.store import CoverageRecord

    artifacts = InMemoryArtifactStore()
    with SqliteKernel(tmp_path / "swarm.db") as kernel:
        covered = _paper(kernel, artifacts, doi="10.1/zoom-twice")
        _coverage(kernel, covered, "canonical_fulltext")
        body = "ketogenic diet reduced tumour volume to 140 mm3"
        start = TEXT.index(body)
        kernel.corpus().index_paper_blocks(
            covered, [("Table 1", "table", start, start + len(body), body)]
        )
        selector = Tier0Selector(kernel.corpus())
        first = selector.split([covered], zoom_terms=["volume", "140"])
        assert first.zoom_candidates == ((covered, "Table 1"),)

        entity = kernel.corpus().get(covered)
        kernel.corpus().record_coverage(
            CoverageRecord(
                paper_id=covered,
                artifact_sha256=str(entity.payload["artifact_sha256"]),
                pass_kind="section_zoom",
                scope_key="Table 1",
                domain="biomed",
                schema_sha256="schema",
                prompt_version="prompt",
                model="fake",
                claims_written=1,
            )
        )
        second = selector.split([covered], zoom_terms=["volume", "140"])
        assert second.zoom_candidates == ()
