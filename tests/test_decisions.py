"""13.A — the decision journal: append-only, explained, provenance-checked."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.decisions import (
    DECISION_ACTIONS,
    DECISION_STAGES,
    REASON_CODES,
    decision_trace,
    list_decisions,
    record_decision,
)
from lise.kernel import SCHEMA_VERSION, SqliteKernel
from lise.models import Claim, Paper, ValidationError, citation_token
from lise.service import attach_claim, attach_paper

RUN = "run-13"
TEXT = "The result is clear. More words follow."
QUOTE = "The result is clear"


def _run(kernel: SqliteKernel) -> None:
    kernel.add_run(RUN, model="m", prompt_version="v1", seed="7")


def _record(kernel: SqliteKernel, **kwargs: object) -> str:
    base = dict(
        stage="screen",
        subject_kind="paper",
        subject_id="paper-1",
        action="rejected",
        reason="outside the year window",
        reason_code="year_cutoff",
    )
    base.update(kwargs)
    return record_decision(kernel, RUN, **base)  # type: ignore[arg-type]


def _cited_claim(kernel: SqliteKernel, artifacts: InMemoryArtifactStore) -> str:
    paper_id = attach_paper(
        kernel,
        Paper(title="T", authors=("A",), year=2024, pmid="pmid-13"),
        session_id="s",
        artifact_store=artifacts,
        artifact_text=TEXT,
        run_id=RUN,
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
        run_id=RUN,
    )
    return citation_token(paper_id, (0, len(QUOTE)), QUOTE)


def test_schema_v11_creates_the_immutable_journal(kernel: SqliteKernel) -> None:
    assert SCHEMA_VERSION == 11
    with kernel.locked() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_decisions)")}
        names = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('index','trigger')"
            )
        }
    assert {
        "id",
        "run_id",
        "seq",
        "stage",
        "subject_kind",
        "subject_id",
        "action",
        "reason",
        "reason_code",
        "citation_token",
        "call_digest",
        "response_digest",
        "model",
        "system_fingerprint",
        "cached",
        "prompt_tokens",
        "completion_tokens",
        "payload",
        "created_at",
    } <= columns
    assert {
        "idx_agent_decisions_run",
        "idx_agent_decisions_stage",
        "idx_agent_decisions_citation",
        "agent_decisions_no_update",
        "agent_decisions_no_delete",
        "agent_decisions_require_reason",
    } <= names


def test_ids_are_deterministic_and_seq_is_monotonic(kernel: SqliteKernel) -> None:
    _run(kernel)
    first = _record(kernel)
    second = _record(kernel, stage="extract", action="selected", reason="read")
    rows = list_decisions(kernel, RUN)
    assert [row["seq"] for row in rows] == [1, 2]
    material = f"{RUN}|1|screen|paper-1|rejected".encode()
    assert first == "d" + hashlib.sha256(material).hexdigest()[:16]
    assert first != second
    assert rows[0]["id"] == first and rows[0]["payload"] == {}


def test_repeated_seq_and_raw_rewrites_are_refused(kernel: SqliteKernel) -> None:
    _run(kernel)
    first = _record(kernel)
    with kernel.write_transaction() as conn:
        row = conn.execute("SELECT * FROM agent_decisions WHERE id = ?", (first,)).fetchone()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO agent_decisions (id, run_id, seq, stage, subject_kind, subject_id,"
                " action, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("dclone", RUN, row["seq"], "screen", "paper", "p", "rejected", "why", "now"),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE agent_decisions SET reason = 'x' WHERE id = ?", (first,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM agent_decisions WHERE id = ?", (first,))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reason": "   "},
        {"stage": "unknown"},
        {"action": "unknown"},
        {"subject_kind": "unknown"},
        {"reason_code": "made_up"},
    ],
)
def test_reason_and_closed_vocabularies_are_enforced(
    kernel: SqliteKernel, kwargs: dict[str, object]
) -> None:
    _run(kernel)
    with pytest.raises(ValidationError):
        _record(kernel, **kwargs)
    assert list_decisions(kernel, RUN) == []


def test_raw_insert_cannot_bypass_the_vocabulary(kernel: SqliteKernel) -> None:
    _run(kernel)
    with kernel.write_transaction() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO agent_decisions (id, run_id, seq, stage, subject_kind, subject_id,"
            " action, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("d1", RUN, 1, "guess", "paper", "p", "rejected", "why", "now"),
        )


def test_unknown_citation_token_is_refused(kernel: SqliteKernel) -> None:
    _run(kernel)
    with pytest.raises(ValidationError):
        _record(kernel, citation_token="cnotincorpus")
    assert list_decisions(kernel, RUN) == []


def test_payload_budget_is_enforced(kernel: SqliteKernel) -> None:
    _run(kernel)
    with pytest.raises(ValidationError):
        _record(kernel, payload={"blob": "x" * 4096})
    assert list_decisions(kernel, RUN) == []


def test_list_and_trace_answer_why_without_a_model(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    _run(kernel)
    token = _cited_claim(kernel, artifacts)
    _record(kernel, stage="retrieve", action="candidate", reason="year ok", reason_code="")
    _record(
        kernel,
        stage="screen",
        action="selected",
        reason="open license",
        reason_code="license",
        citation_token=token,
        payload={"k": 1},
    )
    assert len(list_decisions(kernel, RUN, stage="screen")) == 1
    assert len(list_decisions(kernel, RUN, limit=1)) == 1
    trace = decision_trace(kernel, token)
    assert len(trace) == 1
    assert (trace[0]["reason"], trace[0]["reason_code"], trace[0]["payload"]) == (
        "open license",
        "license",
        {"k": 1},
    )


def test_cli_prints_the_journal_and_a_citation_trace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"
    artifacts = InMemoryArtifactStore()
    with SqliteKernel(db) as kernel:
        _run(kernel)
        token = _cited_claim(kernel, artifacts)
        _record(kernel, citation_token=token, reason_code="low_score")
        assert main(["decisions", "--db", str(db), "--run", RUN, "--json"]) == 0
        journal = json.loads(capsys.readouterr().out)
        assert journal[0]["reason_code"] == "low_score"
        assert main(["decisions", "--db", str(db), "--citation", token]) == 0
        assert token in capsys.readouterr().out

    assert DECISION_STAGES == ("retrieve", "screen", "rank", "extract", "verify", "select")
    assert "retracted" in REASON_CODES and "no_quote" in REASON_CODES
    assert "verified" in DECISION_ACTIONS
