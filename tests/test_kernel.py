"""Tests for the SQLite kernel and the run registry (CONTRACT, T1)."""

from __future__ import annotations

import pytest

from atlas.kernel import SqliteKernel
from atlas.runs import RunRecord


def test_write_transaction_rolls_back_on_exception(kernel: SqliteKernel) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with kernel.write_transaction() as conn:
            conn.execute(
                "INSERT INTO audit (actor, action, session_id, detail, created_at)"
                " VALUES (?, ?, ?, ?, '2026-01-01')",
                ("alice", "test.doomed", None, "doomed"),
            )
            raise RuntimeError("boom")

    with kernel.locked() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 0
        assert not conn.in_transaction

    # The connection stays usable after the rollback.
    kernel.add_audit("alice", "test.after", "s-1", "ok")
    with kernel.locked() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1


def test_set_fact_creates_new_revision(kernel: SqliteKernel) -> None:
    assert kernel.get_fact("s-1", "decision") is None

    kernel.set_fact("s-1", "decision", {"value": 1})
    kernel.set_fact("s-1", "decision", {"value": 2})

    assert kernel.get_fact("s-1", "decision") == {"value": 2}
    with kernel.locked() as conn:
        rows = conn.execute(
            "SELECT revision, payload FROM session_facts"
            " WHERE session_id = ? AND kind = ? ORDER BY revision",
            ("s-1", "decision"),
        ).fetchall()
    assert [(row["revision"], row["payload"]) for row in rows] == [
        (1, '{"value": 1}'),
        (2, '{"value": 2}'),
    ]


def test_add_audit_writes_row(kernel: SqliteKernel) -> None:
    kernel.add_audit("alice", "corpus.attach", "s-9", "attached a paper")

    with kernel.locked() as conn:
        row = conn.execute("SELECT actor, action, session_id, detail FROM audit").fetchone()
    assert row is not None
    assert (row["actor"], row["action"], row["session_id"], row["detail"]) == (
        "alice",
        "corpus.attach",
        "s-9",
        "attached a paper",
    )


def test_fts5_table_and_triggers_created(kernel: SqliteKernel) -> None:
    with kernel.locked() as conn:
        objects = {row["name"]: row["sql"] for row in conn.execute("SELECT name, sql FROM sqlite_master")}

    assert "corpus_entities_fts" in objects
    assert "fts5" in objects["corpus_entities_fts"].lower()
    for trigger in ("corpus_entities_ai", "corpus_entities_ad", "corpus_entities_au"):
        assert trigger in objects
        assert "corpus_entities_fts" in objects[trigger]

    with kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_entities (id, kind, created_at, payload) VALUES (?, ?, ?, ?)",
            ("e-1", "paper", "2026-01-01", '{"title": "CRISPRScreen"}'),
        )
    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT rowid FROM corpus_entities_fts WHERE corpus_entities_fts MATCH ?",
            ("CRISPRScreen",),
        ).fetchone()
    assert row is not None


def test_reopen_existing_database(tmp_path) -> None:
    db_path = tmp_path / "atlas.db"
    with SqliteKernel(db_path) as kernel:
        assert kernel.schema_version >= 1
        kernel.add_audit("alice", "open", "s-1", "first")

    with SqliteKernel(db_path) as kernel:
        with kernel.locked() as conn:
            assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1
        kernel.set_fact("s-1", "decision", {"ok": True})
        assert kernel.get_fact("s-1", "decision") == {"ok": True}


def test_run_registry_find(kernel: SqliteKernel, runs) -> None:
    runs.register("run-1", "session-1")

    assert runs.find(run_id="run-1") == RunRecord(run_id="run-1", session_id="session-1")
    assert runs.find(run_id="missing") is None


def test_kernel_uses_wal(kernel: SqliteKernel) -> None:
    with kernel.locked() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
