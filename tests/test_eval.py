"""Offline quality measurements over an existing corpus."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from typing import Any

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.eval import (
    ANSWER_STATES,
    arena,
    citation_fidelity,
    retraction_free_rate,
    temporal_holdout,
    token_usage,
)
from lise.kernel import SqliteKernel
from lise.models import (
    PROMPT_FACET_KEYS,
    Claim,
    CorpusEntity,
    Paper,
    ValidationError,
    canonical_payload,
)
from lise.score import GoldenCase, GoldenClaim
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
    # With a text the claim is proven at its span; without one the fixture is a
    # metadata-only corpus, read the way an inherited corpus is read. The strict
    # default is pinned in tests/test_service.py.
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
        require_artifact=artifacts is not None,
    )


def _retract(kernel: SqliteKernel, paper_id: str, paper: Paper) -> None:
    # The rewrite must keep the artifact the paper already declares: a retraction
    # is a verdict on the paper, not a loss of its text.
    corpus = SqliteCorpusStore(kernel)
    entity = corpus.get(paper_id)
    body = dict(entity.payload) if entity is not None else asdict(paper)
    body["is_retracted"] = True
    body["retraction_checked_at"] = "2026-02-01T00:00:00Z"
    corpus.update_payload(paper_id, canonical_payload("paper", body))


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

    report = citation_fidelity(kernel, [claim], require_artifact=False)

    assert report["outcomes"]["unknown_paper"] == 1
    assert report["problems"][0]["outcome"] == "unknown_paper"


def test_citation_fidelity_of_an_empty_scope_has_zero_rates(kernel: SqliteKernel) -> None:
    report = citation_fidelity(kernel, [], require_artifact=False)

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


def test_temporal_holdout_leakage_counts_claims_not_papers(kernel: SqliteKernel) -> None:
    post, _ = _attach_paper(kernel, "Post", published_at="2024-06-01")
    undated, _ = _attach_paper(kernel, "Undated")
    claims = [
        SqliteCorpusStore(kernel).get(_attach_claim(kernel, paper_id))
        for paper_id in (post, post, undated)
    ]

    report = temporal_holdout(kernel, claims, cutoff="2024-01-01")

    assert report["claims"] == {"pre_cutoff": 0, "post_cutoff": 2, "undated": 1}
    assert report["papers"] == {"pre_cutoff": 0, "post_cutoff": 1, "undated": 1}
    assert report["leakage"] == {"numerator": 2, "denominator": 3, "rate": 0.6667}


def test_temporal_holdout_leakage_denominator_includes_pre_and_undated_claims(
    kernel: SqliteKernel,
) -> None:
    post, _ = _attach_paper(kernel, "Post", published_at="2024-06-01")
    pre, _ = _attach_paper(kernel, "Pre", published_at="2023-06-01")
    undated, _ = _attach_paper(kernel, "Undated")
    claims = [
        SqliteCorpusStore(kernel).get(_attach_claim(kernel, paper_id))
        for paper_id in (post, post, pre, undated)
    ]

    report = temporal_holdout(kernel, claims, cutoff="2024-01-01")

    assert report["leakage"] == {"numerator": 2, "denominator": 4, "rate": 0.5}


# --- the arena: two runs over the same golden set ---


_FACETS_A = {
    "system": "gut",
    "intervention": "rock",
    "outcome": "phagocytosis",
    "outcome_class": "immune_response",
    "direction": "increase",
    "study_type": "in_vitro",
    "sample_size": "24",
    "analysis_scope": "primary",
    "timepoint": "day 20",
}
_FACETS_B = {
    "system": "blood",
    "intervention": "fmt",
    "outcome": "diversity",
    "outcome_class": "microbiome",
    "direction": "increase",
    "study_type": "observational",
    "sample_size": "100",
    "analysis_scope": "subgroup",
    "timepoint": "week 12",
}


def _arena_case(name: str = "c1") -> GoldenCase:
    return GoldenCase(
        name=name,
        paper="paper",
        claims=(
            GoldenClaim("ROCK inhibition raised phagocytosis", _FACETS_A),
            GoldenClaim("FMT increased alpha diversity", _FACETS_B),
        ),
    )


def _arena_production(
    second: bool = True, *, facets_a: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    claims: list[dict[str, Any]] = [
        {
            "quote": "ROCK inhibition raised phagocytosis",
            "facets": dict(facets_a or _FACETS_A),
        }
    ]
    if second:
        claims.append(
            {
                "quote": "FMT increased alpha diversity",
                "facets": dict(_FACETS_B),
            }
        )
    return claims


def _run_manifest(
    kernel: SqliteKernel,
    run_id: str,
    *,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    paper_id: str = "p1",
    cached: bool = False,
) -> None:
    kernel.add_run(
        run_id,
        model="m",
        prompt_version="pv",
        payload={
            "paper_id": paper_id,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached": cached,
        },
    )


def test_token_usage_sums_the_manifests_and_names_the_missing(kernel: SqliteKernel) -> None:
    _run_manifest(kernel, "r1", prompt_tokens=100, completion_tokens=50, paper_id="p1")
    _run_manifest(kernel, "r2", prompt_tokens=10, completion_tokens=5, paper_id="p2", cached=True)

    usage = token_usage(kernel, ["r1", "r2", "missing"])

    assert usage["runs"] == 3
    assert usage["found"] == 2
    assert usage["prompt_tokens"] == 110
    assert usage["completion_tokens"] == 55
    assert usage["total_tokens"] == 165
    assert usage["missing"] == ["missing"]
    assert usage["cached"] == 1
    assert usage["without_usage"] == []
    assert usage["detail"][0]["paper_id"] == "p1"
    assert "spend_usd" not in usage
    assert "price" not in usage
    assert token_usage(kernel, ["r1", "r1"])["total_tokens"] == 150


def test_token_usage_names_a_run_without_usage(kernel: SqliteKernel) -> None:
    _run_manifest(kernel, "r1")

    usage = token_usage(kernel, ["r1"])

    assert usage["without_usage"] == ["r1"]
    assert usage["total_tokens"] == 0


def test_the_eval_tokens_command_prints_the_usage(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        _run_manifest(kernel, "r1", prompt_tokens=7, completion_tokens=3)

    code = main(["eval", "tokens", "--db", str(db), "--run-id", "r1"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["total_tokens"] == 10
    assert report["missing"] == []


def test_arena_a_lazy_run_loses_to_a_full_run() -> None:
    cases = [_arena_case()]
    report = arena(
        cases,
        {
            "full": {"c1": _arena_production()},
            "lazy": {"c1": _arena_production(second=False)},
        },
    )

    (pair,) = report["pairs"]
    assert pair["cases"]["c1"]["a"] == 1.0
    assert pair["cases"]["c1"]["b"] == 0.6667
    assert pair["cases"]["c1"]["winner"] == "a"
    assert pair["wins"] == {"a": 1, "b": 0, "tie": 0}
    assert pair["micro"]["delta"] == 0.3333
    assert report["runs"]["lazy"]["missing_cases"] == []


def test_arena_is_antisymmetric_under_swapping_runs() -> None:
    cases = [_arena_case()]
    forward = arena(
        cases,
        {
            "a": {"c1": _arena_production()},
            "b": {"c1": _arena_production(second=False)},
        },
    )
    backward = arena(
        cases,
        {
            "a": {"c1": _arena_production(second=False)},
            "b": {"c1": _arena_production()},
        },
    )

    one, other = forward["pairs"][0], backward["pairs"][0]
    assert one["wins"] == {"a": 1, "b": 0, "tie": 0}
    assert other["wins"] == {"a": 0, "b": 1, "tie": 0}
    assert one["micro"]["delta"] == -other["micro"]["delta"]
    for key in one["facets"]:
        assert one["facets"][key]["winner"] != other["facets"][key]["winner"]


def test_arena_of_a_run_against_itself_is_all_ties() -> None:
    cases = [_arena_case(), _arena_case("c2")]
    production = {"c1": _arena_production(), "c2": _arena_production()}

    report = arena(cases, {"a": production, "a2": production})

    (pair,) = report["pairs"]
    assert pair["wins"] == {"a": 0, "b": 0, "tie": 2}
    assert pair["micro"] == {"a": 1.0, "b": 1.0, "winner": "tie", "delta": 0.0}
    assert all(item["winner"] == "tie" for item in pair["facets"].values())
    assert all(item["winner"] == "tie" for item in pair["cases"].values())


def test_arena_reports_every_facet_key() -> None:
    report = arena(
        [_arena_case()],
        {
            "a": {"c1": _arena_production()},
            "b": {"c1": _arena_production(facets_a={**_FACETS_A, "system": "wrong"})},
        },
    )

    (pair,) = report["pairs"]
    assert set(pair["facets"]) == set(PROMPT_FACET_KEYS)
    assert pair["facets"]["system"]["winner"] == "a"
    assert pair["facets"]["direction"]["winner"] == "tie"


def test_arena_refuses_an_unknown_case_name() -> None:
    with pytest.raises(ValidationError, match="nope"):
        arena([_arena_case()], {"a": {"nope": []}})


def test_arena_refuses_an_empty_golden_set() -> None:
    with pytest.raises(ValidationError):
        arena([], {"a": {}})


def test_arena_lists_and_scores_a_missing_case_as_empty() -> None:
    cases = [_arena_case(), _arena_case("c2")]

    report = arena(cases, {"a": {"c1": _arena_production()}})

    assert report["cases"] == ["c1", "c2"]
    assert report["runs"]["a"]["missing_cases"] == ["c2"]
    assert report["runs"]["a"]["cases"]["c2"] == 0.0


def test_arena_echoes_meta() -> None:
    report = arena(
        [_arena_case()],
        {"a": {"c1": _arena_production()}, "b": {"c1": _arena_production()}},
        meta={"a": {"run_id": "run-1"}},
    )

    assert report["runs"]["a"]["meta"] == {"run_id": "run-1"}
    assert report["runs"]["b"]["meta"] == {}


def test_arena_exposes_claim_counters_for_a_lazy_run() -> None:
    cases = [_arena_case(), _arena_case("c2")]

    report = arena(
        cases,
        {
            "full": {"c1": _arena_production(), "c2": _arena_production()},
            "lazy": {"c1": _arena_production()},
        },
    )

    lazy = report["runs"]["lazy"]["claims"]
    assert lazy == {"expected": 4, "matched": 2, "missed": 2, "extra": 0, "shared": 0}
    assert lazy["matched"] < lazy["expected"]
    assert report["runs"]["full"]["claims"]["matched"] == 4
    (pair,) = report["pairs"]
    assert pair["cases"]["c1"]["claims"]["a"] == {
        "expected": 2,
        "matched": 2,
        "missed": 0,
        "shared": 0,
        "extra": 0,
    }
    assert pair["cases"]["c2"]["claims"]["b"]["missed"] == 2
