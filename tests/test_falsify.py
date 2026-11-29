"""Tests for the adversarial falsifier read model."""

from __future__ import annotations

import json

import pytest

from lise.cli import main
from lise.extractor import RawExtraction
from lise.falsify import (
    FALSIFICATION_PROMPT_VERSION,
    FALSIFIER_SYSTEM_PROMPT,
    build_falsifier_prompt,
    falsify,
    parse_falsification,
)
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError
from lise.service import add_evidence, attach_claim, attach_paper, create_hypothesis

_HYP = "Does ROCK inhibition raise phagocytosis?"
_QUOTE = "ROCK inhibition raised phagocytosis in RPE cells"


def _paper(pmid: str = "pmid-1") -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid=pmid)


def _claim(paper_id: str, text: str = "ROCK inhibition raises phagocytosis") -> Claim:
    return Claim(
        text=text,
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(0, len(_QUOTE)),
    )


def _client(payload: dict[str, object]) -> object:
    class FakeClient:
        def complete(self, prompt: object) -> RawExtraction:
            return RawExtraction(raw_json=json.dumps(payload), model="fake")

    return FakeClient()


def test_the_prompt_carries_the_hypothesis_and_every_claim() -> None:
    claims = [{"id": "c1", "text": "A", "quote": "q", "facets": {"system": "mice"}}]

    prompt = build_falsifier_prompt(_HYP, claims)

    assert prompt.prompt_version == FALSIFICATION_PROMPT_VERSION
    assert prompt.messages[0]["content"] == FALSIFIER_SYSTEM_PROMPT
    assert _HYP in prompt.text
    assert "[0] A" in prompt.text
    assert "system=mice" in prompt.text


def test_the_prompt_refuses_empty_inputs() -> None:
    with pytest.raises(ValidationError, match="hypothesis"):
        build_falsifier_prompt("   ", [{"id": "c1"}])
    with pytest.raises(ValidationError, match="claim"):
        build_falsifier_prompt(_HYP, [])


@pytest.mark.parametrize(
    ("raw", "pattern"),
    [
        ("not json", "not valid JSON"),
        ("[]", "must be a JSON object"),
        ({"test": "x", "mood": "happy"}, "unknown falsification key"),
        ({"counterexamples": [], "limitation": None}, "non-empty test"),
        ({"test": "x", "counterexamples": [{"index": 2, "justification": "j"}]}, "outside"),
        (
            {
                "test": "x",
                "counterexamples": [
                    {"index": 0, "justification": "a"},
                    {"index": 0, "justification": "b"},
                ],
            },
            "twice",
        ),
        ({"test": "x", "counterexamples": [{"index": 0, "justification": " "}]}, "justification"),
        ({"test": "x", "counterexamples": [{"index": True, "justification": "j"}]}, "integer"),
        ({"test": "x", "limitation": "  "}, "limitation"),
    ],
)
def test_parse_refuses_bad_answers(raw: object, pattern: str) -> None:
    claims = [{"id": "c1"}, {"id": "c2"}]
    text = raw if isinstance(raw, str) else json.dumps(raw)

    with pytest.raises(ValidationError, match=pattern):
        parse_falsification(text, claims)


def test_parse_accepts_a_missing_limitation_and_no_counterexample() -> None:
    result = parse_falsification(
        json.dumps({"counterexamples": [], "limitation": None, "test": "repeat in vivo"}),
        [{"id": "c1"}],
    )

    assert result.counterexamples == ()
    assert result.limitation is None
    assert result.test == "repeat in vivo"


def test_falsify_names_a_counterexample_and_writes_nothing(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    supported = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    candidate = attach_claim(
        kernel,
        _claim(paper_id, text="ROCK inhibition did not raise phagocytosis in vivo"),
        session_id="s1",
        require_artifact=False,
    )
    hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        supported,
        relation="supports",
        justification="the in vitro result",
        session_id="s1",
    )
    before = len(kernel.corpus().links_of(hypothesis_id))
    index = sorted([supported, candidate]).index(candidate)
    report = falsify(
        kernel,
        hypothesis_id,
        _client(
            {
                "counterexamples": [{"index": index, "justification": "the in vivo null"}],
                "limitation": "only in vitro",
                "test": "repeat the dose in vivo",
            }
        ),
    )

    assert report["claims_seen"] >= 2
    (example,) = report["counterexamples"]
    assert example["claim_id"] == candidate
    assert str(example["citation_token"]).startswith("c")
    assert example["relation"] is None
    assert report["limitation"] == "only in vitro"
    assert report["test"] == "repeat the dose in vivo"
    assert len(kernel.corpus().links_of(hypothesis_id)) == before


def test_the_falsify_command_prints_the_report(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(kernel, _paper(), session_id="s1")
        claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
        hypothesis_id = create_hypothesis(kernel, _HYP, session_id="s1")
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="supports",
            justification="the in vitro result",
            session_id="s1",
        )
    payload = {
        "counterexamples": [{"index": 0, "justification": "the in vitro bound"}],
        "limitation": "in vitro only",
        "test": "repeat in vivo",
    }
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: _client(payload))

    code = main(["falsify", "--db", str(db), "--hypothesis", hypothesis_id, "--model", "fake"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["model"] == "fake"
    assert report["test"] == "repeat in vivo"
    assert report["counterexamples"][0]["claim_id"] == claim_id


def test_falsify_refuses_a_missing_or_wrong_hypothesis(kernel: SqliteKernel) -> None:
    class NoCall:
        def complete(self, prompt: object) -> RawExtraction:  # pragma: no cover - never used
            raise AssertionError("the model must not be called")

    with pytest.raises(ValidationError, match="unknown hypothesis"):
        falsify(kernel, "missing", NoCall())

    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    with pytest.raises(ValidationError, match="not a hypothesis"):
        falsify(kernel, claim_id, NoCall())
