"""Tests for the golden-set facet scorer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lise.models import PROMPT_FACET_KEYS, ValidationError
from lise.score import (
    GOLDEN_VERSION,
    GoldenCase,
    GoldenClaim,
    golden_matches,
    load_golden,
    score_case,
    score_report,
    token_f1,
)

_QUOTE_A = "ROCK inhibition raised phagocytosis in TP53-mutant cells"
_QUOTE_B = "FMT increased alpha diversity in the cohort"
_QUOTE_C = "Survival was unchanged after the intervention"


def _claim(quote: str, facets: dict[str, str]) -> GoldenClaim:
    return GoldenClaim(quote=quote, facets=dict(facets))


def _case(name: str = "c1", claims: tuple[GoldenClaim, ...] = ()) -> GoldenCase:
    return GoldenCase(name=name, paper="paper-1", claims=claims)


def _produced(quote: str, facets: dict[str, str]) -> dict[str, Any]:
    return {"quote": quote, "facets": dict(facets)}


def _write_golden(tmp_path: Path, payload: dict[str, Any]) -> Path:
    path = tmp_path / "golden.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _raw_case(
    name: str = "c1",
    claims: list[dict[str, Any]] | None = None,
    paper: str | None = None,
) -> dict[str, Any]:
    if claims is None:
        claims = [{"quote": _QUOTE_A, "facets": {"system": "gut"}}]
    if paper is None:
        paper = f"{_QUOTE_A}. {_QUOTE_B}. {_QUOTE_C}."
    return {"name": name, "paper": paper, "claims": claims}


def _payload(cases: list[dict[str, Any]], version: int = GOLDEN_VERSION) -> dict[str, Any]:
    return {"version": version, "cases": cases}


def test_golden_matches_names_each_expected_claim_once() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {}), _claim(_QUOTE_B, {}), _claim(_QUOTE_C, {})))
    produced = [_produced(_QUOTE_B, {}), _produced("unrelated sentence", {})]

    assert golden_matches(case, produced) == (False, True, False)


def test_golden_matches_counts_one_produced_claim_for_several_expectations() -> None:
    longer = _QUOTE_A + " and the effect was dose dependent"
    case = _case(claims=(_claim(_QUOTE_A, {}), _claim(longer, {})))
    produced = [_produced(longer, {})]

    assert golden_matches(case, produced, match_quotes="contains") == (True, True)


def test_score_case_exact_match_counts_every_facet_correct() -> None:
    facets = {
        "system": "gut",
        "intervention": "fmt",
        "outcome": "alpha diversity",
        "outcome_class": "microbiome",
        "direction": "increase",
        "study_type": "rct",
        "sample_size": "30",
        "analysis_scope": "primary",
        "timepoint": "day 20",
    }
    case = _case(claims=(_claim(_QUOTE_A, facets),))

    report = score_case(case, [_produced(f"  {_QUOTE_A}  ", facets)])

    assert report["name"] == "c1"
    assert report["claims"] == {"expected": 1, "matched": 1, "missed": 0, "extra": 0, "shared": 0}
    assert set(report["facets"]) == set(PROMPT_FACET_KEYS)
    assert all(
        report["facets"][key] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}
        for key in PROMPT_FACET_KEYS
    )


def test_score_case_wrong_direction_is_wrong_not_missed() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"direction": "increase"}),))

    report = score_case(case, [_produced(_QUOTE_A, {"direction": "decrease"})])

    assert report["claims"]["matched"] == 1
    assert report["facets"]["direction"] == {"correct": 0, "wrong": 1, "missed": 0, "extra": 0}


def test_score_case_facet_missing_from_produced_is_missed() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut", "direction": "increase"}),))

    report = score_case(case, [_produced(_QUOTE_A, {"system": "gut"})])

    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}
    assert report["facets"]["direction"] == {"correct": 0, "wrong": 0, "missed": 1, "extra": 0}


def test_score_case_unexpected_facet_in_produced_is_extra() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))

    report = score_case(case, [_produced(_QUOTE_A, {"system": "gut", "sample_size": "30"})])

    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}
    assert report["facets"]["sample_size"] == {"correct": 0, "wrong": 0, "missed": 0, "extra": 1}


def test_score_case_missing_claim_is_missed_without_touching_facet_counters() -> None:
    case = _case(
        claims=(
            _claim(_QUOTE_A, {"system": "gut"}),
            _claim(_QUOTE_B, {"outcome": "survival"}),
        )
    )

    report = score_case(case, [_produced(_QUOTE_A, {"system": "gut"})])

    assert report["claims"] == {"expected": 2, "matched": 1, "missed": 1, "extra": 0, "shared": 0}
    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}
    # A facet neither side claims is not measured; the missed claim adds nothing.
    assert report["facets"]["outcome"] == {"correct": 0, "wrong": 0, "missed": 0, "extra": 0}


def test_score_case_extra_claim_never_counts_its_facets() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))

    report = score_case(
        case,
        [
            _produced(_QUOTE_A, {"system": "gut"}),
            _produced(_QUOTE_C, {"system": "skin", "direction": "increase"}),
        ],
    )

    assert report["claims"] == {"expected": 1, "matched": 1, "missed": 0, "extra": 1, "shared": 0}
    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}
    # Only the matched pair is counted, and only for facets either side claims:
    # the extra claim's direction facet adds no extra or wrong.
    assert report["facets"]["direction"] == {"correct": 0, "wrong": 0, "missed": 0, "extra": 0}


def test_two_expected_claims_with_one_quote_consume_the_match_once() -> None:
    case = _case(
        claims=(
            _claim(_QUOTE_A, {"system": "gut"}),
            _claim(_QUOTE_A, {"system": "gut"}),
        )
    )

    report = score_case(case, [_produced(_QUOTE_A, {"system": "gut"})])

    assert report["claims"] == {"expected": 2, "matched": 1, "missed": 1, "extra": 0, "shared": 0}
    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}


def test_two_produced_claims_with_one_quote_are_matched_and_extra() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))

    report = score_case(
        case,
        [_produced(_QUOTE_A, {"system": "gut"}), _produced(_QUOTE_A, {"system": "gut"})],
    )

    # One quoted sentence, two rows: the second row is extra work of the batch,
    # but it is the same evidence, so it is counted apart as shared.
    assert report["claims"] == {"expected": 1, "matched": 1, "missed": 0, "extra": 1, "shared": 1}
    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}


def test_score_report_sums_cases_and_computes_zero_safe_rates() -> None:
    case_a = _case(name="a", claims=(_claim(_QUOTE_A, {"system": "gut", "direction": "increase"}),))
    produced_a = [
        _produced(
            _QUOTE_A,
            {"system": "gut", "direction": "decrease", "study_type": "rct"},
        ),
        _produced("a claim the golden set does not expect", {}),
    ]
    case_b = _case(
        name="b",
        claims=(
            _claim(_QUOTE_B, {"system": "skin", "outcome": "A"}),
            _claim(_QUOTE_C, {"direction": "mixed"}),
        ),
    )
    produced_b = [_produced(_QUOTE_B, {"outcome": "A", "sample_size": "5"})]

    report = score_report([case_a, case_b], {"a": produced_a, "b": produced_b})

    assert [item["name"] for item in report["cases"]] == ["a", "b"]
    assert report["totals"]["claims"] == {
        "expected": 3,
        "matched": 2,
        "missed": 1,
        "extra": 1,
        "shared": 0,
    }
    totals = report["totals"]["facets"]
    assert set(totals) == set(PROMPT_FACET_KEYS)
    assert totals["system"] == {
        "correct": 1,
        "wrong": 0,
        "missed": 1,
        "extra": 0,
        "precision": 1.0,
        "recall": 0.5,
        "f1": 0.6667,
        "answered_accuracy": 1.0,
        "silence_rate": 0.5,
        "hallucination_rate": 0.0,
        "token_f1": 0.0,
        "token_pairs": 0,
        # A correct free facet counts as full overlap on the all-answered view.
        "token_all_f1": 1.0,
        "token_all_pairs": 1,
    }
    assert totals["direction"] == {
        "correct": 0,
        "wrong": 1,
        "missed": 0,
        "extra": 0,
        "precision": 0.0,
        "recall": 0.0,
        "f1": 0.0,
        "answered_accuracy": 0.0,
        "silence_rate": 0.0,
        "hallucination_rate": 1.0,
        "token_f1": 0.0,
        "token_pairs": 0,
        "token_all_f1": 0.0,
        "token_all_pairs": 0,
    }
    assert totals["study_type"] == {
        "correct": 0,
        "wrong": 0,
        "missed": 0,
        "extra": 1,
        "precision": 0.0,
        "recall": 0.0,
        "f1": 0.0,
        "answered_accuracy": 0.0,
        "silence_rate": 0.0,
        "hallucination_rate": 1.0,
        "token_f1": 0.0,
        "token_pairs": 0,
        "token_all_f1": 0.0,
        "token_all_pairs": 0,
    }
    assert totals["outcome"] == {
        "correct": 1,
        "wrong": 0,
        "missed": 0,
        "extra": 0,
        "precision": 1.0,
        "recall": 1.0,
        "f1": 1.0,
        "answered_accuracy": 1.0,
        "silence_rate": 0.0,
        "hallucination_rate": 0.0,
        "token_f1": 0.0,
        "token_pairs": 0,
        "token_all_f1": 1.0,
        "token_all_pairs": 1,
    }
    assert totals["sample_size"] == {
        "correct": 0,
        "wrong": 0,
        "missed": 0,
        "extra": 1,
        "precision": 0.0,
        "recall": 0.0,
        "f1": 0.0,
        "answered_accuracy": 0.0,
        "silence_rate": 0.0,
        "hallucination_rate": 1.0,
        "token_f1": 0.0,
        "token_pairs": 0,
        "token_all_f1": 0.0,
        "token_all_pairs": 0,
    }
    assert totals["intervention"] == {
        "correct": 0,
        "wrong": 0,
        "missed": 0,
        "extra": 0,
        "precision": 0.0,
        "recall": 0.0,
        "f1": 0.0,
        "answered_accuracy": 0.0,
        "silence_rate": 0.0,
        "hallucination_rate": 0.0,
        "token_f1": 0.0,
        "token_pairs": 0,
        "token_all_f1": 0.0,
        "token_all_pairs": 0,
    }


def test_silence_and_hallucination_are_reported_apart() -> None:
    case = _case(
        claims=(
            _claim(_QUOTE_A, {"system": "gut", "direction": "increase"}),
            _claim(_QUOTE_B, {"outcome": "A"}),
        )
    )
    produced = [
        _produced(_QUOTE_A, {"system": "gut"}),
        _produced(_QUOTE_B, {"outcome": "B"}),
    ]

    report = score_report([case], {"c1": produced})
    facets = report["totals"]["facets"]

    # A silent facet is incomplete, not wrong: it has no precision penalty.
    assert facets["direction"]["silence_rate"] == 1.0
    assert facets["direction"]["hallucination_rate"] == 0.0
    # A guessed facet is wrong, not silent: it has no recall credit.
    assert facets["outcome"]["silence_rate"] == 0.0
    assert facets["outcome"]["hallucination_rate"] == 1.0
    assert facets["outcome"]["answered_accuracy"] == 0.0
    assert facets["system"]["answered_accuracy"] == 1.0


def test_score_report_zero_counters_give_zero_rates() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))

    report = score_report([case], {"c1": [_produced(_QUOTE_B, {"system": "skin"})]})

    assert report["totals"]["claims"] == {
        "expected": 1,
        "matched": 0,
        "missed": 1,
        "extra": 1,
        "shared": 0,
    }
    for key in PROMPT_FACET_KEYS:
        assert report["totals"]["facets"][key] == {
            "correct": 0,
            "wrong": 0,
            "missed": 0,
            "extra": 0,
            "precision": 0.0,
            "recall": 0.0,
            "f1": 0.0,
            "answered_accuracy": 0.0,
            "silence_rate": 0.0,
            "hallucination_rate": 0.0,
            "token_f1": 0.0,
            "token_pairs": 0,
            "token_all_f1": 0.0,
            "token_all_pairs": 0,
        }


def test_score_report_is_deterministic() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut", "direction": "increase"}),))
    produced = [_produced(_QUOTE_A, {"system": "gut", "direction": "decrease"})]

    first = score_report([case], {"c1": produced})
    second = score_report([case], {"c1": produced})

    assert first == second


def test_contains_matching_accepts_a_longer_produced_quote() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))
    produced = [_produced("Some context. " + _QUOTE_A + " More context.", {"system": "gut"})]

    assert score_case(case, produced)["claims"]["matched"] == 0
    report = score_case(case, produced, match_quotes="contains")

    assert report["claims"] == {"expected": 1, "matched": 1, "missed": 0, "extra": 0, "shared": 0}
    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 0, "extra": 0}


def test_contains_matching_accepts_a_shorter_produced_quote() -> None:
    case = _case(claims=(_claim(_QUOTE_A + " and then some more.", {"system": "gut"}),))
    produced = [_produced(_QUOTE_A, {"system": "gut"})]

    assert score_case(case, produced, match_quotes="contains")["claims"]["matched"] == 1


def test_contains_matching_consumes_one_produced_quote_once() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {}), _claim(_QUOTE_B, {})))
    produced = [_produced(_QUOTE_A + " " + _QUOTE_B, {})]

    report = score_case(case, produced, match_quotes="contains")

    assert report["claims"] == {"expected": 2, "matched": 1, "missed": 1, "extra": 0, "shared": 0}


def test_contains_matching_never_matches_an_empty_quote() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))

    for blank in ("", "   ", "\n"):
        report = score_case(case, [_produced(blank, {"system": "gut"})], match_quotes="contains")
        assert report["claims"] == {
            "expected": 1,
            "matched": 0,
            "missed": 1,
            "extra": 1,
            "shared": 0,
        }


def test_an_unknown_quote_match_mode_is_refused() -> None:
    with pytest.raises(ValidationError, match="quote match mode"):
        score_case(_case(claims=(_claim(_QUOTE_A, {}),)), [], match_quotes="fuzzy")


def test_sampled_gold_charges_missed_claims_but_not_invented_ones() -> None:
    case = _case(
        claims=(_claim(_QUOTE_A, {"system": "gut"}), _claim(_QUOTE_B, {"system": "blood"}))
    )
    produced = [
        _produced(_QUOTE_A, {"system": "gut"}),
        _produced("an invented quote", {"system": "zzz", "outcome": "yyy"}),
    ]

    report = score_case(case, produced, include_unmatched=True, include_extra=False)

    assert report["claims"]["missed"] == 1
    assert report["facets"]["system"] == {"correct": 1, "wrong": 0, "missed": 1, "extra": 0}
    assert report["facets"]["outcome"] == {"correct": 0, "wrong": 0, "missed": 0, "extra": 0}


def test_load_golden_refuses_bad_version(tmp_path: Path) -> None:
    path = _write_golden(tmp_path, _payload([_raw_case()], version=2))

    with pytest.raises(ValidationError) as exc:
        load_golden(path)

    assert "2" in str(exc.value)


def test_load_golden_refuses_empty_cases(tmp_path: Path) -> None:
    path = _write_golden(tmp_path, {"version": GOLDEN_VERSION, "cases": []})

    with pytest.raises(ValidationError):
        load_golden(path)


@pytest.mark.parametrize("name", ["", "   "])
def test_load_golden_refuses_empty_case_name(tmp_path: Path, name: str) -> None:
    path = _write_golden(tmp_path, _payload([_raw_case(name=name)]))

    with pytest.raises(ValidationError):
        load_golden(path)


def test_load_golden_refuses_duplicate_case_names(tmp_path: Path) -> None:
    path = _write_golden(tmp_path, _payload([_raw_case(name="dup"), _raw_case(name="dup")]))

    with pytest.raises(ValidationError, match="duplicate case"):
        load_golden(path)


def test_load_golden_refuses_a_quote_outside_its_paper(tmp_path: Path) -> None:
    path = _write_golden(tmp_path, _payload([_raw_case(paper="a paper that quotes nothing")]))

    with pytest.raises(ValidationError, match="not a substring"):
        load_golden(path)


def test_load_golden_refuses_empty_claims(tmp_path: Path) -> None:
    path = _write_golden(tmp_path, _payload([_raw_case(claims=[])]))

    with pytest.raises(ValidationError):
        load_golden(path)


def test_load_golden_refuses_unknown_facet_key(tmp_path: Path) -> None:
    path = _write_golden(
        tmp_path,
        _payload([_raw_case(claims=[{"quote": _QUOTE_A, "facets": {"mystery": "x"}}])]),
    )

    with pytest.raises(ValidationError) as exc:
        load_golden(path)

    assert "mystery" in str(exc.value)


@pytest.mark.parametrize(
    "facets",
    [{"direction": "up"}, {"system": "x" * 201}],
)
def test_load_golden_refuses_invalid_facet_values(tmp_path: Path, facets: dict[str, str]) -> None:
    path = _write_golden(
        tmp_path,
        _payload([_raw_case(claims=[{"quote": _QUOTE_A, "facets": facets}])]),
    )

    with pytest.raises(ValidationError):
        load_golden(path)


def test_load_golden_refuses_non_string_quote(tmp_path: Path) -> None:
    path = _write_golden(
        tmp_path,
        _payload([_raw_case(claims=[{"quote": 42, "facets": {}}])]),
    )

    with pytest.raises(ValidationError):
        load_golden(path)


def test_load_golden_normalizes_facets_through_models_rules(tmp_path: Path) -> None:
    path = _write_golden(
        tmp_path,
        _payload(
            [
                _raw_case(
                    claims=[
                        {
                            "quote": _QUOTE_A,
                            "facets": {
                                "direction": "Increase",
                                "study_type": "RCT",
                                "system": " gut ",
                            },
                        }
                    ]
                )
            ]
        ),
    )

    (case,) = load_golden(path)

    assert case.name == "c1"
    assert _QUOTE_A in case.paper
    assert case.claims[0].facets == {"direction": "increase", "study_type": "rct", "system": "gut"}


def test_load_golden_names_path_for_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "absent.json"

    with pytest.raises(ValidationError) as exc:
        load_golden(path)

    assert str(path) in str(exc.value)


def test_load_golden_names_path_for_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(ValidationError) as exc:
        load_golden(path)

    assert str(path) in str(exc.value)


def test_shipped_golden_seed_loads_with_verbatim_quotes() -> None:
    path = Path(__file__).resolve().parents[1] / "bench" / "golden" / "facets.json"

    cases = load_golden(path)

    assert sum(len(case.claims) for case in cases) == 20
    for case in cases:
        for claim in case.claims:
            assert claim.quote in case.paper


def test_a_lazy_run_cannot_score_one_on_a_single_perfect_claim() -> None:
    case = _case(
        claims=(
            _claim(_QUOTE_A, {"system": "gut", "direction": "increase"}),
            _claim(_QUOTE_B, {"system": "blood"}),
        )
    )
    lazy = [_produced(_QUOTE_A, {"system": "gut", "direction": "increase"})]
    assert score_case(case, lazy)["facets"]["system"] == {
        "correct": 1,
        "wrong": 0,
        "missed": 0,
        "extra": 0,
    }
    assert score_case(case, lazy, include_unmatched=True)["facets"]["system"] == {
        "correct": 1,
        "wrong": 0,
        "missed": 1,
        "extra": 0,
    }


def test_extra_claims_pay_for_their_facets_only_in_coverage_mode() -> None:
    case = _case(claims=(_claim(_QUOTE_A, {"system": "gut"}),))
    produced = [
        _produced(_QUOTE_A, {"system": "gut"}),
        _produced("an invented quote", {"system": "zzz", "outcome": "yyy"}),
    ]
    assert score_case(case, produced)["facets"]["outcome"] == {
        "correct": 0,
        "wrong": 0,
        "missed": 0,
        "extra": 0,
    }
    assert score_case(case, produced, include_unmatched=True)["facets"]["outcome"] == {
        "correct": 0,
        "wrong": 0,
        "missed": 0,
        "extra": 1,
    }


def test_score_report_coverage_lowers_recall_for_a_missed_claim() -> None:
    case = _case(
        claims=(_claim(_QUOTE_A, {"system": "gut"}), _claim(_QUOTE_B, {"system": "blood"}))
    )
    produced = {case.name: [_produced(_QUOTE_A, {"system": "gut"})]}
    plain = score_report([case], produced)
    strict = score_report([case], produced, include_unmatched=True)
    assert plain["totals"]["facets"]["system"]["recall"] == 1.0
    assert strict["totals"]["facets"]["system"]["recall"] == 0.5


def test_overlap_mode_accepts_another_window_over_the_same_evidence() -> None:
    # The label quotes S1+S2, the model quotes S2+S3: the same sentence carries
    # the finding, but neither quote contains the other.
    golden = (
        "The regimen was chemotherapy. After two cycles the tumour shrank by thirty"
        " percent and the patient reported less pain."
    )
    produced = (
        "After two cycles the tumour shrank by thirty percent and the patient"
        " reported less pain. Disease was stable afterwards."
    )
    case = _case(claims=(_claim(golden, {"outcome": "tumour size"}),))

    for mode in ("exact", "contains"):
        report = score_case(
            case, [_produced(produced, {"outcome": "tumour size"})], match_quotes=mode
        )
        assert report["claims"]["matched"] == 0
    report = score_case(
        case, [_produced(produced, {"outcome": "tumour size"})], match_quotes="overlap"
    )
    assert report["claims"]["matched"] == 1
    assert report["facets"]["outcome"]["correct"] == 1


def test_overlap_mode_ignores_a_shared_few_words() -> None:
    case = _case(claims=(_claim("the patient reported less pain after two cycles of therapy", {}),))

    report = score_case(
        case,
        [_produced("the patient was stable and the disease did not progress", {})],
        match_quotes="overlap",
    )

    assert report["claims"]["matched"] == 0


def test_token_f1_separates_a_paraphrase_from_an_invention() -> None:
    """Exact comparison calls both a miss; overlap says which one it is."""
    case = _case(
        claims=(
            _claim(_QUOTE_A, {"system": "patients with psoriatic arthritis in moderate disease"}),
            _claim(_QUOTE_B, {"system": "gut"}),
        )
    )
    produced = [
        _produced(_QUOTE_A, {"system": "psoriatic arthritis patients with moderate disease"}),
        _produced(_QUOTE_B, {"system": "skin"}),
    ]

    report = score_report([case], {"c1": produced})
    system = report["totals"]["facets"]["system"]

    # Both are "wrong" to an exact comparison, which is exactly the problem:
    # one said the same thing in another order, the other changed the subject.
    assert system["wrong"] == 2
    assert system["token_pairs"] == 2
    assert (
        token_f1(
            "patients with psoriatic arthritis in moderate disease",
            "psoriatic arthritis patients with moderate disease",
        )
        > 0.8
    )
    assert token_f1("gut", "skin") == 0.0
    # The reported mean is the average of the pair, not a verdict on either.
    assert system["token_f1"] == pytest.approx(0.4608, abs=0.01)

    per_case = report["cases"][0]["token_f1"]["system"]
    assert per_case["pairs"] == 2
    assert per_case["mean"] == system["token_f1"]


def test_token_f1_is_one_for_another_word_order_and_zero_for_nothing_shared() -> None:
    assert token_f1("24 rats", "24 adult albino rats") > 0.5
    assert token_f1("dose dependent effect", "effect dependent dose") == 1.0
    assert token_f1("gut", "skin") == 0.0
    assert token_f1("", "") == 1.0


@given(st.text(max_size=40), st.text(max_size=40))
def test_token_f1_is_symmetric_and_bounded(left: str, right: str) -> None:
    score = token_f1(left, right)
    assert 0.0 <= score <= 1.0
    assert score == token_f1(right, left)


@given(st.text(max_size=40))
def test_token_f1_identical_phrases_score_one(text: str) -> None:
    assert token_f1(text, text) == 1.0
