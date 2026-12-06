"""Kernel tests: schema versions, transactions and append-only records."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from lise.kernel import MIGRATIONS, SCHEMA_VERSION, SchemaError, SqliteKernel


def test_fresh_schema_reports_current_version(kernel: SqliteKernel) -> None:
    assert SCHEMA_VERSION >= 12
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
        "paper_supplements",
    } <= tables


def test_migrations_cover_every_schema_version() -> None:
    assert set(MIGRATIONS) == set(range(1, SCHEMA_VERSION + 1))


def test_reopening_is_idempotent_and_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "lise.db"
    with SqliteKernel(path) as opened:
        opened.add_audit("agent", "open", "s1", "first")
        opened.set_fact("s1", "topic", {"id": "t1"})
        assert opened.schema_version == SCHEMA_VERSION

    with SqliteKernel(path) as reopened:
        assert reopened.schema_version == SCHEMA_VERSION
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


def test_audit_by_action_filters_and_keeps_newest_first(kernel: SqliteKernel) -> None:
    kernel.add_audit("agent", "first", "s1", "first")
    kernel.add_audit("agent", "other", "s1", "other")
    kernel.add_audit("agent", "first", "s1", "second")

    assert [row["detail"] for row in kernel.audit_by_action("first")] == ["second", "first"]
    assert [row["detail"] for row in kernel.audit_by_action("first", limit=1)] == ["second"]
    assert kernel.audit_by_action("missing") == []


def test_set_fact_accumulates_revisions(
    kernel: SqliteKernel,
) -> None:
    kernel.set_fact("s1", "profile", {"n": 1})
    kernel.set_fact("s1", "profile", {"n": 2})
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


def test_schema_version_is_current() -> None:
    assert SCHEMA_VERSION >= 12


# --- schema v5: day-granular bounds on links --------------------------------


def _run_steps(conn: sqlite3.Connection, version: int) -> None:
    for step in MIGRATIONS[version]:
        if callable(step):
            step(conn)
        else:
            conn.execute(step)


def _legacy_db(path: Path) -> sqlite3.Connection:
    """A genuine v3 database: links have versions but no provenance columns."""
    conn = sqlite3.connect(path)
    for version in (1, 2, 3):
        _run_steps(conn, version)
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 3)")
    conn.commit()
    return conn


def _promote_to_v4(conn: sqlite3.Connection) -> None:
    _run_steps(conn, 4)
    conn.execute("UPDATE schema_meta SET version = 4 WHERE id = 1")
    conn.commit()


def _paper(conn: sqlite3.Connection, paper_id: str, published_at: str | None) -> None:
    conn.execute(
        "INSERT INTO corpus_entities (id, kind, created_at, payload, published_at)"
        " VALUES (?, 'paper', 'now', ?, ?)",
        (paper_id, json.dumps({"published_at": published_at}), published_at),
    )


def _claim(conn: sqlite3.Connection, claim_id: str) -> None:
    conn.execute(
        "INSERT INTO corpus_entities (id, kind, created_at, payload)"
        " VALUES (?, 'claim', 'now', '{}')",
        (claim_id,),
    )


def _entity(conn: sqlite3.Connection, entity_id: str) -> None:
    conn.execute(
        "INSERT INTO corpus_entities (id, kind, created_at, payload)"
        " VALUES (?, 'entity', 'now', '{}')",
        (entity_id,),
    )


def _legacy_link(conn: sqlite3.Connection, src_id: str, dst_id: str, rel: str) -> None:
    conn.execute(
        "INSERT INTO corpus_links (src_id, dst_id, rel, version, confidence,"
        " reviewer_id, created_at) VALUES (?, ?, ?, 1, 1.0, 'agent', 'now')",
        (src_id, dst_id, rel),
    )


def _seed_endpoints(kernel: SqliteKernel, *entity_ids: str) -> None:
    with kernel.write_transaction() as conn:
        for entity_id in entity_ids:
            conn.execute(
                "INSERT INTO corpus_entities (id, kind, created_at, payload)"
                " VALUES (?, 'paper', 'now', '{}')",
                (entity_id,),
            )


def _v5_link(
    conn: sqlite3.Connection,
    src_id: str,
    dst_id: str,
    *,
    rel: str = "mentions",
    version: int = 1,
    source: str = "p1",
    justification: str = "because",
    valid_from: str | None = None,
    valid_to: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO corpus_links (src_id, dst_id, rel, version, confidence,"
        " reviewer_id, created_at, justification, source, resolve_method,"
        " valid_from, valid_to)"
        " VALUES (?, ?, ?, ?, 1.0, 'agent', 'now', ?, ?, NULL, ?, ?)",
        (src_id, dst_id, rel, version, justification, source, valid_from, valid_to),
    )


def test_v5_fresh_db_has_bound_columns(
    kernel: SqliteKernel,
) -> None:
    assert kernel.schema_version == SCHEMA_VERSION
    with kernel.locked() as conn:
        columns = {
            row["name"]: row["notnull"] for row in conn.execute("PRAGMA table_info(corpus_links)")
        }
    assert columns["valid_from"] == 0
    assert columns["valid_to"] == 0


def test_v5_stores_and_reads_back_a_day_bound(kernel: SqliteKernel) -> None:
    _seed_endpoints(kernel, "c1", "p1")
    with kernel.write_transaction() as conn:
        _v5_link(conn, "c1", "p1", valid_from="2020-01-01")

    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT valid_from, valid_to FROM corpus_links WHERE src_id = 'c1' AND dst_id = 'p1'"
        ).fetchone()
    assert row is not None
    assert row["valid_from"] == "2020-01-01"
    assert row["valid_to"] is None


def test_v5_rejects_malformed_day_bound(kernel: SqliteKernel) -> None:
    _seed_endpoints(kernel, "c1", "p1")
    with (
        pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"),
        kernel.write_transaction() as conn,
    ):
        _v5_link(conn, "c1", "p1", valid_from="2026-1-1")


def test_v5_rejects_valid_to_before_valid_from(kernel: SqliteKernel) -> None:
    _seed_endpoints(kernel, "c1", "p1")
    with (
        pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"),
        kernel.write_transaction() as conn,
    ):
        _v5_link(
            conn,
            "c1",
            "p1",
            valid_from="2020-06-30",
            valid_to="2020-01-01",
        )


def test_v5_keeps_append_only_triggers(kernel: SqliteKernel) -> None:
    _seed_endpoints(kernel, "c1", "p1")
    with kernel.write_transaction() as conn:
        _v5_link(conn, "c1", "p1", version=1)
        _v5_link(conn, "c1", "p1", version=2)

    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only: update"),
        kernel.write_transaction() as conn,
    ):
        conn.execute("UPDATE corpus_links SET confidence = 0.5")
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only: delete"),
        kernel.write_transaction() as conn,
    ):
        conn.execute("DELETE FROM corpus_links")
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only: version exists"),
        kernel.write_transaction() as conn,
    ):
        _v5_link(conn, "c1", "p1", version=1)


def test_v5_keeps_provenance_trigger_and_dst_index(kernel: SqliteKernel) -> None:
    with kernel.locked() as conn:
        indexes = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        triggers = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
    assert "idx_corpus_links_dst" in indexes
    assert {
        "corpus_links_no_update",
        "corpus_links_no_delete",
        "corpus_links_no_duplicate_version",
        "corpus_links_require_provenance",
    } <= triggers

    _seed_endpoints(kernel, "c1", "p1")
    with (
        pytest.raises(sqlite3.IntegrityError, match="requires non-empty"),
        kernel.write_transaction() as conn,
    ):
        _v5_link(conn, "c1", "p1", justification="", source="")


def test_v5_upgrade_backfills_from_the_source_paper(tmp_path: Path) -> None:
    path = tmp_path / "dated.db"
    conn = _legacy_db(path)
    try:
        _paper(conn, "p1", "2019-03-04")
        _claim(conn, "c1")
        _entity(conn, "e1")
        _legacy_link(conn, "c1", "p1", "claim_of")
        _promote_to_v4(conn)
        conn.execute(
            "INSERT INTO corpus_links (src_id, dst_id, rel, version, confidence,"
            " reviewer_id, created_at, justification, source)"
            " VALUES ('c1', 'e1', 'mentions', 1, 1.0, 'agent', 'now',"
            " 'because', 'p1')"
        )
        conn.commit()
    finally:
        conn.close()

    with SqliteKernel(path) as upgraded:
        assert upgraded.schema_version == SCHEMA_VERSION
        with upgraded.locked() as check:
            rows = check.execute(
                "SELECT rel, dst_id, valid_from FROM corpus_links ORDER BY rel"
            ).fetchall()
    assert [(row["rel"], row["dst_id"], row["valid_from"]) for row in rows] == [
        ("claim_of", "p1", "2019-03-04"),
        ("mentions", "e1", "2019-03-04"),
    ]


def test_v5_upgrade_backfills_legacy_rows_via_claim_of(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    conn = _legacy_db(path)
    try:
        _paper(conn, "p1", "2020-05-06")
        _claim(conn, "c1")
        _entity(conn, "e1")
        _legacy_link(conn, "c1", "p1", "claim_of")
        _legacy_link(conn, "c1", "e1", "mentions")
        _promote_to_v4(conn)
    finally:
        conn.close()

    with SqliteKernel(path) as upgraded, upgraded.locked() as check:
        rows = check.execute("SELECT rel, valid_from FROM corpus_links ORDER BY rel").fetchall()
    assert [(row["rel"], row["valid_from"]) for row in rows] == [
        ("claim_of", "2020-05-06"),
        ("mentions", "2020-05-06"),
    ]


def test_v5_upgrade_backfills_legacy_evidence_via_the_claim(tmp_path: Path) -> None:
    path = tmp_path / "evidence.db"
    conn = _legacy_db(path)
    try:
        _paper(conn, "p1", "2021-07-08")
        _claim(conn, "c1")
        conn.execute(
            "INSERT INTO corpus_entities (id, kind, created_at, payload)"
            " VALUES ('h1', 'hypothesis', 'now', '{}')"
        )
        _legacy_link(conn, "c1", "p1", "claim_of")
        _legacy_link(conn, "h1", "c1", "supports")
        _promote_to_v4(conn)
    finally:
        conn.close()

    with SqliteKernel(path) as upgraded, upgraded.locked() as check:
        rows = check.execute(
            "SELECT src_id, rel, valid_from FROM corpus_links ORDER BY rel"
        ).fetchall()
    assert [(row["src_id"], row["rel"], row["valid_from"]) for row in rows] == [
        ("c1", "claim_of", "2021-07-08"),
        ("h1", "supports", "2021-07-08"),
    ]


def test_v5_upgrade_leaves_unknown_dates_null(tmp_path: Path) -> None:
    path = tmp_path / "undated.db"
    conn = _legacy_db(path)
    try:
        _paper(conn, "p1", "")
        _paper(conn, "p2", "2026-1-1")
        _claim(conn, "c1")
        _claim(conn, "c2")
        _legacy_link(conn, "c1", "p1", "claim_of")
        _legacy_link(conn, "c2", "p2", "claim_of")
        _promote_to_v4(conn)
    finally:
        conn.close()

    with SqliteKernel(path) as upgraded, upgraded.locked() as check:
        rows = {
            row["dst_id"]: row["valid_from"]
            for row in check.execute("SELECT dst_id, valid_from FROM corpus_links")
        }
    assert rows == {"p1": None, "p2": None}


def test_v6_upgrade_from_v5_keeps_links_and_adds_supplements(tmp_path: Path) -> None:
    """A v5 corpus upgrades in place: its links survive and its supplements appear."""
    path = tmp_path / "v5.db"
    conn = sqlite3.connect(path)
    try:
        for version in (1, 2, 3, 4, 5):
            _run_steps(conn, version)
        conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 5)")
        conn.execute(
            "INSERT INTO corpus_entities (id, kind, created_at, payload)"
            " VALUES ('c1', 'claim', 'now', '{}'), ('p1', 'paper', 'now', '{}')"
        )
        _v5_link(conn, "c1", "p1", source="p1")
        conn.commit()
    finally:
        conn.close()

    with SqliteKernel(path) as upgraded:
        assert upgraded.schema_version == SCHEMA_VERSION
        upgraded.corpus().add_supplement(
            "p1",
            filename="table-s1.xlsx",
            source_url="https://example.org/table-s1.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            license="cc-by",
            allowed_use="open",
        )
        with upgraded.locked() as check:
            links = check.execute("SELECT COUNT(*) FROM corpus_links").fetchone()[0]
        rows = upgraded.corpus().supplements_of("p1")

    assert links == 1
    assert [row["filename"] for row in rows] == ["table-s1.xlsx"]
    assert rows[0]["status"] == "discovered"


def test_supplements_are_recorded_and_marked(kernel: SqliteKernel) -> None:
    """A discovered supplement is recorded once, then marked with its outcome."""
    _seed_endpoints(kernel, "p1")
    corpus = kernel.corpus()

    corpus.add_supplement(
        "p1",
        filename="video.mp4",
        source_url="https://example.org/video.mp4",
        media_type="video/mp4",
        license="cc-by-nc",
        allowed_use="non_commercial",
    )
    corpus.add_supplement(
        "p1",
        filename="video.mp4",
        source_url="https://example.org/video.mp4",
        media_type="video/mp4",
        license="cc-by-nc",
        allowed_use="non_commercial",
    )

    assert len(corpus.supplements_of("p1")) == 1
    assert corpus.supplements_of("p1")[0]["status"] == "discovered"

    corpus.mark_supplement(
        "p1",
        "video.mp4",
        status="skipped_license",
        problem="non-commercial supplement",
    )

    assert corpus.pending_supplements() == []
    assert corpus.supplements_of("p1")[0]["status"] == "skipped_license"
    assert corpus.supplements_of("p1")[0]["problem"] == "non-commercial supplement"


def test_supplement_status_is_constrained(kernel: SqliteKernel) -> None:
    """An unknown supplement status is refused by the schema, not stored."""
    _seed_endpoints(kernel, "p1")
    kernel.corpus().add_supplement("p1", filename="x.pdf", source_url="https://example.org/x.pdf")
    with pytest.raises(sqlite3.IntegrityError):
        kernel.corpus().mark_supplement("p1", "x.pdf", status="maybe")


# --- schema v7: lexical index over claims and papers ------------------------


def _text_index_db(path: Path) -> None:
    """A genuine v6 database holding one paper and one claim."""
    conn = sqlite3.connect(path)
    for version in range(1, 7):
        _run_steps(conn, version)
    conn.execute(
        "INSERT INTO corpus_entities (id, kind, created_at, payload)"
        " VALUES ('p1', 'paper', 'now', ?)",
        (json.dumps({"title": "Platelet clearance in pig liver", "abstract": "Porcine livers."}),),
    )
    conn.execute(
        "INSERT INTO corpus_entities (id, kind, created_at, payload)"
        " VALUES ('c1', 'claim', 'now', ?)",
        (
            json.dumps(
                {
                    "text": "Platelets were cleared.",
                    "quote": "80% of platelets were cleared.",
                    "paper_id": "p1",
                }
            ),
        ),
    )
    conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 6)")
    conn.commit()
    conn.close()


def test_v7_backfills_the_lexical_index_for_older_rows(tmp_path: Path) -> None:
    path = tmp_path / "v6.db"
    _text_index_db(path)

    with SqliteKernel(path) as kernel:
        corpus = kernel.corpus()
        assert [entity.id for entity in corpus.find_claims("platelets cleared")] == ["c1"]
        assert [entity.id for entity in corpus.find_papers("porcine")] == ["p1"]


def test_v7_triggers_keep_the_lexical_index_current(kernel: SqliteKernel) -> None:
    corpus = kernel.corpus()
    paper_id = corpus.add_entity(
        "paper",
        {"title": "Original title", "authors": ["A"], "year": 2024, "doi": "10.1000/x"},
    )
    claim_id = corpus.add_entity(
        "claim",
        {
            "text": "Glucose fell.",
            "quote": "Glucose fell.",
            "paper_id": paper_id,
            "locator": "p. 1",
            "quote_offsets": [0, 13],
        },
    )

    assert [entity.id for entity in corpus.find_claims("glucose")] == [claim_id]
    corpus.update_payload(
        paper_id,
        {"title": "Revised title", "authors": ["A"], "year": 2024, "doi": "10.1000/x"},
    )
    assert corpus.find_papers("original") == []
    assert [entity.id for entity in corpus.find_papers("revised")] == [paper_id]


# --- schema v10: append-only PRISMA selection log ----------------------------


def _v9_database_with_selection_log(path: Path) -> None:
    """A genuine v9 database whose PRISMA table was created by the package."""
    conn = sqlite3.connect(path)
    try:
        for version in range(1, 10):
            for step in MIGRATIONS[version]:
                if callable(step):
                    step(conn)
                else:
                    conn.execute(step)
        conn.execute("INSERT INTO schema_meta (id, version) VALUES (1, 9)")
        conn.execute(
            """CREATE TABLE run_selection_log (
  run_id TEXT NOT NULL,
  paper_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  score REAL NOT NULL DEFAULT 0,
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  PRIMARY KEY (run_id, paper_id, stage)
)"""
        )
        conn.execute(
            "INSERT INTO run_selection_log (run_id, paper_id, stage, score, reason, created_at)"
            " VALUES ('r9', 'p1', 'pool', 1.0, 'bm25', '2026-01-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()


def test_v10_fresh_db_has_versioned_append_only_selection_log(
    kernel: SqliteKernel,
) -> None:
    with kernel.locked() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(run_selection_log)")}
        indexes = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        triggers = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            ).fetchall()
        }
    assert {
        "run_id",
        "paper_id",
        "stage",
        "version",
        "score",
        "reason",
        "created_at",
    } <= columns
    assert {"idx_run_selection_log_run", "idx_run_selection_log_run_stage"} <= indexes
    assert {
        "run_selection_log_no_update",
        "run_selection_log_no_delete",
        "run_selection_log_version_monotonic",
    } <= triggers


def test_v10_selection_log_rejects_update_delete_and_stale_versions(
    kernel: SqliteKernel,
) -> None:
    kernel.add_run("r1")
    with kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO run_selection_log"
            " (run_id, paper_id, stage, version, score, reason, created_at)"
            " VALUES ('r1', 'p1', 'pool', 1, 1.0, 'bm25', 'now')"
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only: update"),
        kernel.write_transaction() as conn,
    ):
        conn.execute("UPDATE run_selection_log SET score = 2.0")
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only: delete"),
        kernel.write_transaction() as conn,
    ):
        conn.execute("DELETE FROM run_selection_log")
    for version in (0, 1):
        with (
            pytest.raises(sqlite3.IntegrityError, match="version must increase"),
            kernel.write_transaction() as conn,
        ):
            conn.execute(
                "INSERT INTO run_selection_log"
                " (run_id, paper_id, stage, version, created_at)"
                " VALUES ('r1', 'p1', 'pool', ?, 'now')",
                (version,),
            )
    with kernel.write_transaction() as conn:
        conn.execute(
            "INSERT INTO run_selection_log"
            " (run_id, paper_id, stage, version, created_at)"
            " VALUES ('r1', 'p1', 'pool', 2, 'now')"
        )
    with kernel.locked() as conn:
        rows = conn.execute(
            "SELECT version, score FROM run_selection_log ORDER BY version"
        ).fetchall()
    assert [(row["version"], row["score"]) for row in rows] == [(1, 1.0), (2, 0)]


def test_v9_selection_log_migrates_without_losing_rows(tmp_path: Path) -> None:
    path = tmp_path / "v9.db"
    _v9_database_with_selection_log(path)

    with SqliteKernel(path) as upgraded:
        assert upgraded.schema_version == SCHEMA_VERSION
        with upgraded.locked() as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(run_selection_log)")}
            triggers = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                ).fetchall()
            }
            rows = conn.execute(
                "SELECT run_id, paper_id, stage, version, score FROM run_selection_log"
            ).fetchall()
    assert "version" in columns
    assert "run_selection_log_no_update" in triggers
    assert [
        (row["run_id"], row["paper_id"], row["stage"], row["version"], row["score"]) for row in rows
    ] == [("r9", "p1", "pool", 1, 1.0)]
