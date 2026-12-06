"""Review fixes for the question object and evidence certainty."""

from __future__ import annotations

import hashlib
import sqlite3
import unicodedata
from typing import Any

import pytest

from lise.eval import retraction_free_rate
from lise.falsify import prepare_falsification
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError
from lise.questions import (
    QUESTION_DIFF_KEYS,
    append_answer,
    create_question,
    list_versions,
    question_diff,
    question_key_for,
)
from lise.service import (
    add_evidence,
    attach_claim,
    attach_paper,
    citecheck,
    create_hypothesis,
    evidence_of,
)

_QUOTE = "The result is clear and stable"


def _config(**changes: Any) -> dict[str, Any]:
    return {"model": "m1", "prompt_version": "v1", "seed": "7", "temperature": 0.2, **changes}


def _paper(
    kernel: SqliteKernel,
    pmid: str,
    *,
    retracted: bool = False,
    allowed_use: str = "open",
) -> str:
    return attach_paper(
        kernel,
        Paper(
            title=f"Paper {pmid}",
            authors=("Doe J",),
            year=2024,
            pmid=pmid,
            allowed_use=allowed_use,
            is_retracted=retracted,
            retraction_checked_at="2026-01-01T00:00:00Z" if retracted else "",
        ),
        session_id="s1",
    )


def _state(
    kernel: SqliteKernel,
    paper_id: str,
    *,
    retracted: bool | None = None,
    allowed_use: str | None = None,
) -> list[dict[str, Any]]:
    payload = kernel.corpus().get(paper_id).payload
    return [
        {
            "paper_id": paper_id,
            "retracted": bool(payload.get("is_retracted", False))
            if retracted is None
            else retracted,
            "allowed_use": str(payload.get("allowed_use") or "unknown")
            if allowed_use is None
            else allowed_use,
        }
    ]


def _answer(
    kernel: SqliteKernel, question_id: str, state: list[dict[str, Any]], **kwargs: Any
) -> int:
    return append_answer(
        kernel,
        question_id,
        answer=kwargs.pop("answer", {"summary": "a"}),
        corpus_state=state,
        config_state=kwargs.pop("config_state", _config()),
        **kwargs,
    )


def _one_claim(kernel: SqliteKernel) -> tuple[str, str, str]:
    paper_id = _paper(kernel, "pmid-one")
    claim_id = attach_claim(
        kernel,
        Claim(
            text=_QUOTE,
            paper_id=paper_id,
            locator="p.1",
            quote=_QUOTE,
            quote_offsets=(0, len(_QUOTE)),
        ),
        session_id="s1",
        require_artifact=False,
    )
    hypothesis_id = create_hypothesis(kernel, "Does the result hold?", session_id="s1")
    return hypothesis_id, claim_id, paper_id


# --- MAJOR 1: unambiguous question identity ---------------------------------


def test_question_key_cannot_collide_on_delimiter_or_case(kernel: SqliteKernel) -> None:
    first = question_key_for("a", domain="b|c", topic_id="")
    second = question_key_for("a|b", domain="c", topic_id="")
    assert first != second
    assert question_key_for("café", domain="Biomed") == question_key_for(
        unicodedata.normalize("NFD", "café"), domain="biomed"
    )
    assert len(first.removeprefix("q-")) == 32
    assert create_question(kernel, "a", domain="b|c") != create_question(kernel, "a|b", domain="c")


# --- MAJOR 2: corpus_state is checked at append time -------------------------


def test_append_answer_refuses_a_paper_absent_from_the_corpus(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    with pytest.raises(ValidationError, match="unknown paper"):
        _answer(
            kernel, question_id, [{"paper_id": "ghost", "retracted": False, "allowed_use": "open"}]
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [("retracted", True), ("allowed_use", "unknown")],
)
def test_append_answer_refuses_state_that_disagrees_with_the_paper(
    kernel: SqliteKernel, field: str, value: object
) -> None:
    question_id = create_question(kernel, "Does it hold?")
    paper_id = _paper(kernel, "pmid-2")
    state = _state(kernel, paper_id, **{field: value})
    with pytest.raises(ValidationError, match="corpus_state"):
        _answer(kernel, question_id, state)


def test_answer_snapshot_survives_a_later_paper_status_change(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    paper_id = _paper(kernel, "pmid-3")
    _answer(kernel, question_id, _state(kernel, paper_id))
    entity = kernel.corpus().get(paper_id)
    kernel.corpus().update_payload(
        paper_id,
        {**entity.payload, "is_retracted": True, "retraction_checked_at": "2026-02-01T00:00:00Z"},
    )
    _answer(kernel, question_id, _state(kernel, paper_id))

    versions = list_versions(kernel, question_id)
    assert versions[0]["corpus_state"][0]["retracted"] is False
    assert versions[1]["corpus_state"][0]["retracted"] is True


# --- MAJOR 3: removed papers are their own reason ----------------------------


def test_diff_reports_removed_papers_without_merging_causes(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    first, second = _paper(kernel, "pmid-a"), _paper(kernel, "pmid-b")
    state = _state(kernel, first) + _state(kernel, second)
    _answer(kernel, question_id, state)
    _answer(kernel, question_id, _state(kernel, first))

    diff = question_diff(kernel, question_id, 1, 2)
    assert "removed_papers" in QUESTION_DIFF_KEYS
    assert set(diff) == set(QUESTION_DIFF_KEYS)
    assert diff["removed_papers"] == [second]
    assert diff["new_papers"] == []
    assert diff["answer_changed"] is False


# --- MAJOR 4: the database refuses a certainty bypass ------------------------


@pytest.mark.parametrize(
    ("certainty", "reasons"),
    [("low", "[]"), ("high", '["risk_of_bias"]'), ("low", "not-json")],
)
def test_certainty_trigger_refuses_raw_bypass(
    kernel: SqliteKernel, certainty: str, reasons: str
) -> None:
    hypothesis_id, claim_id, _ = _one_claim(kernel)
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_links"
            " (src_id, dst_id, rel, version, confidence, reviewer_id, created_at,"
            "  justification, source, certainty, certainty_reasons)"
            " VALUES (?, ?, 'mentions', 1, 1.0, 'agent', '2026-01-01', 'why', 'p', ?, ?)",
            (hypothesis_id, claim_id, certainty, reasons),
        )


# --- MINORS ------------------------------------------------------------------


def test_answer_overflow_error_names_the_answer(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    paper_id = _paper(kernel, "pmid-overflow")
    with pytest.raises(ValidationError, match=r"answer is \d+ bytes"):
        _answer(kernel, question_id, _state(kernel, paper_id), answer={"blob": "x" * 5000})


def test_version_trigger_rejects_a_gap(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    paper_id = _paper(kernel, "pmid-gap")
    _answer(kernel, question_id, _state(kernel, paper_id))
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO question_versions"
            " (id, question_id, version, answer_sha256, answer_chars, created_at)"
            " VALUES ('gap', ?, 3, ?, 1, '2026-01-01')",
            (question_id, hashlib.sha256(b"x").hexdigest()),
        )


def test_append_answer_refuses_an_unknown_run(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    paper_id = _paper(kernel, "pmid-run")
    with pytest.raises(ValidationError, match="unknown run"):
        _answer(kernel, question_id, _state(kernel, paper_id), run_id="no-such-run")


def test_diff_refuses_an_unknown_version(kernel: SqliteKernel) -> None:
    question_id = create_question(kernel, "Does it hold?")
    paper_id = _paper(kernel, "pmid-diff")
    _answer(kernel, question_id, _state(kernel, paper_id))
    with pytest.raises(ValidationError, match="unknown version"):
        question_diff(kernel, question_id, 1, 2)


def test_non_directional_edges_are_not_evidence(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id, _ = _one_claim(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="context",
        justification="background only",
        session_id="s1",
    )
    assert evidence_of(kernel, hypothesis_id) == []
    check = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert check.ok is False
    assert "the hypothesis cites no evidence" in check.problems


def test_falsify_and_eval_ignore_non_directional_edges(kernel: SqliteKernel) -> None:
    plain = create_hypothesis(kernel, "Does the result hold?", session_id="s1")
    contextual = create_hypothesis(kernel, "Does the result hold?", session_id="s1")
    paper_id = _paper(kernel, "pmid-eval")
    claim_id = attach_claim(
        kernel,
        Claim(
            text=_QUOTE,
            paper_id=paper_id,
            locator="p.1",
            quote=_QUOTE,
            quote_offsets=(0, len(_QUOTE)),
        ),
        session_id="s1",
        require_artifact=False,
    )
    add_evidence(
        kernel,
        contextual,
        claim_id,
        relation="refines",
        justification="a narrower statement",
        session_id="s1",
    )
    before = prepare_falsification(kernel, plain, candidates=5)
    after = prepare_falsification(kernel, contextual, candidates=5)
    assert [(c["id"], c["relation"]) for c in before.claims] == [
        (c["id"], c["relation"]) for c in after.claims
    ]
    states = retraction_free_rate(
        kernel, [kernel.corpus().get(plain), kernel.corpus().get(contextual)]
    )
    assert states["no_evidence"] == 2
