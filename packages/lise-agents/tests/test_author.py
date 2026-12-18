"""Tests for the author layer: a synthesis is an append-only answer version."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from agents_helpers import Corpus

from lise.models import ValidationError
from lise.questions import get_question, list_questions, list_versions
from lise_agents.author import CONFIDENCE_LEVELS, Synthesis, record_synthesis

QUESTION = "Does compound X reduce tumor growth?"


def config_state(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "model": "test-model",
        "prompt_version": "test-prompt",
        "seed": "0",
        "temperature": 0.0,
    }
    values.update(overrides)
    return values


def synth(**overrides: Any) -> Synthesis:
    values: dict[str, Any] = {
        "text": "Compound X reduced tumor growth in treated mice.",
        "cited_claim_ids": (),
        "hypothesis_ids": (),
        "limitations": ("small sample",),
        "open_questions": ("Does the effect hold in humans?",),
        "confidence": "moderate",
    }
    values.update(overrides)
    return Synthesis(**values)


def write(
    corpus: Corpus,
    synthesis: Synthesis,
    *,
    question_id: str | None = None,
    question_text: str = QUESTION,
    config: dict[str, Any] | None = None,
    run_id: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    return record_synthesis(
        corpus.kernel,
        question_id=question_id,
        question_text=question_text,
        domain="biomed",
        topic_id="topic-17",
        synthesis=synthesis,
        run_id=run_id or corpus.run_id,
        session_id="agent-test",
        config_state=config if config is not None else config_state(),
        note=note,
    )


def token_of(corpus: Corpus, claim_id: str) -> str:
    entity = corpus.kernel.corpus().get(claim_id)
    assert entity is not None
    token = entity.payload["citation_token"]
    assert isinstance(token, str)
    return token


def test_confidence_levels_are_closed() -> None:
    assert CONFIDENCE_LEVELS == ("high", "moderate", "low")


def test_synthesis_creates_question_and_answer_version(corpus: Corpus) -> None:
    result = write(corpus, synth(cited_claim_ids=(corpus.claim_id,)), note="first synthesis")
    assert result["version"] == 1
    assert result["cited_tokens"] == [token_of(corpus, corpus.claim_id)]
    question = get_question(corpus.kernel, result["question_id"])
    assert question["text"] == QUESTION
    assert question["domain"] == "biomed"
    versions = list_versions(corpus.kernel, result["question_id"])
    assert len(versions) == 1
    version = versions[0]
    assert version["version"] == 1
    assert version["run_id"] == corpus.run_id
    assert version["note"] == "first synthesis"
    answer = version["answer"]
    assert answer == {
        "kind": "synthesis",
        "text": "Compound X reduced tumor growth in treated mice.",
        "cited_claim_ids": [corpus.claim_id],
        "hypothesis_ids": [],
        "limitations": ["small sample"],
        "open_questions": ["Does the effect hold in humans?"],
        "confidence": "moderate",
    }
    canonical = json.dumps(answer, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert result["answer_sha256"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert result["answer_sha256"] == version["answer_sha256"]
    assert version["cited_tokens"] == result["cited_tokens"]
    assert version["config_state"] == config_state()
    assert version["corpus_state"] == [
        {"paper_id": corpus.paper_id, "retracted": False, "allowed_use": "open"}
    ]


def test_reusing_a_question_appends_a_version(corpus: Corpus) -> None:
    first = write(corpus, synth())
    second = write(corpus, synth(text="An updated synthesis."), question_id=first["question_id"])
    assert second["question_id"] == first["question_id"]
    assert second["version"] == 2
    assert len(list_versions(corpus.kernel, first["question_id"])) == 2
    assert len(list_questions(corpus.kernel)) == 1


def test_cited_tokens_and_corpus_state_come_from_stored_claims(corpus: Corpus) -> None:
    result = write(
        corpus,
        synth(
            text="The two papers disagree.",
            cited_claim_ids=(corpus.claim_id, corpus.second_claim_id, corpus.claim_id),
            confidence="high",
        ),
    )
    version = list_versions(corpus.kernel, result["question_id"])[0]
    expected_tokens = sorted(
        [token_of(corpus, corpus.claim_id), token_of(corpus, corpus.second_claim_id)]
    )
    assert result["cited_tokens"] == expected_tokens
    assert version["answer"]["cited_claim_ids"] == [corpus.claim_id, corpus.second_claim_id]
    assert [row["paper_id"] for row in version["corpus_state"]] == sorted(
        [corpus.paper_id, corpus.second_paper_id]
    )
    assert all(row["allowed_use"] == "open" for row in version["corpus_state"])
    assert all(row["retracted"] is False for row in version["corpus_state"])


def test_unknown_claim_or_hypothesis_is_refused(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="unknown claim"):
        write(corpus, synth(cited_claim_ids=("claim-does-not-exist",)))
    with pytest.raises(ValidationError, match="unknown hypothesis"):
        write(corpus, synth(hypothesis_ids=("hyp-does-not-exist",)))
    with pytest.raises(ValidationError, match="unknown question"):
        write(corpus, synth(), question_id="question-does-not-exist")
    assert list_questions(corpus.kernel) == []


def test_invalid_confidence_is_refused(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="unknown confidence"):
        write(corpus, synth(confidence="certain"))


def test_oversized_answer_is_refused(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="bytes"):
        write(corpus, synth(text="x" * 5000, cited_claim_ids=(corpus.claim_id,)))
    assert list_questions(corpus.kernel) == []


def test_bad_config_state_is_refused(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="config_state"):
        write(corpus, synth(), config={"model": "test-model"})


def test_empty_text_is_refused(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="non-empty text"):
        write(corpus, synth(text="   "))


def test_unknown_run_is_refused(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="unknown run"):
        write(corpus, synth(cited_claim_ids=(corpus.claim_id,)), run_id="no-run")


def test_note_is_bounded(corpus: Corpus) -> None:
    with pytest.raises(ValidationError, match="note is larger"):
        record_synthesis(
            corpus.kernel,
            question_id=None,
            question_text=QUESTION,
            domain="biomed",
            topic_id=None,
            synthesis=synth(),
            run_id=corpus.run_id,
            session_id="agent-test",
            config_state=config_state(),
            note="x" * 5000,
        )
