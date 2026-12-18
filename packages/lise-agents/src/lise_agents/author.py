"""Authorial layer: a synthesis is an append-only version of a question answer."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lise.kernel import LiseStore
from lise.models import MAX_PAYLOAD_BYTES, ValidationError
from lise.questions import append_answer, create_question, get_question

__all__ = ["CONFIDENCE_LEVELS", "Synthesis", "record_synthesis"]

CONFIDENCE_LEVELS = ("high", "moderate", "low")


@dataclass(frozen=True)
class Synthesis:
    """The answer an agent proposes, before the corpus validates and stores it."""

    text: str
    cited_claim_ids: tuple[str, ...] = ()
    hypothesis_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    open_questions: tuple[str, ...] = ()
    confidence: str = "moderate"


def _canonical_answer(answer: Mapping[str, Any]) -> str:
    """Canonical JSON, byte-identical to the digest in lise.questions."""
    return json.dumps(answer, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _unique_strings(value: Sequence[str], field: str) -> list[str]:
    """Validate a list of ids/notes and drop repeats without changing order."""
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValidationError(f"{field} must be a list of strings")
    seen: set[str] = set()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValidationError(f"{field} entries must be non-empty strings")
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def record_synthesis(
    store: LiseStore,
    *,
    question_id: str | None,
    question_text: str,
    domain: str,
    topic_id: str | None,
    synthesis: Synthesis,
    run_id: str,
    session_id: str,
    config_state: Mapping[str, Any],
    note: str = "",
) -> dict[str, Any]:
    """Append one synthesis version and return its id, version and digest.

    Every cited id is checked against the corpus: claim tokens and the state of
    their papers are taken from stored rows, never from the model answer.
    """
    if not isinstance(synthesis, Synthesis):
        raise ValidationError("synthesis must be a Synthesis")
    if not isinstance(synthesis.text, str) or not synthesis.text.strip():
        raise ValidationError("a synthesis needs non-empty text")
    if synthesis.confidence not in CONFIDENCE_LEVELS:
        raise ValidationError(
            f"unknown confidence {synthesis.confidence!r}: expected one of {CONFIDENCE_LEVELS}"
        )
    if question_id is not None and not isinstance(question_id, str):
        raise ValidationError("question_id must be a string or None")
    if not isinstance(note, str):
        raise ValidationError("note must be a string")
    if len(note.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValidationError(f"note is larger than {MAX_PAYLOAD_BYTES} bytes")

    cited_ids = _unique_strings(synthesis.cited_claim_ids, "cited_claim_ids")
    hypothesis_ids = _unique_strings(synthesis.hypothesis_ids, "hypothesis_ids")
    limitations = _unique_strings(synthesis.limitations, "limitations")
    open_questions = _unique_strings(synthesis.open_questions, "open_questions")

    corpus = store.corpus()
    tokens: list[str] = []
    by_paper: dict[str, dict[str, Any]] = {}
    for claim_id in cited_ids:
        claim = corpus.get(claim_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"cited_claim_ids names unknown claim {claim_id!r}")
        token = claim.payload.get("citation_token")
        if not isinstance(token, str) or not token:
            raise ValidationError(f"claim {claim_id!r} has no citation token")
        tokens.append(token)
        paper_id = claim.payload.get("paper_id")
        if not isinstance(paper_id, str) or not paper_id:
            raise ValidationError(f"claim {claim_id!r} cites no paper")
        paper = corpus.get(paper_id)
        if paper is None or paper.kind != "paper":
            raise ValidationError(f"claim {claim_id!r} cites unknown paper {paper_id!r}")
        by_paper[paper_id] = {
            "paper_id": paper_id,
            "retracted": bool(paper.payload.get("is_retracted", False)),
            "allowed_use": paper.payload.get("allowed_use") or "unknown",
        }
    for hypothesis_id in hypothesis_ids:
        hypothesis = corpus.get(hypothesis_id)
        if hypothesis is None or hypothesis.kind != "hypothesis":
            raise ValidationError(f"hypothesis_ids names unknown hypothesis {hypothesis_id!r}")

    answer: dict[str, Any] = {
        "kind": "synthesis",
        "text": synthesis.text,
        "cited_claim_ids": cited_ids,
        "hypothesis_ids": hypothesis_ids,
        "limitations": limitations,
        "open_questions": open_questions,
        "confidence": synthesis.confidence,
    }
    body = _canonical_answer(answer)
    size = len(body.encode("utf-8"))
    if size > MAX_PAYLOAD_BYTES:
        raise ValidationError(f"answer is {size} bytes; the limit is {MAX_PAYLOAD_BYTES}")

    resolved_id: str
    if question_id:
        get_question(store, question_id)
        resolved_id = question_id
    else:
        resolved_id = create_question(
            store,
            question_text,
            domain=domain,
            topic_id=topic_id or "",
            created_by=session_id or "agent",
        )

    cited_tokens = sorted(set(tokens))
    corpus_state = [by_paper[key] for key in sorted(by_paper)]
    version = append_answer(
        store,
        resolved_id,
        answer=answer,
        run_id=run_id,
        cited_tokens=cited_tokens,
        corpus_state=corpus_state,
        config_state=config_state,
        note=note,
    )
    return {
        "question_id": resolved_id,
        "version": version,
        "answer_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "cited_tokens": cited_tokens,
    }
