"""Kernel tests: schema versions, transactions and append-only records."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lise.kernel import SCHEMA_VERSION, SchemaError, SqliteKernel


def test_fresh_schema_reports_current_version(kernel: SqliteKernel) -> None:
    assert SCHEMA_VERSION == 4
    assert kernel.schema_version == SCHEMA_VERSION
    with kernel.locked() as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert {
        "schema_meta",
        "audit",
        "session_facts",
        "corpus_topics",
        "corpus_entities",
        "corpus_links",
        "corpus_hypothesis_versions",
        "corpus_entities_fts",
        "corpus_artifacts",
        "corpus_runs",
        "paper_identifiers",
    } <= tables


def test_reopening_is_idempotent_and_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "lise.db"
    with SqliteKernel(path) as opened:
        opened.add_audit("agent", "open", "s1", "first")
        opened.set_fact("s1", "topic", {"id": "t1"})
        assert opened.schema_version == SCHEMA_VERSION

    with SqliteKernel(path) as reopened:
        assert reopened.schema_version == SCHEMA_VERSION
        assert reopened.get_fact("s1", "topic") == {"id": "t1"}
        with reopened.locked() as conn:
            audit_count = conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    assert audit_count == 1


def test_future_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "lise.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE schema_meta (id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)"
    )
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 999)")
    conn.commit()
    conn.close()

    with pytest.raises(SchemaError, match="newer"):
        SqliteKernel(path)


def test_legacy_schema_version_table_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "lise.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE schema_version (id INTEGER PRIMARY KEY CHECK (id = 1),"
        " version INTEGER NOT NULL)"
    )
    conn.execute("INSERT INTO schema_version (id, version) VALUES (1, 1)")
    conn.commit()
    conn.close()

    with pytest.raises(SchemaError, match="incompatible"):
        SqliteKernel(path)


def test_commit_persists_and_exception_rolls_back(kernel: SqliteKernel) -> None:
    with kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_topics (id, title, created_at) VALUES ('t1', 'kept', 'now')"
        )

    with pytest.raises(RuntimeError, match="boom"), kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_topics (id, title, created_at) VALUES ('t2', 'lost', 'now')"
        )
        raise RuntimeError("boom")

    with kernel.locked() as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM corpus_topics ORDER BY id")]
    assert ids == ["t1"]


def test_nested_savepoint_rolls_back_only_inner_block(kernel: SqliteKernel) -> None:
    with kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_topics (id, title, created_at) VALUES ('t1', 'outer', 'now')"
        )
        with (
            pytest.raises(RuntimeError, match="inner"),
            kernel.write_transaction() as inner,
        ):
            inner.execute(
                "INSERT INTO corpus_topics (id, title, created_at) VALUES ('t2', 'inner', 'now')"
            )
            raise RuntimeError("inner failure")
        conn.execute(
            "INSERT INTO corpus_topics (id, title, created_at) VALUES ('t3', 'outer', 'now')"
        )

    with kernel.locked() as conn:
        ids = [row["id"] for row in conn.execute("SELECT id FROM corpus_topics ORDER BY id")]
    assert ids == ["t1", "t3"]


def test_add_audit_writes_one_row(kernel: SqliteKernel) -> None:
    kernel.add_audit("agent", "attach", "s1", "paper p1")

    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT actor, action, session_id, detail, created_at FROM audit"
        ).fetchone()
    assert row is not None
    assert row["actor"] == "agent"
    assert row["action"] == "attach"
    assert row["session_id"] == "s1"
    assert row["detail"] == "paper p1"
    assert row["created_at"]


def test_set_fact_accumulates_revisions_and_get_fact_returns_latest(
    kernel: SqliteKernel,
) -> None:
    assert kernel.get_fact("s1", "profile") is None
    kernel.set_fact("s1", "profile", {"n": 1})
    kernel.set_fact("s1", "profile", {"n": 2})

    assert kernel.get_fact("s1", "profile") == {"n": 2}
    with kernel.locked() as conn:
        revisions = [
            row["revision"]
            for row in conn.execute(
                "SELECT revision FROM session_facts"
                " WHERE session_id = 's1' AND kind = 'profile' ORDER BY revision"
            )
        ]
    assert revisions == [1, 2]


def test_reopening_does_not_rebuild_the_search_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "index.db"
    with SqliteKernel(path):
        pass

    captured: list[str] = []
    real_connect = sqlite3.connect

    def spy(*args: object, **kwargs: object) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(captured.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", spy)
    try:
        with SqliteKernel(path):
            pass
    finally:
        monkeypatch.setattr(sqlite3, "connect", real_connect)

    assert not any("rebuild" in statement for statement in captured)


def test_schema_version_is_four() -> None:
    assert SCHEMA_VERSION == 4
