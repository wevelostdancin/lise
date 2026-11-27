"""Offline quality measurements over an existing corpus."""

from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.eval import ANSWER_STATES, citation_fidelity, retraction_free_rate, temporal_holdout
from lise.kernel import SqliteKernel
from lise.models import Claim, CorpusEntity, Paper, ValidationError, canonical_payload
from lise.service import (
    CITATION_OUTCOMES,
    add_evidence,
    attach_claim,
    attach_paper,
    create_hypothesis,
)
from lise.store import SqliteCorpusStore

_TEXT = "The result is clear. More words follow."
_QUOTE = "The result is clear"


def _attach_paper(
    kernel: SqliteKernel,
    title: str,
    *,
    published_at: str = "",
    artifacts: InMemoryArtifactStore | None = None,
) -> tuple[str, Paper]:
    paper = Paper(
        title=title,
        authors=("Ada",),
        year=2024,
        pmid=f"pmid-{title}",
        published_at=published_at,
    )
    paper_id = attach_paper(
        kernel,
        paper,
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=_TEXT if artifacts is not None else None,
    )
    return paper_id, paper


def _attach_claim(
    kernel: SqliteKernel, paper_id: str, artifacts: InMemoryArtifactStore | None = None
) -> str:
    return attach_claim(
        kernel,
        Claim(
            text=_QUOTE,
            paper_id=paper_id,
            locator="p. 1",
            quote=_QUOTE,
            quote_offsets=(0, len(_QUOTE)),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )


def _retract(kernel: SqliteKernel, paper_id: str, paper: Paper) -> None:
    body = canonical_payload(
        "paper",
        asdict(replace(paper, is_retracted=True, retraction_checked_at="2026-02-01T00:00:00Z")),
    )
    SqliteCorpusStore(kernel).update_payload(paper_id, body)


def test_answer_states_is_a_closed_vocabulary() -> None:
    assert ANSWER_STATES == ("clean", "unchecked", "exposed")


def test_citation_fidelity_counts_verified_and_retracted_claims(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    first, _ = _attach_paper(kernel, "First", artifacts=artifacts)
    second, second_paper = _attach_paper(kernel, "Second", artifacts=artifacts)
    one = _attach_claim(kernel, first, artifacts)
    two = _attach_claim(kernel, first, artifacts)
    three = _attach_claim(kernel, second, artifacts)
    _retract(kernel, second, second_paper)
    claims = [SqliteCorpusStore(kernel).get(ident) for ident in (one, two, three)]

    report = citation_fidelity(kernel, claims, artifact_store=artifacts)

    assert report["claims"] == 3
    assert report["papers"] == 2
    assert report["verified"] == {"numerator": 2, "denominator": 3, "rate": 0.6667}
    assert set(report["outcomes"]) == set(CITATION_OUTCOMES)
    assert report["outcomes"]["verified"] == 2
    assert report["outcomes"]["retracted_paper"] == 1
    assert report["problems"] == [
        {
            "claim_id": three,
            "outcome": "retracted_paper",
            "problems": [f"claim {three} cites retracted paper {second}"],
        }
    ]


def test_citation_fidelity_unknown_paper_is_an_outcome(kernel: SqliteKernel) -> None:
    claim = CorpusEntity(
        "c1",
        "claim",
        None,
        "s1",
        "2026-01-01",
        {
            "paper_id": "missing",
            "quote": _QUOTE,
            "quote_offsets": [0, len(_QUOTE)],
            "citation_token": "cdeadbeef000",
        },
    )

    report = citation_fidelity(kernel, [claim])

    assert report["outcomes"]["unknown_paper"] == 1
    assert report["problems"][0]["outcome"] == "unknown_paper"


def test_citation_fidelity_of_an_empty_scope_has_zero_rates(kernel: SqliteKernel) -> None:
    report = citation_fidelity(kernel, [])

    assert report["verified"] == {"numerator": 0, "denominator": 0, "rate": 0.0}
    assert set(report["outcomes"]) == set(CITATION_OUTCOMES)


def test_retraction_free_rate_separates_clean_unchecked_exposed_and_no_evidence(
    kernel: SqliteKernel,
) -> None:
    checked, checked_paper = _attach_paper(kernel, "Checked")
    local, _ = _attach_paper(kernel, "Local")
    retracted, retracted_paper = _attach_paper(kernel, "Retracted")
    SqliteCorpusStore(kernel).update_payload(
        checked,
        canonical_payload(
            "paper",
            asdict(replace(checked_paper, retraction_checked_at="2026-01-01T00:00:00Z")),
        ),
    )
    clean_claim = _attach_claim(kernel, checked)
    local_claim = _attach_claim(kernel, local)
    retracted_claim = _attach_claim(kernel, retracted)
    clean = create_hypothesis(kernel, "clean", session_id="s1")
    unchecked = create_hypothesis(kernel, "unchecked", session_id="s1")
    exposed = create_hypothesis(kernel, "exposed", session_id="s1")
    empty = create_hypothesis(kernel, "no evidence", session_id="s1")
    for hypothesis, claim_id in (
        (clean, clean_claim),
        (unchecked, local_claim),
        (exposed, retracted_claim),
    ):
        add_evidence(
            kernel,
            hypothesis,
            claim_id,
            session_id="s1",
            justification="the claim supports the hypothesis",
        )
    # The retraction arrives after the evidence was linked.
    _retract(kernel, retracted, retracted_paper)

    report = retraction_free_rate(
        kernel, [SqliteCorpusStore(kernel).get(h) for h in (clean, unchecked, exposed, empty)]
    )

    assert report["answers"] == 3
    assert report["clean"] == 1
    assert report["unchecked"] == 1
    assert report["exposed"] == 1
    assert report["no_evidence"] == 1
    assert report["share_without_retracted"] == {
        "numerator": 2,
        "denominator": 3,
        "rate": 0.6667,
    }
    assert report["verified_clean_rate"] == {
        "numerator": 1,
        "denominator": 3,
        "rate": 0.3333,
    }
    assert report["exposed_answers"] == [{"hypothesis_id": exposed, "papers": [retracted]}]
    assert report["unchecked_answers"] == [{"hypothesis_id": unchecked, "papers": [local]}]


def test_retraction_free_rate_never_calls_a_local_paper_clean(kernel: SqliteKernel) -> None:
    local, _ = _attach_paper(kernel, "Local")
    claim_id = _attach_claim(kernel, local)
    hypothesis = create_hypothesis(kernel, "local", session_id="s1")
    add_evidence(
        kernel,
        hypothesis,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )

    report = retraction_free_rate(kernel, [SqliteCorpusStore(kernel).get(hypothesis)])

    assert report["unchecked"] == 1
    assert report["clean"] == 0
    assert report["unchecked_answers"] == [{"hypothesis_id": hypothesis, "papers": [local]}]


def test_retraction_free_rate_counts_hypotheses_without_evidence_separately(
    kernel: SqliteKernel,
) -> None:
    empty = create_hypothesis(kernel, "empty", session_id="s1")
    report = retraction_free_rate(kernel, [SqliteCorpusStore(kernel).get(empty)])

    assert report["answers"] == 0
    assert report["no_evidence"] == 1
    assert report["share_without_retracted"]["rate"] == 0.0
    assert report["verified_clean_rate"]["rate"] == 0.0


def test_temporal_holdout_marks_the_boundary_as_leakage(kernel: SqliteKernel) -> None:
    before, _ = _attach_paper(kernel, "Before", published_at="2023-12-31")
    boundary, _ = _attach_paper(kernel, "Boundary", published_at="2024-01-01")
    undated, _ = _attach_paper(kernel, "Undated", published_at="")
    claims = [
        SqliteCorpusStore(kernel).get(_attach_claim(kernel, paper_id))
        for paper_id in (before, boundary, undated)
    ]

    report = temporal_holdout(kernel, claims, cutoff="2024-01-01")

    assert report["cutoff"] == "2024-01-01"
    assert report["claims"] == {"pre_cutoff": 1, "post_cutoff": 1, "undated": 1}
    assert report["papers"] == {"pre_cutoff": 1, "post_cutoff": 1, "undated": 1}
    assert report["leakage"] == {"numerator": 1, "denominator": 3, "rate": 0.3333}


def test_temporal_holdout_rejects_a_non_iso_cutoff(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="cutoff"):
        temporal_holdout(kernel, [], cutoff="2024-13-01")


def test_temporal_holdout_of_an_empty_scope_has_zero_leakage(kernel: SqliteKernel) -> None:
    report = temporal_holdout(kernel, [], cutoff="2024-01-01")

    assert report["leakage"] == {"numerator": 0, "denominator": 0, "rate": 0.0}
