"""Claim feedback: schema v9 migration, append-only verdicts and scoped reads."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import MIGRATIONS, SCHEMA_VERSION, SqliteKernel
from lise.models import FEEDBACK_VERDICTS, Claim, Paper, ValidationError
from lise.service import attach_claim, attach_paper, list_feedback, record_feedback

TEXT = "KD reduced tumour volume at day 20.\nA second sentence follows.\n"
QUOTE = "KD reduced tumour volume at day 20"


def _offset(text: str, quote: str) -> tuple[int, int]:
    start = text.index(quote)
    return start, start + len(quote)


def _claim(kernel: SqliteKernel, artifacts: InMemoryArtifactStore, *, run_id: str | None) -> str:
    paper_id = attach_paper(
        kernel,
        Paper(
            title=f"Feedback paper {run_id}",
            authors=("A",),
            year=2024,
            local_id=f"feedback-{run_id or 'none'}",
            source="manual",
            license="cc-by",
            allowed_use="open",
        ),
        session_id="feedback",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    return attach_claim(
        kernel,
        Claim(
            text="KD reduced tumour volume.",
            paper_id=paper_id,
            locator="Results",
            quote=QUOTE,
            quote_offsets=_offset(TEXT, QUOTE),
            facets={"direction": "decrease", "outcome_class": "tumor_burden"},
        ),
        session_id="feedback",
        artifact_store=artifacts,
        run_id=run_id,
    )


def _v8_database(path: Path) -> None:
    """Build a genuine schema-v8 database with one paper and one claim."""
    conn = sqlite3.connect(path)
    try:
        for version in range(1, 9):
            for step in MIGRATIONS[version]:
                if callable(step):
                    step(conn)
                else:
                    conn.execute(step)
        conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 8)")
        paper = json.dumps(
            {
                "title": "Legacy paper",
                "authors": ["A"],
                "year": 2019,
                "doi": "10.1000/feedback-v8",
                "source": "manual",
            }
        )
        claim = json.dumps(
            {
                "text": "Legacy claim",
                "paper_id": "p8",
                "locator": "Results",
                "quote": QUOTE,
                "quote_offsets": [0, len(QUOTE)],
                "lineage": {"run_id": "r8"},
            }
        )
        conn.execute(
            "INSERT INTO corpus_entities (id, kind, created_at, payload)"
            " VALUES ('p8', 'paper', '2019-01-01T00:00:00Z', ?)",
            (paper,),
        )
        conn.execute(
            "INSERT INTO corpus_entities (id, kind, created_at, payload)"
            " VALUES ('c8', 'claim', '2019-01-01T00:00:00Z', ?)",
            (claim,),
        )
        conn.commit()
    finally:
        conn.close()


def test_v8_database_migrates_to_v9_with_data_intact(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    _v8_database(path)

    with SqliteKernel(path) as upgraded:
        assert SCHEMA_VERSION >= 12
        assert upgraded.schema_version == SCHEMA_VERSION
        with upgraded.locked() as conn:
            tables = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            indexes = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
            assert "claim_feedback" in tables
            assert "idx_claim_feedback_claim" in indexes
            rows = conn.execute("SELECT id, kind FROM corpus_entities ORDER BY id").fetchall()
            claim = conn.execute("SELECT payload FROM corpus_entities WHERE id = 'c8'").fetchone()
        assert [(row["id"], row["kind"]) for row in rows] == [("c8", "claim"), ("p8", "paper")]
        assert json.loads(claim["payload"])["lineage"]["run_id"] == "r8"
        first = record_feedback(upgraded, "c8", "wrong", note="legacy claim").id

    with SqliteKernel(path) as reopened:
        assert reopened.schema_version == SCHEMA_VERSION
        rows = list_feedback(reopened, claim_id="c8")
    assert len(rows) == 1
    assert rows[0].id == first
    assert rows[0].run_id == "r8"


def test_migration_is_idempotent_on_reopen(tmp_path: Path) -> None:
    path = tmp_path / "fresh.db"
    with SqliteKernel(path) as kernel:
        artifacts = InMemoryArtifactStore()
        claim_id = _claim(kernel, artifacts, run_id="r1")
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        assert list_feedback(kernel, claim_id=claim_id) == []


def test_second_verdict_appends_and_never_replaces(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "append.db") as kernel:
        artifacts = InMemoryArtifactStore()
        claim_id = _claim(kernel, artifacts, run_id="r1")
        first = record_feedback(kernel, claim_id, "wrong", note="facet is wrong")
        second = record_feedback(kernel, claim_id, "ok", note="actually fine")

        assert first.id != second.id
        assert (first.verdict, second.verdict) == ("wrong", "ok")
        rows = list_feedback(kernel, claim_id=claim_id)
        assert [row.id for row in rows] == [first.id, second.id]
        assert [row.verdict for row in rows] == ["wrong", "ok"]
        assert [row.note for row in rows] == ["facet is wrong", "actually fine"]

        with (
            pytest.raises(sqlite3.IntegrityError, match="append-only"),
            kernel.write_transaction() as conn,
        ):
            conn.execute("UPDATE claim_feedback SET verdict = 'ok' WHERE id = ?", (first.id,))
        with (
            pytest.raises(sqlite3.IntegrityError, match="append-only"),
            kernel.write_transaction() as conn,
        ):
            conn.execute("DELETE FROM claim_feedback WHERE id = ?", (first.id,))
        rows = list_feedback(kernel, claim_id=claim_id)
        assert [row.verdict for row in rows] == ["wrong", "ok"]


def test_unknown_claim_is_rejected(tmp_path: Path) -> None:
    with (
        SqliteKernel(tmp_path / "unknown.db") as kernel,
        pytest.raises(ValidationError, match="unknown claim"),
    ):
        record_feedback(kernel, "missing", "wrong")


def test_verdict_and_note_are_validated(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "valid.db") as kernel:
        artifacts = InMemoryArtifactStore()
        claim_id = _claim(kernel, artifacts, run_id="r1")
        assert FEEDBACK_VERDICTS == ("wrong", "quote_mismatch", "ok")
        for bad in ("maybe", "WRONG", "", 1):
            with pytest.raises(ValidationError, match="verdict"):
                record_feedback(kernel, claim_id, bad)  # type: ignore[arg-type]
        with pytest.raises(ValidationError, match="note"):
            record_feedback(kernel, claim_id, "wrong", note="x" * 2001)
        with pytest.raises(ValidationError, match="note"):
            record_feedback(kernel, claim_id, "wrong", note=123)  # type: ignore[arg-type]
        assert list_feedback(kernel, claim_id=claim_id) == []


def test_list_feedback_filters_by_run_and_claim(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "scoped.db") as kernel:
        artifacts = InMemoryArtifactStore()
        first = _claim(kernel, artifacts, run_id="run-a")
        second = _claim(kernel, artifacts, run_id="run-b")
        a1 = record_feedback(kernel, first, "wrong")
        a2 = record_feedback(kernel, first, "quote_mismatch", note="offset")
        record_feedback(kernel, second, "ok")

        assert [row.id for row in list_feedback(kernel, run_id="run-a")] == [a1.id, a2.id]
        assert [row.id for row in list_feedback(kernel, claim_id=second)] != [a1.id, a2.id]
        assert [row.id for row in list_feedback(kernel, run_id="run-a", claim_id=first)] == [
            a1.id,
            a2.id,
        ]
        assert list_feedback(kernel, run_id="run-z") == []
        assert all(row.run_id == "run-a" for row in list_feedback(kernel, run_id="run-a"))


def test_non_claim_and_lineage_less_claim(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "edge.db") as kernel:
        artifacts = InMemoryArtifactStore()
        claim_id = _claim(kernel, artifacts, run_id=None)
        paper = kernel.corpus().get(claim_id)
        assert paper is not None
        with pytest.raises(ValidationError, match="not a claim"):
            record_feedback(kernel, paper.payload["paper_id"], "ok")
        row = record_feedback(kernel, claim_id, "wrong")
        assert row.run_id is None
        assert [item.id for item in list_feedback(kernel, claim_id=claim_id)] == [row.id]


def test_explicit_run_id_overrides_claim_lineage(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "override.db") as kernel:
        artifacts = InMemoryArtifactStore()
        claim_id = _claim(kernel, artifacts, run_id="origin")
        row = record_feedback(kernel, claim_id, "ok", run_id="triage")
        assert row.run_id == "triage"
        assert [item.id for item in list_feedback(kernel, run_id="triage")] == [row.id]
        assert list_feedback(kernel, run_id="origin") == []
