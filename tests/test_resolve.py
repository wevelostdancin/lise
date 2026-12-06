"""Tests for the read-only contradiction matrix over one hypothesis."""

from __future__ import annotations

import pytest

from lise.kernel import SqliteKernel
from lise.models import PROMPT_FACET_KEYS, Claim, EntityNode, Paper, ValidationError
from lise.resolve import (
    classify_outcome,
    contradiction_matrix,
    corpus_conflicts,
    split_condition,
)
from lise.service import (
    add_evidence,
    attach_claim,
    attach_entity,
    attach_paper,
    create_hypothesis,
    expire_edges_of,
    link_mention,
)

_BASE_FACETS: dict[str, str] = {
    "system": "rat",
    "intervention": "ROCK inhibition",
    "outcome": "phagocytosis",
    "outcome_class": "immune_response",
    "direction": "increase",
    "study_type": "in_vivo",
    "sample_size": "12",
    "analysis_scope": "primary",
    "timepoint": "day 20",
}


def _paper(title: str, published_at: str) -> Paper:
    return Paper(
        title=title,
        authors=("Doe J",),
        year=2024,
        pmid=f"pmid-{title}",
        published_at=published_at,
    )


def _claim(paper_id: str, facets: dict[str, str] | None) -> Claim:
    quote = "ROCK inhibition raised phagocytosis"
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(100, 100 + len(quote)),
        facets=facets,
    )


def _attach_evidence(
    kernel: SqliteKernel,
    hypothesis_id: str,
    *,
    title: str,
    facets: dict[str, str] | None,
    relation: str = "supports",
    published_at: str = "2024-01-01",
) -> tuple[str, str]:
    paper_id = attach_paper(kernel, _paper(title, published_at), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, facets), session_id="s1", require_artifact=False
    )
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation=relation,
        justification="the claim bears on the question",
        session_id="s1",
    )
    return paper_id, claim_id


def test_matrix_shape_is_sorted_and_summary_counts_every_verdict(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _, first = _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
    )

    matrix = contradiction_matrix(kernel, hypothesis_id)

    assert set(matrix) == {"hypothesis_id", "claims", "pairs", "summary"}
    assert matrix["hypothesis_id"] == hypothesis_id
    assert [claim["claim_id"] for claim in matrix["claims"]] == sorted([first, second])
    for claim in matrix["claims"]:
        assert set(claim) == {
            "claim_id",
            "paper_id",
            "relation",
            "confidence",
            "certainty",
            "certainty_reasons",
            "valid_from",
            "valid_to",
            "facets",
            "missing_facets",
            "mentions",
        }
        assert claim["paper_id"] is not None
        assert claim["confidence"] == 1.0
        assert claim["valid_from"] == "2024-01-01"
        assert claim["valid_to"] is None
        assert claim["missing_facets"] == []
    by_id = {claim["claim_id"]: claim for claim in matrix["claims"]}
    assert by_id[first]["relation"] == "supports"
    assert by_id[second]["relation"] == "refutes"
    assert by_id[first]["facets"]["direction"] == "increase"
    assert by_id[second]["facets"]["direction"] == "decrease"
    assert matrix["summary"] == {
        "contradiction": 1,
        "conditional_divergence": 0,
        "scope_difference": 0,
        "supersession": 0,
        "insufficient_scope": 0,
        "agree": 0,
    }


def test_opposite_directions_under_same_facets_are_a_contradiction(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _, first = _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert (pair["a"], pair["b"]) == tuple(sorted([first, second]))
    assert set(pair) == {"a", "b", "verdict", "differs", "axes", "reason", "basis"}
    assert pair["axes"] == []
    assert pair["basis"] == "outcome_class"
    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []
    assert "increase" in pair["reason"] and "decrease" in pair["reason"]
    assert pair["reason"]


def test_differing_study_type_is_a_scope_difference(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "study_type": "in_vitro"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["study_type"]
    assert "study_type" in pair["reason"]


def test_earlier_closed_edge_supersedes_the_later_open_edge(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    early_paper, early_claim = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Earlier",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
        published_at="2024-01-01",
    )
    _, _ = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Later",
        facets=dict(_BASE_FACETS),
        relation="supports",
        published_at="2025-01-01",
    )
    expire_edges_of(kernel, early_paper, day="2024-06-01", session_id="s1")

    matrix = contradiction_matrix(kernel, hypothesis_id)

    (pair,) = matrix["pairs"]
    assert pair["verdict"] == "supersession"
    assert pair["differs"] == []
    assert "2024-01-01" in pair["reason"] and "2025-01-01" in pair["reason"]
    assert pair["reason"]
    closed = next(claim for claim in matrix["claims"] if claim["claim_id"] == early_claim)
    assert (closed["valid_from"], closed["valid_to"]) == ("2024-01-01", "2024-06-01")


def test_claims_without_facets_are_insufficient_and_name_the_missing_keys(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(kernel, hypothesis_id, title="One", facets=None, relation="supports")
    _attach_evidence(kernel, hypothesis_id, title="Two", facets=None, relation="refutes")

    matrix = contradiction_matrix(kernel, hypothesis_id)

    (pair,) = matrix["pairs"]
    assert pair["verdict"] == "insufficient_scope"
    assert "missing facets" in pair["reason"]
    for claim in matrix["claims"]:
        assert claim["facets"] == {}
        assert claim["missing_facets"] == sorted(PROMPT_FACET_KEYS)


def test_one_missing_facet_is_not_a_guess(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    partial = {key: value for key, value in _BASE_FACETS.items() if key != "direction"}
    _, first = _attach_evidence(
        kernel, hypothesis_id, title="One", facets=partial, relation="supports"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets=dict(_BASE_FACETS),
        relation="refutes",
    )

    matrix = contradiction_matrix(kernel, hypothesis_id)

    (pair,) = matrix["pairs"]
    assert pair["verdict"] == "insufficient_scope"
    assert "direction" in pair["reason"]
    missing = next(claim for claim in matrix["claims"] if claim["claim_id"] == first)
    assert missing["missing_facets"] == ["direction"]


def test_sample_size_alone_does_not_block_a_verdict(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    without_size = {key: value for key, value in _BASE_FACETS.items() if key != "sample_size"}
    _attach_evidence(kernel, hypothesis_id, title="One", facets=without_size, relation="supports")
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []


def test_equal_directions_agree_regardless_of_relation(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _attach_evidence(
        kernel, hypothesis_id, title="Two", facets=dict(_BASE_FACETS), relation="refutes"
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "agree"
    assert pair["reason"]


def test_two_differing_facets_are_listed_sorted(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "study_type": "in_vitro",
            "intervention": "a different inhibitor",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention", "study_type"]
    assert "facets differ" in pair["reason"]


def test_a_closed_later_edge_does_not_supersede_an_open_earlier_one(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    later_paper, _ = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Later",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
        published_at="2025-01-01",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Earlier",
        facets=dict(_BASE_FACETS),
        relation="supports",
        published_at="2024-01-01",
    )
    expire_edges_of(kernel, later_paper, day="2025-06-01", session_id="s1")

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert "2025-06-01" not in pair["reason"]


def test_facets_differ_even_with_the_same_relation(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "study_type": "in_vitro"},
        relation="supports",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["study_type"]


def test_neutral_relation_does_not_mask_opposite_direction(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="neutral"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["reason"]


def test_single_evidence_edge_has_no_pairs_and_zero_summary(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(kernel, hypothesis_id, title="Only", facets=dict(_BASE_FACETS))

    matrix = contradiction_matrix(kernel, hypothesis_id)

    assert len(matrix["claims"]) == 1
    assert matrix["pairs"] == []
    assert set(matrix["summary"].values()) == {0}


def test_unknown_hypothesis_id_is_refused(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError) as error:
        contradiction_matrix(kernel, "missing")

    assert "missing" in str(error.value)


def test_non_hypothesis_id_is_refused(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper("One", "2024-01-01"), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, dict(_BASE_FACETS)), session_id="s1", require_artifact=False
    )

    with pytest.raises(ValidationError) as error:
        contradiction_matrix(kernel, claim_id)

    assert claim_id in str(error.value)


def test_matrix_is_deterministic(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "direction": "decrease"},
        relation="refutes",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Three",
        facets={**_BASE_FACETS, "study_type": "in_vitro"},
        relation="neutral",
    )

    assert contradiction_matrix(kernel, hypothesis_id) == contradiction_matrix(
        kernel, hypothesis_id
    )


# --- M3: canonical subjects, not spellings ---------------------------------


def _entity(
    kernel: SqliteKernel, *, type_: str = "chemical", label: str, aliases: tuple[str, ...] = ()
) -> str:
    entity_id, _ = attach_entity(
        kernel, EntityNode(type=type_, label=label, aliases=aliases), session_id="s1"
    )
    return entity_id


def _mention(kernel: SqliteKernel, claim_id: str, entity_id: str) -> None:
    link_mention(kernel, claim_id, entity_id, resolve_method="manual", session_id="s1")


def test_two_spellings_of_one_entity_are_not_a_scope_difference(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    entity_id = _entity(kernel, label="ketogenic diet", aliases=("KD",))
    _, first = _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "ketogenic diet"},
        relation="supports",
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "intervention": "KD", "direction": "decrease"},
        relation="refutes",
    )
    _mention(kernel, first, entity_id)
    _mention(kernel, second, entity_id)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []


def test_the_same_spelling_on_two_entities_is_not_a_contradiction(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "KD changes the outcome", session_id="s1")
    diet = _entity(kernel, label="ketogenic diet", aliases=("KD",))
    disease = _entity(kernel, type_="disease", label="kidney disease", aliases=("KD",))
    _, first = _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "KD"},
        relation="supports",
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "intervention": "KD", "direction": "decrease"},
        relation="refutes",
    )
    _mention(kernel, first, diet)
    _mention(kernel, second, disease)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention"]
    assert "different entities" in pair["reason"]


def test_the_matrix_lists_the_entities_each_claim_mentions(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    entity_id = _entity(kernel, label="ketogenic diet")
    _, claim_id = _attach_evidence(
        kernel, hypothesis_id, title="One", facets=dict(_BASE_FACETS), relation="supports"
    )
    _mention(kernel, claim_id, entity_id)

    matrix = contradiction_matrix(kernel, hypothesis_id)

    assert matrix["claims"][0]["mentions"] == [entity_id]


def test_case_and_whitespace_do_not_make_a_scope_difference(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "ROCK inhibition"},
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "intervention": "rock  inhibition", "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"


def test_a_resolved_and_an_unresolved_value_are_not_equal(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _entity(kernel, label="ketogenic diet", aliases=("KD",))
    _entity(kernel, type_="disease", label="kidney disease", aliases=("KD",))
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "ketogenic diet"},
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**_BASE_FACETS, "intervention": "KD", "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("growth of transgenic melanoma (RET)", "tumor_burden"),
        ("bioluminescence photon score", "tumor_burden"),
        ("survival", "survival"),
        ("blood glucose", "glucose"),
        ("body weight", "body_weight"),
        ("TAG, TC, and LDL-cholesterol levels", "lipids"),
        ("proliferation of Ki-67 positive cells", "cell_growth"),
        ("Iba-1 expression", None),  # immune marker and expression: two classes, refuse
        ("tumor incidence", "tumor_initiation"),
        ("", None),
    ],
)
def test_classify_outcome_names_one_class_or_refuses(text: str, expected: str | None) -> None:
    assert classify_outcome(text) == expected


def test_split_condition_reads_the_arm_and_the_comparator() -> None:
    assert split_condition("ketogenic diet versus Western diet") == (
        "ketogenic diet",
        "Western diet",
    )
    assert split_condition("KD vs. ND") == ("KD", "ND")
    assert split_condition("KD compared with ND") == ("KD", "ND")
    assert split_condition("metformin plus exercise") == ("metformin plus exercise", None)
    assert split_condition("   ") == ("", None)
    # A dangling marker is not a comparison: the value stays whole.
    assert split_condition("vs placebo") == ("vs placebo", None)


def test_one_arm_and_one_comparator_are_the_same_condition_in_other_words(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    entity_id = _entity(kernel, label="ketogenic diet", aliases=("KD",))
    _, first = _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "ketogenic diet versus Western diet"},
        relation="supports",
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "intervention": "KD vs. western diet",
            "direction": "decrease",
        },
        relation="refutes",
    )
    _mention(kernel, first, entity_id)
    _mention(kernel, second, entity_id)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    # The whole strings differ; the arm and the comparator do not.
    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []


def test_a_different_comparator_is_a_scope_difference(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _entity(kernel, label="ketogenic diet", aliases=("KD",))
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "KD versus Western diet"},
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "intervention": "KD versus normal diet",
            "direction": "decrease",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention"]


def test_one_outcome_class_in_two_wordings_is_comparable(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome": "tumor volume",
            "outcome_class": "tumor_burden",
        },
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "outcome": "tumour growth",
            "outcome_class": "tumor_burden",
            "direction": "decrease",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    # The free text differs; the class both claims name does not.
    assert pair["verdict"] == "contradiction"
    assert pair["basis"] == "outcome_class"
    assert pair["differs"] == []


def test_different_outcome_classes_are_a_scope_difference(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome": "tumor volume",
            "outcome_class": "tumor_burden",
        },
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "outcome": "survival",
            "outcome_class": "survival",
            "direction": "decrease",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["basis"] == "outcome_class"
    assert pair["differs"] == ["outcome"]
    assert "tumor_burden" in pair["reason"] and "survival" in pair["reason"]


def test_a_declared_class_and_a_classified_class_are_comparable(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome": "tumor volume",
            "outcome_class": "tumor_burden",
        },
        relation="supports",
    )
    legacy = {key: value for key, value in _BASE_FACETS.items() if key != "outcome_class"}
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**legacy, "outcome": "tumour growth", "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    # The legacy wording names exactly one class, so the classifier fills it.
    assert pair["verdict"] == "contradiction"
    assert pair["basis"] == "outcome_class"
    assert pair["differs"] == []


def test_an_unclassifiable_outcome_falls_back_to_free_text(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    legacy = {key: value for key, value in _BASE_FACETS.items() if key != "outcome_class"}
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome": "tumor volume",
            "outcome_class": "tumor_burden",
        },
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**legacy, "outcome": "some composite index", "direction": "decrease"},
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["basis"] == "outcome"
    assert pair["differs"] == ["outcome"]


def test_a_declared_other_class_is_never_merged(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome": "biomarker alpha",
            "outcome_class": "other",
        },
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "outcome": "biomarker beta",
            "outcome_class": "other",
            "direction": "decrease",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    # "other" is an escape hatch, not a shared class.
    assert pair["verdict"] == "scope_difference"
    assert pair["basis"] == "outcome"
    assert pair["differs"] == ["outcome"]


def test_a_differing_facet_is_still_a_scope_difference_under_one_class(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome": "tumor volume",
            "outcome_class": "tumor_burden",
        },
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "outcome": "tumour growth",
            "outcome_class": "tumor_burden",
            "study_type": "in_vitro",
            "direction": "decrease",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["basis"] == "outcome_class"
    assert pair["differs"] == ["study_type"]


def test_an_arm_without_a_comparator_matches_one_with_a_comparator(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "A ketogenic diet slows tumour growth", session_id="s1"
    )
    _entity(kernel, label="ketogenic diet", aliases=("KD",))
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**_BASE_FACETS, "intervention": "KD"},
        relation="supports",
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "intervention": "KD versus Western diet",
            "direction": "decrease",
        },
        relation="refutes",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    # An unrecorded comparator is missing detail, not a changed experiment.
    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []


# --- I2a: facet values name sets of entities --------------------------------


def _intervention_pair(
    kernel: SqliteKernel, hypothesis: str, a: str, b: str, *, tag: str = ""
) -> tuple[str, str, str]:
    """Two opposed claims that differ only in their intervention wording."""
    hypothesis_id = create_hypothesis(kernel, hypothesis, session_id="s1")
    _, first = _attach_evidence(
        kernel,
        hypothesis_id,
        title=f"{tag}One",
        facets={**_BASE_FACETS, "intervention": a},
        relation="supports",
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title=f"{tag}Two",
        facets={**_BASE_FACETS, "intervention": b, "direction": "decrease"},
        relation="refutes",
    )
    return hypothesis_id, first, second


def test_a_comparator_spelled_out_only_on_one_side_is_not_a_scope_difference(
    kernel: SqliteKernel,
) -> None:
    diet = _entity(kernel, label="ketogenic diet")
    control = _entity(kernel, label="standard diet")
    hypothesis_id, first, second = _intervention_pair(
        kernel,
        "A ketogenic diet slows tumour growth",
        "ketogenic diet",
        "ketogenic diet versus standard diet",
    )
    _mention(kernel, first, diet)
    _mention(kernel, second, diet)
    _mention(kernel, second, control)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []


def test_an_extra_named_entity_in_the_arm_is_a_scope_difference(
    kernel: SqliteKernel,
) -> None:
    diet = _entity(kernel, label="ketogenic diet", aliases=("KD",))
    drug = _entity(kernel, label="rapamycin")
    hypothesis_id, first, second = _intervention_pair(
        kernel, "KD changes the outcome", "KD + rapamycin", "KD"
    )
    _mention(kernel, first, diet)
    _mention(kernel, first, drug)
    _mention(kernel, second, diet)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention"]


def test_a_named_comparator_against_an_unrecorded_one_is_not_a_difference(
    kernel: SqliteKernel,
) -> None:
    drug = _entity(kernel, label="rapamycin")
    hypothesis_id, first, second = _intervention_pair(
        kernel, "Rapamycin helps", "rapamycin", "rapamycin versus placebo"
    )
    _mention(kernel, first, drug)
    _mention(kernel, second, drug)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["differs"] == []


def test_two_named_comparators_are_a_scope_difference(kernel: SqliteKernel) -> None:
    diet = _entity(kernel, label="ketogenic diet", aliases=("KD",))
    standard = _entity(kernel, label="standard diet")
    high_fat = _entity(kernel, label="high-fat diet")
    hypothesis_id, first, second = _intervention_pair(
        kernel,
        "A ketogenic diet slows tumour growth",
        "KD versus standard diet",
        "KD versus high-fat diet",
    )
    _mention(kernel, first, diet)
    _mention(kernel, first, standard)
    _mention(kernel, second, diet)
    _mention(kernel, second, high_fat)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention"]


def test_an_ambiguous_name_without_mentions_does_not_merge(
    kernel: SqliteKernel,
) -> None:
    _entity(kernel, label="ketogenic diet", aliases=("KD",))
    _entity(kernel, type_="disease", label="kidney disease", aliases=("KD",))
    _entity(kernel, label="standard diet")
    hypothesis_id, _, _ = _intervention_pair(
        kernel,
        "KD changes the outcome",
        "ketogenic diet versus standard diet",
        "ketogenic diet versus KD",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["intervention"]


def test_values_without_entities_keep_the_text_comparison(kernel: SqliteKernel) -> None:
    same, _, _ = _intervention_pair(kernel, "Cold exposure helps", "cold exposure", "cold exposure")
    (same_pair,) = contradiction_matrix(kernel, same)["pairs"]
    assert same_pair["verdict"] == "contradiction"
    assert same_pair["differs"] == []

    different, _, _ = _intervention_pair(
        kernel, "Heat exposure helps", "cold exposure", "heat exposure", tag="Second"
    )
    (different_pair,) = contradiction_matrix(kernel, different)["pairs"]
    assert different_pair["verdict"] == "scope_difference"
    assert different_pair["differs"] == ["intervention"]


# --- I2b: an explained disagreement is a conditional divergence -------------


def _pair_verdicts(
    kernel: SqliteKernel,
    *,
    facets_a: dict[str, str],
    facets_b: dict[str, str],
    relation_a: str = "supports",
    relation_b: str = "refutes",
) -> list[dict]:
    hypothesis_id = create_hypothesis(kernel, "Divergence", session_id="s1")
    _attach_evidence(kernel, hypothesis_id, title="One", facets=facets_a, relation=relation_a)
    _attach_evidence(kernel, hypothesis_id, title="Two", facets=facets_b, relation=relation_b)
    return contradiction_matrix(kernel, hypothesis_id)["pairs"]


def test_same_conditions_with_opposite_direction_is_a_bare_contradiction(
    kernel: SqliteKernel,
) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={**_BASE_FACETS, "direction": "decrease"},
    )
    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_a_different_timepoint_explains_the_disagreement(kernel: SqliteKernel) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={**_BASE_FACETS, "direction": "decrease", "timepoint": "endpoint"},
    )
    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["timepoint"]


def test_a_different_analysis_scope_explains_the_disagreement(
    kernel: SqliteKernel,
) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={**_BASE_FACETS, "direction": "decrease", "analysis_scope": "subgroup"},
    )
    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["analysis_scope"]


def test_an_unspecified_analysis_scope_is_not_an_axis(kernel: SqliteKernel) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={
            **_BASE_FACETS,
            "direction": "decrease",
            "analysis_scope": "unspecified",
        },
    )
    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_same_relation_with_opposite_direction_contradicts(kernel: SqliteKernel) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={**_BASE_FACETS, "direction": "decrease"},
        relation_a="supports",
        relation_b="supports",
    )
    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_neutral_relation_does_not_add_an_axis(kernel: SqliteKernel) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={**_BASE_FACETS, "direction": "decrease"},
        relation_a="neutral",
        relation_b="refutes",
    )
    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_a_timepoint_axis_does_not_depend_on_relation(kernel: SqliteKernel) -> None:
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(_BASE_FACETS),
        facets_b={**_BASE_FACETS, "direction": "decrease", "timepoint": "endpoint"},
        relation_a="neutral",
    )
    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["timepoint"]


def test_known_opposite_effects_without_axes_is_a_contradiction(
    kernel: SqliteKernel,
) -> None:
    known = {**_BASE_FACETS, "outcome_class": "tumor_burden"}
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=dict(known),
        facets_b={**known, "direction": "decrease"},
    )
    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_an_axis_class_needs_the_same_outcome_before_direction(
    kernel: SqliteKernel,
) -> None:
    facets_a = {
        **_BASE_FACETS,
        "outcome_class": "clinical_outcome",
        "outcome": "depressive symptoms",
    }
    (pair,) = _pair_verdicts(
        kernel,
        facets_a=facets_a,
        facets_b={**facets_a, "outcome": "mood improvement", "direction": "decrease"},
    )
    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["outcome"]


def test_axis_class_outcomes_sharing_an_entity_stay_comparable(
    kernel: SqliteKernel,
) -> None:
    hdl = _entity(kernel, label="HDL-cholesterol", aliases=("HDL-cholesterol levels",))
    hypothesis_id = create_hypothesis(kernel, "Lipids", session_id="s1")
    facets_a = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _, first = _attach_evidence(kernel, hypothesis_id, title="One", facets=facets_a)
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**facets_a, "outcome": "HDL-cholesterol levels", "direction": "decrease"},
    )
    _mention(kernel, first, hdl)
    _mention(kernel, second, hdl)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["differs"] == []
    assert pair["verdict"] == "contradiction"


# --- I2c: insulin classes, unknown directions and co-intervention -------------


def test_insulin_outcomes_are_classified_apart() -> None:
    assert classify_outcome("insulin sensitivity") == "insulin_sensitivity"
    assert classify_outcome("HOMA-IR") == "insulin_resistance"
    assert classify_outcome("fasting insulin levels") == "insulin_level"
    assert classify_outcome("insulin resistance") == "insulin_resistance"
    assert classify_outcome("insulin") is None


def test_a_sensitivity_and_a_level_are_different_outcomes(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Myricetin and insulin", session_id="s1")
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "outcome_class": "insulin_sensitivity",
            "outcome": "insulin sensitivity",
            "direction": "increase",
        },
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "outcome_class": "insulin_level",
            "outcome": "insulin levels",
            "direction": "decrease",
        },
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["outcome"]


def test_no_effect_opposes_an_axis_class_direction(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Lipids move", session_id="s1")
    facets = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _attach_evidence(
        kernel, hypothesis_id, title="One", facets={**facets, "direction": "no_effect"}
    )
    _attach_evidence(kernel, hypothesis_id, title="Two", facets={**facets, "direction": "increase"})

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_a_mixed_direction_against_a_clear_one_is_not_agreement(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Lipids move", session_id="s1")
    facets = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _attach_evidence(kernel, hypothesis_id, title="One", facets={**facets, "direction": "mixed"})
    _attach_evidence(kernel, hypothesis_id, title="Two", facets={**facets, "direction": "increase"})

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "insufficient_scope"


def test_two_mixed_directions_agree(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Lipids move", session_id="s1")
    facets = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _attach_evidence(kernel, hypothesis_id, title="One", facets={**facets, "direction": "mixed"})
    _attach_evidence(kernel, hypothesis_id, title="Two", facets={**facets, "direction": "mixed"})

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "agree"


def test_a_combination_arm_is_a_co_intervention_axis(kernel: SqliteKernel) -> None:
    rapamycin = _entity(kernel, label="rapamycin")
    hypothesis_id = create_hypothesis(kernel, "Rapamycin slows growth", session_id="s1")
    _, first = _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={
            **_BASE_FACETS,
            "intervention": "rapamycin",
            "outcome_class": "tumor_burden",
            "outcome": "tumour growth",
            "direction": "decrease",
        },
    )
    _, second = _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={
            **_BASE_FACETS,
            "intervention": "rapamycin plus metformin",
            "outcome_class": "tumor_burden",
            "outcome": "tumour growth",
            "direction": "increase",
        },
    )
    _mention(kernel, first, rapamycin)
    _mention(kernel, second, rapamycin)

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["co_intervention"]


def test_the_bare_contradiction_stays_the_positive_control(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Rapamycin slows growth", session_id="s1")
    facets = {
        **_BASE_FACETS,
        "intervention": "rapamycin",
        "outcome_class": "tumor_burden",
        "outcome": "tumour growth",
    }
    _attach_evidence(kernel, hypothesis_id, title="One", facets={**facets, "direction": "decrease"})
    _attach_evidence(kernel, hypothesis_id, title="Two", facets={**facets, "direction": "increase"})

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_an_unclear_direction_against_a_clear_one_is_insufficient(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Lipids move", session_id="s1")
    facets = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _attach_evidence(kernel, hypothesis_id, title="One", facets={**facets, "direction": "unclear"})
    _attach_evidence(kernel, hypothesis_id, title="Two", facets={**facets, "direction": "decrease"})

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "insufficient_scope"


def test_two_unclear_directions_are_not_agreement(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Lipids move", session_id="s1")
    facets = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _attach_evidence(kernel, hypothesis_id, title="One", facets={**facets, "direction": "unclear"})
    _attach_evidence(kernel, hypothesis_id, title="Two", facets={**facets, "direction": "unclear"})

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "insufficient_scope"


def test_an_agreement_carries_no_axes(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "Lipids move", session_id="s1")
    facets = {**_BASE_FACETS, "outcome_class": "lipids", "outcome": "HDL-cholesterol"}
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**facets, "direction": "increase", "timepoint": "day 20"},
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**facets, "direction": "increase", "timepoint": "week 12"},
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "agree"
    assert pair["axes"] == []


def test_split_condition_keeps_unicode_indices() -> None:
    assert split_condition("Weiß vs chow") == ("Weiß", "chow")
    assert split_condition("Straße versus control") == ("Straße", "control")
    assert split_condition("ßeta vs chow") == ("ßeta", "chow")


# --- corpus_conflicts: the hypothesis is a lens, not a gate -------------------


def _corpus_claim(
    kernel: SqliteKernel,
    title: str,
    facets: dict[str, str],
) -> tuple[str, str]:
    paper_id = attach_paper(kernel, _paper(title, "2024-01-01"), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, facets), session_id="s1", require_artifact=False
    )
    return paper_id, claim_id


def test_corpus_conflicts_finds_a_cross_paper_contradiction(kernel: SqliteKernel) -> None:
    facets = {
        **_BASE_FACETS,
        "system": "mice",
        "intervention": "rapamycin",
        "outcome": "tumour growth",
        "outcome_class": "tumor_burden",
    }
    _corpus_claim(kernel, "One", {**facets, "direction": "decrease"})
    _corpus_claim(kernel, "Two", {**facets, "direction": "increase"})

    report = corpus_conflicts(kernel)

    (pair,) = report["pairs"]
    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []
    assert pair["papers"][0] != pair["papers"][1]
    assert report["summary"] == {"contradiction": 1, "conditional_divergence": 0}


def test_corpus_conflicts_skips_pairs_inside_one_paper(kernel: SqliteKernel) -> None:
    facets = {
        **_BASE_FACETS,
        "system": "mice",
        "intervention": "rapamycin",
        "outcome": "tumour growth",
        "outcome_class": "tumor_burden",
    }
    _corpus_claim(kernel, "One", {**facets, "direction": "decrease"})
    _corpus_claim(kernel, "One", {**facets, "direction": "increase"})

    assert corpus_conflicts(kernel)["pairs"] == []


def test_corpus_conflicts_keeps_different_systems_apart(kernel: SqliteKernel) -> None:
    shared = _entity(kernel, type_="disease", label="patients")
    facets = {
        **_BASE_FACETS,
        "intervention": "ketogenic diet",
        "outcome": "adverse events",
        "outcome_class": "adverse_event",
        "study_type": "observational",
    }
    _, first = _corpus_claim(
        kernel,
        "One",
        {**facets, "system": "patients with epilepsy", "direction": "increase"},
    )
    _, second = _corpus_claim(
        kernel,
        "Two",
        {**facets, "system": "patients with glioma", "direction": "no_effect"},
    )
    _mention(kernel, first, shared)
    _mention(kernel, second, shared)

    (pair,) = corpus_conflicts(kernel)["pairs"]
    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["population"]


def test_corpus_conflicts_counts_claims_without_required_facets(
    kernel: SqliteKernel,
) -> None:
    _corpus_claim(
        kernel,
        "One",
        {"direction": "decrease", "intervention": "rapamycin", "outcome": "tumour growth"},
    )

    report = corpus_conflicts(kernel)

    assert report["claims"] == 0
    assert report["skipped"] == 1


def test_the_same_combination_spelled_two_ways_has_no_axis(kernel: SqliteKernel) -> None:
    _entity(kernel, label="EPA")
    _entity(kernel, label="DHA")
    hypothesis_id = create_hypothesis(kernel, "Combination and growth", session_id="s1")
    facets = {
        **_BASE_FACETS,
        "outcome_class": "tumor_burden",
        "outcome": "tumour growth",
    }
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**facets, "intervention": "EPA + DHA", "direction": "decrease"},
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**facets, "intervention": "EPA and DHA", "direction": "increase"},
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "contradiction"
    assert pair["axes"] == []


def test_two_unindexed_combinations_are_a_co_intervention_axis(
    kernel: SqliteKernel,
) -> None:
    _entity(kernel, label="ketogenic diet", aliases=("KD",))
    hypothesis_id = create_hypothesis(kernel, "Combination and growth", session_id="s1")
    facets = {
        **_BASE_FACETS,
        "outcome_class": "tumor_burden",
        "outcome": "tumour growth",
    }
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**facets, "intervention": "KD + rapamycin", "direction": "decrease"},
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**facets, "intervention": "KD + bevacizumab", "direction": "increase"},
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["co_intervention"]


# --- I2d: the clinical panel is split into severity and response -------------


def test_clinical_outcomes_are_classified_apart() -> None:
    assert classify_outcome("depressive symptoms") == "symptom_severity"
    assert classify_outcome("HAMD score") == "symptom_severity"
    assert classify_outcome("improvement on all measures") == "treatment_response"
    assert classify_outcome("response rate") == "treatment_response"
    assert classify_outcome("disease activity") == "clinical_outcome"


def test_a_symptom_score_and_a_response_are_different_outcomes(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id = create_hypothesis(kernel, "Omega-3 and depression", session_id="s1")
    facets = {**_BASE_FACETS, "intervention": "omega-3"}
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="One",
        facets={**facets, "outcome": "depressive symptoms", "direction": "decrease"},
    )
    _attach_evidence(
        kernel,
        hypothesis_id,
        title="Two",
        facets={**facets, "outcome": "improvement on all measures", "direction": "increase"},
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]

    assert pair["verdict"] == "scope_difference"
    assert pair["differs"] == ["outcome"]
