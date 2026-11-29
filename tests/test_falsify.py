"""Tests for the adversarial falsifier read model."""

from __future__ import annotations

import json

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.extractor import RawExtraction
from lise.falsify import (
    FALSIFICATION_PROMPT_VERSION,
    FALSIFIER_SYSTEM_PROMPT,
    attempts,
    build_falsifier_prompt,
    falsify,
    parse_falsification,
    record_falsification,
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


def _hypothesis_with_claim(kernel: SqliteKernel) -> tuple[str, str]:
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
    return hypothesis_id, claim_id


def _report(
    hypothesis_id: str,
    claim_id: str,
    *,
    justification: str = "the in vivo null",
    test: str = "repeat the dose in vivo",
) -> dict[str, object]:
    return {
        "hypothesis_id": hypothesis_id,
        "hypothesis": _HYP,
        "model": "fake",
        "prompt_version": FALSIFICATION_PROMPT_VERSION,
        "claims_seen": 2,
        "counterexamples": [
            {
                "claim_id": claim_id,
                "citation_token": "c0ffee",
                "relation": None,
                "text": "ROCK inhibition did not raise phagocytosis in vivo",
                "justification": justification,
            }
        ],
        "limitation": "only in vitro",
        "test": test,
    }


def test_record_keeps_the_report_out_of_the_corpus(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    artifacts = InMemoryArtifactStore()
    before_links = len(kernel.corpus().links_of(hypothesis_id))
    before_versions = len(kernel.corpus().hypothesis_versions(hypothesis_id))

    result = record_falsification(
        kernel,
        artifacts,
        _report(hypothesis_id, claim_id),
        session_id="s1",
        run_id="r1",
    )

    assert result["recorded"] is True
    assert artifacts.has(str(result["artifact"])) is True
    stored = json.loads(artifacts.get(str(result["artifact"])))
    assert stored["hypothesis_id"] == hypothesis_id
    assert stored["counterexamples"][0]["justification"] == "the in vivo null"
    row = kernel.audit_page(1)[0]
    assert row["action"] == "record_falsification"
    assert row["run_id"] == "r1"
    assert str(result["artifact"]) in str(row["detail"])
    assert len(kernel.corpus().links_of(hypothesis_id)) == before_links
    assert len(kernel.corpus().hypothesis_versions(hypothesis_id)) == before_versions


def test_recording_the_same_report_twice_keeps_one_attempt(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    artifacts = InMemoryArtifactStore()
    report = _report(hypothesis_id, claim_id)

    first = record_falsification(kernel, artifacts, report, session_id="s1")
    second = record_falsification(kernel, artifacts, report, session_id="s1")

    assert first["recorded"] is True
    assert second["recorded"] is False
    assert second["artifact"] == first["artifact"]
    recorded = [row for row in kernel.audit_page(50) if row["action"] == "record_falsification"]
    assert len(recorded) == 1


def test_the_same_run_id_keeps_one_record_even_when_the_answer_changes(
    kernel: SqliteKernel,
) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    artifacts = InMemoryArtifactStore()
    first = record_falsification(
        kernel,
        artifacts,
        _report(hypothesis_id, claim_id, test="first"),
        session_id="s1",
        run_id="r1",
    )
    second = record_falsification(
        kernel,
        artifacts,
        _report(hypothesis_id, claim_id, test="second"),
        session_id="s1",
        run_id="r1",
    )

    assert first["recorded"] is True
    assert second["recorded"] is False
    assert second["artifact"] == first["artifact"]
    recorded = [row for row in kernel.audit_page(50) if row["action"] == "record_falsification"]
    assert len(recorded) == 1


def test_one_run_id_can_span_two_hypotheses(kernel: SqliteKernel) -> None:
    first_hypothesis, claim_id = _hypothesis_with_claim(kernel)
    second_hypothesis = create_hypothesis(kernel, "Does it lower glucose?", session_id="s1")
    artifacts = InMemoryArtifactStore()

    first = record_falsification(
        kernel, artifacts, _report(first_hypothesis, claim_id), session_id="s1", run_id="r1"
    )
    second = record_falsification(
        kernel, artifacts, _report(second_hypothesis, claim_id), session_id="s1", run_id="r1"
    )

    assert first["recorded"] is True
    assert second["recorded"] is True


def test_a_different_answer_is_recorded_as_a_second_attempt(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    artifacts = InMemoryArtifactStore()

    first = record_falsification(
        kernel, artifacts, _report(hypothesis_id, claim_id), session_id="s1"
    )
    second = record_falsification(
        kernel,
        artifacts,
        _report(hypothesis_id, claim_id, justification="the same null, sharper"),
        session_id="s1",
    )

    assert second["recorded"] is True
    assert second["artifact"] != first["artifact"]
    recorded = [row for row in kernel.audit_page(50) if row["action"] == "record_falsification"]
    assert len(recorded) == 2


def test_attempts_lists_only_this_hypothesis_newest_first(kernel: SqliteKernel) -> None:
    first_hypothesis, claim_id = _hypothesis_with_claim(kernel)
    second_hypothesis = create_hypothesis(kernel, "Does it lower glucose?", session_id="s1")
    artifacts = InMemoryArtifactStore()
    record_falsification(
        kernel, artifacts, _report(first_hypothesis, claim_id, test="first"), session_id="s1"
    )
    record_falsification(
        kernel, artifacts, _report(first_hypothesis, claim_id, test="second"), session_id="s1"
    )
    record_falsification(
        kernel, artifacts, _report(second_hypothesis, claim_id, test="other"), session_id="s1"
    )

    result = attempts(kernel, first_hypothesis, artifacts=artifacts)

    assert result["count"] == 2
    assert [item["report"]["test"] for item in result["attempts"]] == ["second", "first"]
    assert all(item["problem"] is None for item in result["attempts"])


def test_attempts_without_a_store_keeps_metadata_only(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    record_falsification(
        kernel, InMemoryArtifactStore(), _report(hypothesis_id, claim_id), session_id="s1"
    )

    (item,) = attempts(kernel, hypothesis_id)["attempts"]

    assert item["report"] is None
    assert item["problem"] is None
    assert item["counterexamples"] == 1
    assert len(str(item["artifact"])) == 64


def test_record_refuses_a_hypothesis_id_with_whitespace(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()

    with pytest.raises(ValidationError, match="hypothesis_id"):
        record_falsification(
            kernel,
            artifacts,
            _report("h 1", "c1"),
            session_id="s1",
        )
    assert kernel.audit_page(10) == []


def test_record_refuses_an_unknown_hypothesis(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()

    with pytest.raises(ValidationError, match="unknown hypothesis"):
        record_falsification(
            kernel,
            artifacts,
            _report("missing", "c1"),
            session_id="s1",
        )
    assert kernel.audit_page(10) == []


def test_attempts_refuses_an_unreadable_record_row(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    record_falsification(
        kernel, InMemoryArtifactStore(), _report(hypothesis_id, claim_id), session_id="s1"
    )
    kernel.add_audit("agent", "record_falsification", "s1", "falsification broken")

    with pytest.raises(ValidationError, match="unreadable"):
        attempts(kernel, hypothesis_id)


def test_attempts_with_a_zero_limit_lists_nothing(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    record_falsification(
        kernel, InMemoryArtifactStore(), _report(hypothesis_id, claim_id), session_id="s1"
    )

    assert attempts(kernel, hypothesis_id, limit=0)["attempts"] == []


def test_attempts_names_a_missing_artifact(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _hypothesis_with_claim(kernel)
    record_falsification(
        kernel, InMemoryArtifactStore(), _report(hypothesis_id, claim_id), session_id="s1"
    )

    (item,) = attempts(kernel, hypothesis_id, artifacts=InMemoryArtifactStore())["attempts"]

    assert item["report"] is None
    assert "missing" in str(item["problem"])


def _record_through_cli(db, artifacts, hypothesis_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "counterexamples": [{"index": 0, "justification": "the in vitro bound"}],
        "limitation": "in vitro only",
        "test": "repeat in vivo",
    }
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: _client(payload))
    code = main(
        [
            "falsify",
            "--db",
            str(db),
            "--hypothesis",
            hypothesis_id,
            "--model",
            "fake",
            "--record",
            "--artifacts",
            str(artifacts),
        ]
    )
    assert code == 0


def test_the_falsify_command_records_when_asked(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    artifacts = tmp_path / "artifacts"
    with SqliteKernel(db) as kernel:
        hypothesis_id, _ = _hypothesis_with_claim(kernel)

    _record_through_cli(db, artifacts, hypothesis_id, monkeypatch)
    capsys.readouterr()

    with SqliteKernel(db) as kernel:
        recorded = [row for row in kernel.audit_page(20) if row["action"] == "record_falsification"]
    assert len(recorded) == 1
    assert list(artifacts.rglob("*.txt.gz"))


def test_recording_defaults_to_the_database_artifacts(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db) as kernel:
        hypothesis_id, _ = _hypothesis_with_claim(kernel)
    payload = {
        "counterexamples": [],
        "limitation": None,
        "test": "repeat in vivo",
    }
    monkeypatch.setattr("lise.cli._build_llm_client", lambda args, cache: _client(payload))

    code = main(
        ["falsify", "--db", str(db), "--hypothesis", hypothesis_id, "--model", "fake", "--record"]
    )

    assert code == 0
    assert (tmp_path / "lise.db.artifacts").is_dir()
    report = json.loads(capsys.readouterr().out)
    assert report["record"]["recorded"] is True


def test_the_attempts_command_prints_recorded_attempts(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    artifacts = tmp_path / "artifacts"
    with SqliteKernel(db) as kernel:
        hypothesis_id, _ = _hypothesis_with_claim(kernel)
    _record_through_cli(db, artifacts, hypothesis_id, monkeypatch)
    capsys.readouterr()

    code = main(
        [
            "attempts",
            "--db",
            str(db),
            "--hypothesis",
            hypothesis_id,
            "--artifacts",
            str(artifacts),
        ]
    )

    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["count"] == 1
    assert result["attempts"][0]["report"]["test"] == "repeat in vivo"
    assert result["attempts"][0]["problem"] is None


def test_attempts_refuses_an_unknown_hypothesis(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    with SqliteKernel(db):
        pass

    code = main(["attempts", "--db", str(db), "--hypothesis", "missing"])

    assert code == 1
    assert "unknown hypothesis" in capsys.readouterr().err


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
