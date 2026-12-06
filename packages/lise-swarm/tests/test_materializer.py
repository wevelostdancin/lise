"""The lake bridge: candidates become papers with verifiable text."""

from __future__ import annotations

from pathlib import Path

from lise.service import paper_text
from lise_lake.retriever import CandidateWork
from lise_swarm.materializer import LakeMaterializer

REPO = Path(__file__).resolve().parents[3]
JATS = REPO / "tests" / "fixtures" / "jats_article.xml"


def _candidate(work_id: str, **extra: object) -> CandidateWork:
    row: dict[str, object] = {
        "work_id": work_id,
        "identifiers": {"doi": f"10.1000/{work_id.lower()}"},
        "title": f"Study {work_id}",
        "abstract": f"Abstract of {work_id}: the diet reduced tumour volume.",
        "year": 2020,
        "published_day": "2020-01-01",
        "is_oa": True,
        "license": "cc-by",
        "is_retracted": False,
        "cited_by_count": 1,
        "best_quartile_rank": "",
        "oa_body_uri": "",
        "retrieval_sources": ("bm25",),
        "rrf_score": 0.1,
    }
    row.update(extra)
    return CandidateWork(**row)  # type: ignore[arg-type]


def _text(kernel, artifacts, paper_id: str) -> str | None:
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    return paper_text(kernel, entity, artifact_store=artifacts)


def test_an_abstract_only_candidate_becomes_a_citable_paper(kernel, artifacts) -> None:
    materializer = LakeMaterializer(kernel, artifacts)
    report = materializer.materialize_candidates([_candidate("W1")])

    assert report.created == 1
    assert report.abstracts == 1
    assert report.fulltexts == 0
    paper_id = report.papers["W1"]
    assert _text(kernel, artifacts, paper_id) == _candidate("W1").abstract
    assert kernel.corpus().get(paper_id).payload["license"] == "cc-by"


def test_an_open_jats_body_is_parsed_into_a_full_text(kernel, artifacts, tmp_path) -> None:
    (tmp_path / "work.xml").write_bytes(JATS.read_bytes())
    candidate = _candidate("W2", oa_body_uri="https://example.test/oa/work.xml")
    materializer = LakeMaterializer(kernel, artifacts, fulltext_root=tmp_path)
    report = materializer.materialize_candidates([candidate])

    assert report.fulltexts == 1
    assert report.abstracts == 0
    paper_id = report.papers["W2"]
    text = _text(kernel, artifacts, paper_id)
    assert text is not None
    assert len(text) > len(candidate.abstract)
    paper = kernel.corpus().get(paper_id)
    assert paper is not None
    assert paper.payload["artifact_map_sha256"]
    hits = kernel.corpus().search_paper_blocks("ROCK", paper_ids=[paper_id])
    assert hits, "the offset map must reach paper_blocks"


def test_a_closed_license_is_refused_before_any_write(kernel, artifacts) -> None:
    candidate = _candidate("W3", license="all rights reserved", is_oa=False)
    report = LakeMaterializer(kernel, artifacts).materialize_candidates([candidate])

    assert report.created == 0
    assert report.papers == {}
    assert report.skipped and "license" in report.skipped[0].reason
    assert kernel.corpus().resolve_paper({"doi": "10.1000/w3"}) is None


def test_a_retracted_candidate_is_reported_not_written(kernel, artifacts) -> None:
    candidate = _candidate("W4", is_retracted=True)
    report = LakeMaterializer(kernel, artifacts).materialize_candidates([candidate])

    assert report.created == 0
    assert report.retracted == ("W4",)
    assert kernel.corpus().resolve_paper({"doi": "10.1000/w4"}) is None


def test_a_candidate_without_an_identifier_is_skipped_with_a_reason(kernel, artifacts) -> None:
    candidate = _candidate("W5", identifiers={})
    report = LakeMaterializer(kernel, artifacts).materialize_candidates([candidate])

    assert report.papers == {}
    assert report.skipped[0].reason == "no identifier"


def test_a_candidate_without_a_year_is_skipped_with_a_reason(kernel, artifacts) -> None:
    candidate = _candidate("W6", year=None, published_day="")
    report = LakeMaterializer(kernel, artifacts).materialize_candidates([candidate])

    assert report.papers == {}
    assert report.skipped[0].reason == "no publication year"


def test_an_existing_full_text_is_never_replaced_by_an_abstract(kernel, artifacts) -> None:
    from lise.models import Paper
    from lise.service import attach_paper

    full_text = "Results: the diet reduced tumour volume to 140 mm3.\n" * 30
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Known full text",
            authors=("A",),
            year=2020,
            doi="10.1000/w7",
            allowed_use="open",
            license="cc-by",
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=full_text,
    )
    report = LakeMaterializer(kernel, artifacts).materialize_candidates([_candidate("W7")])

    assert report.papers["W7"] == paper_id
    assert report.created == 0
    assert _text(kernel, artifacts, paper_id) == full_text


def test_a_second_pass_writes_nothing_and_returns_the_same_paper(kernel, artifacts) -> None:
    materializer = LakeMaterializer(kernel, artifacts)
    first = materializer.materialize_candidates([_candidate("W8")])
    second = materializer.materialize_candidates([_candidate("W8")])

    assert second.papers["W8"] == first.papers["W8"]
    assert second.created == 0
    assert kernel.corpus().count(kind="paper") == 1


def test_a_closed_licence_cannot_enrich_an_existing_paper(kernel, artifacts) -> None:
    from lise.models import Paper
    from lise.service import attach_paper

    paper_id = attach_paper(
        kernel,
        Paper(title="Known, no text", authors=("A",), year=2020, doi="10.1000/w9"),
        session_id="s1",
        artifact_store=artifacts,
    )
    report = LakeMaterializer(kernel, artifacts).materialize_candidates(
        [_candidate("W9", license="all rights reserved", is_oa=False)]
    )

    assert report.papers == {}
    assert report.skipped and "license" in report.skipped[0].reason
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    assert not entity.payload.get("artifact_sha256"), "a closed work must not become text"


def test_enrichment_never_invents_a_year(kernel, artifacts) -> None:
    from lise.models import Paper
    from lise.service import attach_paper

    paper_id = attach_paper(
        kernel,
        Paper(title="Known, no text", authors=("A",), year=2017, doi="10.1000/w10"),
        session_id="s1",
        artifact_store=artifacts,
    )
    report = LakeMaterializer(kernel, artifacts).materialize_candidates(
        [_candidate("W10", year=None, published_day="")]
    )

    assert report.papers == {}
    assert report.skipped[0].reason == "no publication year"
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    assert not entity.payload.get("artifact_sha256")
    assert entity.payload["year"] == 2017


def test_enrichment_counts_what_it_attached(kernel, artifacts) -> None:
    from lise.models import Paper
    from lise.service import attach_paper

    attach_paper(
        kernel,
        Paper(title="Known, no text", authors=("A",), year=2020, doi="10.1000/w11"),
        session_id="s1",
        artifact_store=artifacts,
    )
    report = LakeMaterializer(kernel, artifacts).materialize_candidates([_candidate("W11")])

    assert report.enriched == 1
    assert report.abstracts == 1
    assert report.fulltexts == 0
