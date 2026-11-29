"""Tests for the claim-level novelty check."""

from __future__ import annotations

import json

import pytest

from lise.cli import main
from lise.extractor import RawExtraction
from lise.kernel import SqliteKernel
from lise.models import Claim, EntityNode, Paper, ValidationError
from lise.novelty import (
    COMBINED_STATUSES,
    NOVELTY_PROMPT_VERSION,
    NOVELTY_SWAPPED_PROMPT,
    NOVELTY_SYSTEM_PROMPT,
    PRIOR_LEVELS,
    PriorClaim,
    build_novelty_prompt,
    cluster_key,
    combine_novelty,
    judge_novelty,
    parse_novelty,
    prepare_novelty,
    prior_claims,
    ranked_prior_claims,
)
from lise.service import attach_claim, attach_entity, attach_paper

_FACETS = {
    "system": "syngeneic mice",
    "intervention": "KD",
    "outcome": "tumor growth",
    "outcome_class": "tumor_burden",
    "direction": "decrease",
    "study_type": "in_vivo",
}
#: A claim written before outcome_class existed: the free-text outcome is the
#: only thing that can group it.
_LEGACY_FACETS = {key: value for key, value in _FACETS.items() if key != "outcome_class"}


def _verdict(model: str, status: str, prior: tuple[str, ...] = ()) -> dict[str, object]:
    return {"model": model, "status": status, "prior": list(prior), "justification": "because"}


def test_combine_novelty_needs_two_models() -> None:
    with pytest.raises(ValidationError, match="at least two"):
        combine_novelty([_verdict("a", "novel")])


def test_combine_novelty_refuses_an_unknown_status() -> None:
    with pytest.raises(ValidationError, match="unknown status"):
        combine_novelty([_verdict("a", "novel"), _verdict("b", "maybe")])


def test_two_models_that_agree_on_novel_keep_novel() -> None:
    result = combine_novelty([_verdict("a", "novel"), _verdict("b", "novel")])

    assert result["status"] == "novel"
    assert result["agreement"] == 1.0
    assert result["corroborated_prior"] == []


def test_known_needs_a_prior_cited_by_at_least_two_models() -> None:
    result = combine_novelty([_verdict("a", "known", ("c1",)), _verdict("b", "known", ("c1",))])

    assert result["status"] == "known"
    assert result["corroborated_prior"] == ["c1"]


def test_two_known_with_disjoint_priors_are_unstable_not_known() -> None:
    result = combine_novelty([_verdict("a", "known", ("c1",)), _verdict("b", "known", ("c2",))])

    assert result["status"] == "unstable"
    assert result["corroborated_prior"] == []


def test_one_known_alone_cannot_make_the_combined_status_known() -> None:
    result = combine_novelty([_verdict("a", "known", ("c1",)), _verdict("b", "novel")])

    assert result["status"] == "unstable"


def test_a_corroborated_prior_wins_over_one_model_missing_it() -> None:
    result = combine_novelty(
        [
            _verdict("a", "known", ("c1",)),
            _verdict("b", "known", ("c1",)),
            _verdict("c", "novel"),
        ]
    )

    assert result["status"] == "known"
    assert result["corroborated_prior"] == ["c1"]


def test_novel_and_contested_split_is_unstable_not_contested() -> None:
    result = combine_novelty([_verdict("a", "novel"), _verdict("b", "contested", ("c1",))])

    assert result["status"] == "unstable"


def test_two_contested_models_keep_contested() -> None:
    result = combine_novelty(
        [_verdict("a", "contested", ("c1",)), _verdict("b", "contested", ("c2",))]
    )

    assert result["status"] == "contested"


def test_combined_statuses_are_closed() -> None:
    assert set(COMBINED_STATUSES) == {"known", "contested", "novel", "unstable"}


def _paper(title: str, published_at: str) -> Paper:
    return Paper(
        title=title,
        authors=("Doe J",),
        year=2024,
        pmid=f"pmid-{title}",
        published_at=published_at,
    )


def _claim(paper_id: str, text: str, facets: dict[str, str] | None = None) -> Claim:
    quote = "The ketogenic diet slowed tumor growth in mice."
    return Claim(
        text=text,
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(100, 100 + len(quote)),
        facets=dict(facets or _FACETS),
    )


def _entities(kernel: SqliteKernel) -> None:
    attach_entity(
        kernel,
        EntityNode(type="chemical", label="ketogenic diet", aliases=("KD",)),
        session_id="s1",
    )
    attach_entity(kernel, EntityNode(type="phenotype", label="tumor growth"), session_id="s1")


def _corpus(kernel: SqliteKernel) -> tuple[str, str, str]:
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    prior = attach_claim(
        kernel,
        _claim(old, "The ketogenic diet slowed tumor growth"),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim(new, "The ketogenic diet did not slow tumor growth"),
        session_id="s1",
        require_artifact=False,
    )
    return prior, target, new


def _client(payloads: list[dict[str, object]]) -> object:
    class FakeClient:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: object) -> RawExtraction:
            payload = payloads[min(self.calls, len(payloads) - 1)]
            self.calls += 1
            return RawExtraction(raw_json=json.dumps(payload), model="fake")

    return FakeClient()


def test_prior_claims_are_earlier_and_from_other_papers(kernel: SqliteKernel) -> None:
    prior, target, new = _corpus(kernel)
    same_paper = attach_claim(
        kernel,
        _claim(new, "Another 2026 finding"),
        session_id="s1",
        require_artifact=False,
    )

    found = prior_claims(kernel, target)

    assert [item.claim_id for item in found] == [prior]
    assert same_paper not in {item.claim_id for item in found}


def test_as_of_moves_the_cutoff(kernel: SqliteKernel) -> None:
    _, target, _ = _corpus(kernel)

    assert prior_claims(kernel, target, as_of="2015-01-01") == ()
    assert len(prior_claims(kernel, target, as_of="2026-01-01")) == 1


def test_one_endpoint_in_two_wordings_shares_a_cluster(kernel: SqliteKernel) -> None:
    # The corpus says "tumor weight" in one paper and "tumor growth" in another;
    # the class is what makes them prior art of each other.
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    prior = attach_claim(
        kernel,
        _claim(old, "KD reduced tumor weight", {**_FACETS, "outcome": "tumor weight"}),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim(new, "KD reduced tumor growth", {**_FACETS, "outcome": "tumor growth"}),
        session_id="s1",
        require_artifact=False,
    )

    assert [item.claim_id for item in prior_claims(kernel, target)] == [prior]
    assert cluster_key(kernel, target) == cluster_key(kernel, prior)
    assert cluster_key(kernel, target)[1] == "outcome_class:tumor_burden"


def _claim_with(paper_id: str, text: str, **overrides: str) -> Claim:
    return _claim(paper_id, text, {**_FACETS, **overrides})


def test_ranked_priors_put_the_exact_combination_before_the_broad_arm(
    kernel: SqliteKernel,
) -> None:
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    combo = attach_paper(kernel, _paper("Combo", "2018-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    arm_prior = attach_claim(
        kernel,
        _claim_with(old, "KD slowed tumor growth"),
        session_id="s1",
        require_artifact=False,
    )
    combo_prior = attach_claim(
        kernel,
        _claim_with(combo, "KD plus rapamycin slowed tumor growth", intervention="KD + rapamycin"),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim_with(new, "KD plus rapamycin slowed tumor growth", intervention="KD + rapamycin"),
        session_id="s1",
        require_artifact=False,
    )

    found = ranked_prior_claims(kernel, target)

    assert [item.claim_id for item in found] == [combo_prior, arm_prior]
    # The plain KD claim has the same arm and endpoint, so it is stronger than
    # the broad class-only fallback.
    assert [item.level for item in found] == ["exact", "arm_endpoint"]
    assert PRIOR_LEVELS == ("exact", "arm_endpoint", "broad")


def test_a_different_endpoint_is_not_an_exact_prior(kernel: SqliteKernel) -> None:
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    attach_claim(
        kernel,
        _claim_with(old, "KD reduced tumor volume", outcome="tumor volume"),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim_with(new, "KD changed lung metastases", outcome="lung metastases"),
        session_id="s1",
        require_artifact=False,
    )

    found = ranked_prior_claims(kernel, target)

    assert [item.level for item in found] == ["broad"]


def test_the_same_endpoint_without_the_combination_is_an_arm_endpoint_prior(
    kernel: SqliteKernel,
) -> None:
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    attach_claim(
        kernel,
        _claim_with(old, "KD reduced tumor volume", outcome="tumor volume"),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim_with(
            new,
            "KD plus rapamycin reduced tumor volume",
            intervention="KD + rapamycin",
            outcome="tumor volume",
        ),
        session_id="s1",
        require_artifact=False,
    )

    found = ranked_prior_claims(kernel, target)

    assert [item.level for item in found] == ["arm_endpoint"]


def test_prepare_novelty_uses_the_ranked_priors(kernel: SqliteKernel) -> None:
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    combo = attach_paper(kernel, _paper("Combo", "2018-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    attach_claim(
        kernel,
        _claim_with(old, "KD slowed tumor growth"),
        session_id="s1",
        require_artifact=False,
    )
    attach_claim(
        kernel,
        _claim_with(combo, "KD plus rapamycin slowed tumor growth", intervention="KD + rapamycin"),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim_with(new, "KD plus rapamycin slowed tumor growth", intervention="KD + rapamycin"),
        session_id="s1",
        require_artifact=False,
    )

    (call,) = prepare_novelty(kernel, target, variants=1)

    assert [prior.level for prior in call.priors] == ["exact", "arm_endpoint"]


def test_a_prior_level_is_closed() -> None:
    with pytest.raises(ValidationError, match="prior level"):
        PriorClaim(
            claim_id="c1",
            citation_token="t1",
            text="one",
            quote="q",
            published_at="2016",
            level="close",
        )


def test_a_legacy_claim_joins_the_class_its_wording_names(
    kernel: SqliteKernel,
) -> None:
    # A claim written before the closed vocabulary has no outcome_class. Its
    # wording may still name exactly one class; then it joins that class instead
    # of holding a cluster of one. Ambiguous wording is refused, not guessed.
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    prior = attach_claim(
        kernel,
        _claim(old, "KD reduced tumor growth", _LEGACY_FACETS),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim(new, "KD reduced tumor growth"),
        session_id="s1",
        require_artifact=False,
    )

    assert [item.claim_id for item in prior_claims(kernel, target)] == [prior]
    assert cluster_key(kernel, target)[1] == "outcome_class:tumor_burden"


def test_an_ambiguous_legacy_outcome_is_not_guessed(kernel: SqliteKernel) -> None:
    _entities(kernel)
    paper = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    ambiguous = attach_claim(
        kernel,
        _claim(
            paper,
            "KD changed Iba-1 expression",
            {**_LEGACY_FACETS, "outcome": "Iba-1 expression"},
        ),
        session_id="s1",
        require_artifact=False,
    )

    assert cluster_key(kernel, ambiguous) is None


def test_an_unnamed_outcome_falls_back_to_its_free_text(kernel: SqliteKernel) -> None:
    # "other" is the model saying the list does not name the quantity: grouping
    # by the text keeps unlike endpoints apart.
    _entities(kernel)
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    prior = attach_claim(
        kernel,
        _claim(
            old,
            "KD reduced tumor growth",
            {**_FACETS, "outcome_class": "other"},
        ),
        session_id="s1",
        require_artifact=False,
    )
    target = attach_claim(
        kernel,
        _claim(
            new,
            "KD reduced tumor growth",
            {**_FACETS, "outcome_class": "other"},
        ),
        session_id="s1",
        require_artifact=False,
    )

    assert [item.claim_id for item in prior_claims(kernel, target)] == [prior]
    assert cluster_key(kernel, target)[1].startswith("outcome:")


def test_a_claim_outside_a_cluster_is_refused(kernel: SqliteKernel) -> None:
    _entities(kernel)
    paper = attach_paper(kernel, _paper("Odd", "2026-01-01"), session_id="s1")
    claim = attach_claim(
        kernel,
        _claim(
            paper,
            "Something else",
            {
                **_LEGACY_FACETS,
                "intervention": "unrelated compound",
                "outcome": "unrelated readout",
            },
        ),
        session_id="s1",
        require_artifact=False,
    )

    with pytest.raises(ValidationError, match="condition cluster"):
        prior_claims(kernel, claim)


def test_the_variants_reverse_the_order_and_reword_the_question(kernel: SqliteKernel) -> None:
    prior, target, new = _corpus(kernel)
    second = attach_claim(
        kernel,
        _claim(new, "A second earlier finding"),
        session_id="s1",
        require_artifact=False,
    )
    second_prior = PriorClaim(
        claim_id=second, citation_token="c2", text="second", quote="q", published_at="2018-01-01"
    )

    calls = prepare_novelty(kernel, target, variants=3)

    assert [call.variant for call in calls] == ["order", "reversed", "swapped"]
    assert calls[0].priors[0].claim_id == prior
    assert calls[1].priors == tuple(reversed(calls[0].priors))
    assert calls[2].prompt.messages[0]["content"] == NOVELTY_SWAPPED_PROMPT
    assert calls[0].prompt.messages[0]["content"] == NOVELTY_SYSTEM_PROMPT
    assert calls[0].prompt.prompt_version == NOVELTY_PROMPT_VERSION
    assert second_prior.claim_id not in [item.claim_id for item in calls[0].priors]


def test_build_refuses_an_empty_claim() -> None:
    with pytest.raises(ValidationError, match="non-empty claim"):
        build_novelty_prompt("   ", [])


@pytest.mark.parametrize(
    ("raw", "pattern"),
    [
        ("not json", "not valid JSON"),
        ("[]", "must be a JSON object"),
        ({"status": "maybe", "justification": "x"}, "unknown status"),
        ({"status": "known", "prior": [3], "justification": "x"}, "outside"),
        ({"status": "novel", "prior": [0], "justification": "x"}, "cannot name prior"),
        ({"status": "known", "prior": [0]}, "justification"),
        ({"status": "known", "prior": [0, 0], "justification": "x"}, "twice"),
        (
            {"status": "known", "prior": [0], "justification": "x", "mood": "y"},
            "unknown novelty key",
        ),
    ],
)
def test_parse_refuses_bad_answers(raw: object, pattern: str) -> None:
    priors = (
        PriorClaim(claim_id="c1", citation_token="t1", text="one", quote="q", published_at="2016"),
    )
    text = raw if isinstance(raw, str) else json.dumps(raw)

    with pytest.raises(ValidationError, match=pattern):
        parse_novelty(text, priors)


def test_judge_reports_the_majority_and_its_stability(kernel: SqliteKernel) -> None:
    _, target, _ = _corpus(kernel)
    client = _client(
        [
            {"status": "known", "prior": [0], "justification": "the 2016 claim says so"},
            {"status": "known", "prior": [0], "justification": "same finding, other order"},
            {"status": "contested", "prior": [0], "justification": "the wording doubts it"},
        ]
    )

    report = judge_novelty(kernel, target, client, variants=3)

    assert report["status"] == "known"
    assert report["stability"] == 0.667
    assert [item["variant"] for item in report["variants"]] == ["order", "reversed", "swapped"]
    assert report["priors"] == 1


def test_a_claim_without_prior_art_is_novel_without_a_model_call(kernel: SqliteKernel) -> None:
    _, target, _ = _corpus(kernel)

    class NoCall:
        def complete(self, prompt: object) -> RawExtraction:  # pragma: no cover - never used
            raise AssertionError("the model must not be called without prior art")

    report = judge_novelty(kernel, target, NoCall(), as_of="2010-01-01")

    assert report["status"] == "novel"
    assert report["priors"] == 0
    assert report["stability"] == 1.0


def test_the_novelty_command_prints_the_report(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        _, target, _ = _corpus(kernel)
    payload = {"status": "known", "prior": [0], "justification": "the 2016 claim"}
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: _client([payload]))

    code = main(
        ["novelty", "--db", str(db), "--claim", target, "--variants", "1", "--model", "fake"]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "known"
    assert report["model"] == "fake"


def test_a_combined_arm_clusters_by_its_whole_entity_set(kernel: SqliteKernel) -> None:
    _entities(kernel)
    epa, _ = attach_entity(kernel, EntityNode(type="chemical", label="EPA"), session_id="s1")
    ssri, _ = attach_entity(kernel, EntityNode(type="chemical", label="SSRI"), session_id="s1")
    old = attach_paper(kernel, _paper("Old", "2016-05-13"), session_id="s1")
    combo = attach_paper(kernel, _paper("Combo", "2018-05-13"), session_id="s1")
    new = attach_paper(kernel, _paper("New", "2026-11-16"), session_id="s1")
    first = attach_claim(
        kernel,
        _claim_with(old, "EPA plus SSRI slowed tumor growth", intervention="EPA + SSRI"),
        session_id="s1",
        require_artifact=False,
    )
    second = attach_claim(
        kernel,
        _claim_with(combo, "SSRI with EPA slowed tumor growth", intervention="SSRI + EPA"),
        session_id="s1",
        require_artifact=False,
    )
    single = attach_claim(
        kernel,
        _claim_with(new, "EPA slowed tumor growth", intervention="EPA"),
        session_id="s1",
        require_artifact=False,
    )

    assert cluster_key(kernel, first) == cluster_key(kernel, second)
    assert cluster_key(kernel, first) != cluster_key(kernel, single)
    assert cluster_key(kernel, first) is not None
    arm, _ = cluster_key(kernel, first)
    assert set(arm.removeprefix("intervention:").split("+")) == {epa, ssri}
    assert [item.claim_id for item in prior_claims(kernel, second)] == [first]


def test_an_unrecognised_arm_gets_a_text_key(kernel: SqliteKernel) -> None:
    _entities(kernel)
    paper = attach_paper(kernel, _paper("Odd", "2026-01-01"), session_id="s1")
    claim = attach_claim(
        kernel,
        _claim_with(paper, "Something else", intervention="unrelated compound"),
        session_id="s1",
        require_artifact=False,
    )

    assert cluster_key(kernel, claim) == (
        "intervention:unrelated compound",
        "outcome_class:tumor_burden",
    )


def test_a_claim_without_an_intervention_has_no_cluster(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper("Empty", "2026-01-01"), session_id="s1")
    facets = {key: value for key, value in _FACETS.items() if key != "intervention"}
    claim_id = attach_claim(
        kernel,
        _claim(paper_id, "Something was measured", facets),
        session_id="s1",
        require_artifact=False,
    )

    assert cluster_key(kernel, claim_id) is None
