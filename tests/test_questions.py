"""14.A — the question object: stable identity, versioned answers, honest diff."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.kernel import SCHEMA_VERSION, SqliteKernel
from lise.models import Claim, Paper, ValidationError, citation_token
from lise.questions import (
    append_answer,
    create_question,
    get_question,
    latest_version,
    list_questions,
    list_versions,
    question_diff,
)
from lise.service import attach_claim, attach_paper

RUN = "run-14"
TEXT = "The result is clear. More words follow."
QUOTE = "The result is clear"
CONFIG = {"model": "m1", "prompt_version": "v1", "seed": "7", "temperature": 0.2}


def _config(**changes: Any) -> dict[str, Any]:
    return {**CONFIG, **changes}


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
        session_id="s",
    )


def _state(
    paper_id: str, *, retracted: bool = False, allowed_use: str = "open"
) -> list[dict[str, Any]]:
    return [{"paper_id": paper_id, "retracted": retracted, "allowed_use": allowed_use}]


def _cited_token(kernel: SqliteKernel) -> str:
    """One real citation token the answer service must accept."""
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        kernel,
        Paper(title="T", authors=("A",), year=2024, pmid="pmid-14"),
        session_id="s",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    attach_claim(
        kernel,
        Claim(
            text=QUOTE,
            paper_id=paper_id,
            locator="p. 1",
            quote=QUOTE,
            quote_offsets=(0, len(QUOTE)),
        ),
        session_id="s",
        artifact_store=artifacts,
        require_artifact=True,
    )
    return citation_token(paper_id, (0, len(QUOTE)), QUOTE)


def _answer(kernel: SqliteKernel, question_id: str, paper_id: str, **kwargs: Any) -> int:
    base: dict[str, Any] = dict(
        answer={"summary": "a"},
        cited_tokens=(),
        corpus_state=_state(paper_id),
        config_state=CONFIG,
        note="",
    )
    base.update(kwargs)
    return append_answer(kernel, question_id, **base)


def test_schema_v12_creates_question_tables_indexes_and_triggers(kernel: SqliteKernel) -> None:
    assert SCHEMA_VERSION >= 12
    with kernel.locked() as conn:
        question_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(research_questions)")
        }
        version_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(question_versions)")
        }
        names = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('index','trigger')"
            )
        }
    assert {
        "id",
        "question_key",
        "text",
        "domain",
        "topic_id",
        "created_at",
        "created_by",
    } <= question_columns
    assert {
        "id",
        "question_id",
        "version",
        "run_id",
        "answer_sha256",
        "answer_chars",
        "answer",
        "cited_tokens",
        "corpus_state",
        "config_state",
        "note",
        "created_at",
    } <= version_columns
    assert {
        "idx_question_versions_question",
        "idx_question_versions_run",
        "research_questions_no_update",
        "research_questions_no_delete",
        "research_questions_no_replace",
        "question_versions_no_update",
        "question_versions_no_delete",
        "question_versions_no_replace",
        "question_versions_version_monotonic",
        "question_versions_require_answer_sha256",
    } <= names


def test_identity_key_is_stable_and_create_is_idempotent(kernel: SqliteKernel) -> None:
    first = create_question(kernel, "  Does X Reduce   Y? ")
    again = create_question(kernel, "does x reduce y?", topic_id="")

    material = json.dumps(
        ["does x reduce y?", "biomed", ""], ensure_ascii=False, separators=(",", ":")
    )
    expected = "q-" + hashlib.sha256(material.encode()).hexdigest()[:32]
    assert first == again
    assert get_question(kernel, first)["question_key"] == expected
    assert len(list_questions(kernel)) == 1


def test_rephrasing_creates_a_new_question_not_a_version(kernel: SqliteKernel) -> None:
    first = create_question(kernel, "Does X reduce Y?")
    second = create_question(kernel, "Does X lower Y?")
    paper_id = _paper(kernel, "pmid-rephrase")

    assert first != second
    assert _answer(kernel, first, paper_id) == 1
    assert _answer(kernel, second, paper_id) == 1
    assert [q["id"] for q in list_questions(kernel)] == [first, second]


def test_answers_append_monotonic_versions_with_a_canonical_digest(kernel: SqliteKernel) -> None:
    kernel.add_run(RUN)
    token = _cited_token(kernel)
    paper_id = _paper(kernel, "pmid-versions")
    question_id = create_question(kernel, "Does X reduce Y?")

    first = _answer(
        kernel, question_id, paper_id, run_id=RUN, cited_tokens=[token], answer={"b": 2, "a": 1}
    )
    second = _answer(kernel, question_id, paper_id, run_id=RUN, answer={"summary": "b"})

    versions = list_versions(kernel, question_id)
    assert (first, second) == (1, 2)
    assert latest_version(kernel, question_id) == 2
    canonical = json.dumps({"a": 1, "b": 2}, sort_keys=True, separators=(",", ":"))
    assert versions[0]["answer_sha256"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert versions[0]["answer"] == {"a": 1, "b": 2}
    assert versions[0]["cited_tokens"] == [token]
    assert versions[0]["config_state"] == CONFIG
    assert versions[1]["version"] == 2


def test_answer_over_the_canonical_budget_is_refused(kernel: SqliteKernel) -> None:
    paper_id = _paper(kernel, "pmid-budget")
    question_id = create_question(kernel, "Does X reduce Y?")
    with pytest.raises(ValidationError, match=r"answer is \d+ bytes"):
        _answer(kernel, question_id, paper_id, answer={"blob": "x" * 5000})
    assert list_versions(kernel, question_id) == []


def test_citation_outside_the_corpus_is_refused(kernel: SqliteKernel) -> None:
    paper_id = _paper(kernel, "pmid-cite")
    question_id = create_question(kernel, "Does X reduce Y?")
    with pytest.raises(ValidationError, match="not in the corpus"):
        _answer(kernel, question_id, paper_id, cited_tokens=["token-not-in-corpus"])
    assert list_versions(kernel, question_id) == []


def test_diff_isolates_a_new_paper(kernel: SqliteKernel) -> None:
    first, second = _paper(kernel, "pmid-a"), _paper(kernel, "pmid-b")
    question_id = create_question(kernel, "Does X reduce Y?")
    _answer(kernel, question_id, first)
    _answer(kernel, question_id, first, corpus_state=_state(first) + _state(second))

    diff = question_diff(kernel, question_id, 1, 2)
    assert diff == {
        "new_papers": [second],
        "removed_papers": [],
        "corpus_changes": [],
        "config_changes": {},
        "added_tokens": [],
        "removed_tokens": [],
        "answer_changed": False,
    }


def test_diff_isolates_retraction_and_license_changes(kernel: SqliteKernel) -> None:
    paper_id = _paper(kernel, "pmid-change")
    question_id = create_question(kernel, "Does X reduce Y?")
    _answer(kernel, question_id, paper_id)
    entity = kernel.corpus().get(paper_id)
    kernel.corpus().update_payload(
        paper_id,
        {
            **entity.payload,
            "is_retracted": True,
            "retraction_checked_at": "2026-02-01T00:00:00Z",
            "allowed_use": "unknown",
        },
    )
    _answer(
        kernel,
        question_id,
        paper_id,
        corpus_state=_state(paper_id, retracted=True, allowed_use="unknown"),
    )

    diff = question_diff(kernel, question_id, 1, 2)
    assert diff["new_papers"] == []
    assert diff["removed_papers"] == []
    assert diff["corpus_changes"] == [
        {"paper_id": paper_id, "field": "retracted", "from": False, "to": True},
        {"paper_id": paper_id, "field": "allowed_use", "from": "open", "to": "unknown"},
    ]
    assert diff["config_changes"] == {}
    assert diff["answer_changed"] is False


def test_diff_isolates_a_model_change(kernel: SqliteKernel) -> None:
    paper_id = _paper(kernel, "pmid-model")
    question_id = create_question(kernel, "Does X reduce Y?")
    _answer(kernel, question_id, paper_id)
    _answer(kernel, question_id, paper_id, config_state=_config(model="m2"))

    diff = question_diff(kernel, question_id, 1, 2)
    assert diff["config_changes"] == {"model": {"from": "m1", "to": "m2"}}
    assert diff["new_papers"] == []
    assert diff["removed_papers"] == []
    assert diff["corpus_changes"] == []
    assert diff["answer_changed"] is False


def test_diff_combines_all_three_reasons_without_merging_them(kernel: SqliteKernel) -> None:
    kernel.add_run(RUN)
    token = _cited_token(kernel)
    first = _paper(kernel, "pmid-combo-a")
    second = _paper(kernel, "pmid-combo-b")
    question_id = create_question(kernel, "Does X reduce Y?")
    _answer(kernel, question_id, first, cited_tokens=[token])
    entity = kernel.corpus().get(first)
    kernel.corpus().update_payload(
        first,
        {**entity.payload, "is_retracted": True, "retraction_checked_at": "2026-02-01T00:00:00Z"},
    )
    _answer(
        kernel,
        question_id,
        first,
        answer={"summary": "b"},
        cited_tokens=[],
        config_state=_config(model="m2"),
        corpus_state=_state(first, retracted=True) + _state(second),
    )

    diff = question_diff(kernel, question_id, 1, 2)
    assert diff["new_papers"] == [second]
    assert diff["removed_papers"] == []
    assert diff["corpus_changes"] == [
        {"paper_id": first, "field": "retracted", "from": False, "to": True}
    ]
    assert diff["config_changes"] == {"model": {"from": "m1", "to": "m2"}}
    assert diff["removed_tokens"] == [token]
    assert diff["added_tokens"] == []
    assert diff["answer_changed"] is True


def test_identical_answers_have_an_empty_diff(kernel: SqliteKernel) -> None:
    paper_id = _paper(kernel, "pmid-same")
    question_id = create_question(kernel, "Does X reduce Y?")
    _answer(kernel, question_id, paper_id)
    _answer(kernel, question_id, paper_id)

    diff = question_diff(kernel, question_id, 1, 2)
    assert all(not value for value in diff.values())
    assert diff["answer_changed"] is False


def test_database_refuses_rewrite_replacement_and_version_regression(
    kernel: SqliteKernel,
) -> None:
    paper_id = _paper(kernel, "pmid-trigger")
    question_id = create_question(kernel, "Does X reduce Y?")
    _answer(kernel, question_id, paper_id)
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute("UPDATE research_questions SET text = 'x' WHERE id = ?", (question_id,))
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute("DELETE FROM research_questions WHERE id = ?", (question_id,))
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO question_versions"
            " (id, question_id, version, answer_sha256, answer_chars, created_at)"
            " VALUES (?, ?, 1, 'aaa', 3, '2026-01-01')",
            ("forged", question_id),
        )
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO question_versions"
            " (id, question_id, version, answer_sha256, answer_chars, created_at)"
            " VALUES ('forged2', ?, 1, 'aaa', 3, '2026-01-01')",
            (question_id,),
        )
    with pytest.raises(sqlite3.IntegrityError), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO question_versions"
            " (id, question_id, version, answer_sha256, answer_chars, created_at)"
            " VALUES ('forged3', ?, 2, '', 3, '2026-01-01')",
            (question_id,),
        )
    assert len(list_versions(kernel, question_id)) == 1


def test_cli_creates_answers_and_reads_a_diff(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as setup:
        paper_id = _paper(setup, "pmid-cli")
    state = json.dumps(_state(paper_id))
    config = json.dumps(CONFIG)
    assert (
        main(["question", "--db", str(db), "create", "--text", "Does X reduce Y?", "--json"]) == 0
    )
    question_id = json.loads(capsys.readouterr().out)["id"]
    for value in ("a", "b"):
        assert (
            main(
                [
                    "question",
                    "--db",
                    str(db),
                    "answer",
                    "--id",
                    question_id,
                    "--answer",
                    json.dumps({"summary": value}),
                    "--corpus-state",
                    state,
                    "--config-state",
                    config,
                    "--json",
                ]
            )
            == 0
        )
        capsys.readouterr()
    assert main(["question", "--db", str(db), "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == question_id
    assert main(["question", "--db", str(db), "show", "--id", question_id, "--json"]) == 0
    assert capsys.readouterr().out
    assert (
        main(
            [
                "question",
                "--db",
                str(db),
                "diff",
                "--id",
                question_id,
                "--from",
                "1",
                "--to",
                "2",
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["answer_changed"] is True


def test_digest_is_bounded_even_for_non_string_json(kernel: SqliteKernel) -> None:
    paper_id = _paper(kernel, "pmid-nonjson")
    question_id = create_question(kernel, "Does X reduce Y?")
    with pytest.raises(ValidationError):
        _answer(kernel, question_id, paper_id, answer={"bad": object()})
    assert list_versions(kernel, question_id) == []
