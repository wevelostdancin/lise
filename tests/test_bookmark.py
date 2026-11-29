"""Tests for the one bookmark shared by both bulk runs.

The two bookmarks that exist today are the same record with different keys:
`meta` + `runs` + `items` with identical progress columns. These tests pin the
merged version-4 shape, the run header rules, the per-kind status vocabularies
and the migrations that must not lose a row.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from lise.ingest.bookmark import (
    BOOKMARK_SCHEMA_VERSION,
    HYDRATION_REVISITABLE,
    KIND_HYDRATION,
    KIND_PMC,
    BookmarkQueue,
    bookmark_path,
)


def _version(path: Path) -> str:
    con = sqlite3.connect(path)
    try:
        return str(con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0])
    finally:
        con.close()


def _columns(path: Path, table: str) -> set[str]:
    con = sqlite3.connect(path)
    try:
        return {str(row[1]) for row in con.execute(f"PRAGMA table_info({table})")}
    finally:
        con.close()


def _old_bookmark(path: Path, schema: str, stmts: list[tuple[str, tuple[object, ...]]]) -> None:
    """Write a bookmark in an older shape, the way the old code left it."""
    con = sqlite3.connect(path)
    try:
        con.executescript(schema)
        for sql, params in stmts:
            con.execute(sql, params)
        con.commit()
    finally:
        con.close()


PMC_V1_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    session_id TEXT NOT NULL, source TEXT NOT NULL DEFAULT '{}',
    options TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE items (
    run_id TEXT NOT NULL, version TEXT NOT NULL, status TEXT NOT NULL,
    paper_id TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '', corpus_run_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL, PRIMARY KEY (run_id, version)
);
"""

HYDRATION_V3_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    session_id TEXT NOT NULL, topic_id TEXT, options TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE items (
    run_id TEXT NOT NULL, openalex_id TEXT NOT NULL, identifier TEXT NOT NULL DEFAULT '',
    identifiers TEXT NOT NULL DEFAULT '{}', title TEXT NOT NULL DEFAULT '',
    year INTEGER NOT NULL DEFAULT 0, quartile TEXT, pmc_version TEXT,
    status TEXT NOT NULL, paper_id TEXT, attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '', corpus_run_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL, PRIMARY KEY (run_id, openalex_id)
);
"""

HYDRATION_V2_SCHEMA = HYDRATION_V3_SCHEMA.replace(
    "session_id TEXT NOT NULL, topic_id TEXT, options TEXT NOT NULL DEFAULT '{}'",
    "session_id TEXT NOT NULL, topic_id TEXT",
)

HYDRATION_V1_SCHEMA = HYDRATION_V2_SCHEMA.replace("    pmc_version TEXT,\n", "")


def test_the_bookmark_lives_next_to_the_corpus(tmp_path: Path) -> None:
    assert bookmark_path(tmp_path / "lise.db") == Path(f"{tmp_path / 'lise.db'}.bookmark.db")


def test_a_fresh_file_gets_the_unified_schema(tmp_path: Path) -> None:
    path = tmp_path / "fresh.db"
    queue = BookmarkQueue(path)
    queue.close()

    assert _version(path) == str(BOOKMARK_SCHEMA_VERSION) == "4"
    assert {"run_id", "kind", "session_id", "topic_id", "source", "options"} <= _columns(
        path, "runs"
    )
    assert {"run_id", "work_key", "status", "payload", "attempts"} <= _columns(path, "items")


def test_reopening_a_current_bookmark_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "again.db"
    BookmarkQueue(path).close()
    queue = BookmarkQueue(path)
    try:
        assert queue.counts("nope") == {"planned": 0}
    finally:
        queue.close()
    assert _version(path) == "4"


def test_a_read_only_open_of_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a bookmark file"):
        BookmarkQueue(tmp_path / "missing.db", writable=False)


def test_an_older_bookmark_needs_a_writable_open(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    _old_bookmark(
        path,
        PMC_V1_SCHEMA,
        [("INSERT INTO meta(key, value) VALUES ('schema_version', '1')", ())],
    )

    with pytest.raises(ValueError, match="older schema"):
        BookmarkQueue(path, writable=False)


def test_an_import_run_records_plan_progress_and_counts(tmp_path: Path) -> None:
    path = tmp_path / "pmc.db"
    queue = BookmarkQueue(path)
    try:
        header = queue.create_run(
            "r1",
            kind=KIND_PMC,
            session_id="s1",
            source={"inventory": "inventory.csv.gz"},
            options={"allow_unknown_license": True},
        )
        assert header["kind"] == KIND_PMC
        assert header["source"] == {"inventory": "inventory.csv.gz"}

        queue.plan("r1", ["PMC1.1", "PMC2.1", "PMC1.1"])
        assert [item.work_key for item in queue.retryable("r1")] == ["PMC1.1", "PMC2.1"]

        queue.record_many(
            "r1",
            [
                ("PMC1.1", "attached", "p1", "", "corpus-run-a"),
                ("PMC2.1", "error", None, "boom", ""),
            ],
        )
        assert queue.settled_among("r1", ["PMC1.1", "PMC2.1", "PMC3.1"]) == {"PMC1.1"}
        assert [item.work_key for item in queue.retryable("r1")] == ["PMC2.1"]
        counts = queue.counts("r1")
        assert counts == {"planned": 2, "attached": 1, "error": 1}

        items = {item.work_key: item for item in queue.items("r1")}
        assert items["PMC1.1"].attempts == 1
        assert items["PMC1.1"].paper_id == "p1"
        assert items["PMC1.1"].corpus_run_id == "corpus-run-a"
        assert items["PMC2.1"].last_error == "boom"
    finally:
        queue.close()


def test_a_repeated_run_id_must_describe_the_same_run(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "same.db")
    try:
        queue.create_run("r1", kind=KIND_PMC, session_id="s1", source={"a": 1})
        queue.create_run("r1", kind=KIND_PMC, session_id="s1", source={"a": 1})

        for changes in (
            {"session_id": "s2"},
            {"source": {"a": 2}},
            {"options": {"full_text": True}},
            {"kind": KIND_HYDRATION},
        ):
            kwargs: dict[str, object] = {"kind": KIND_PMC, "session_id": "s1", "source": {"a": 1}}
            kwargs.update(changes)
            with pytest.raises(ValueError, match="another session, source"):
                queue.create_run("r1", **kwargs)  # type: ignore[arg-type]
    finally:
        queue.close()


def test_a_hydration_run_keeps_its_catalogue_payload(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "hyd.db")
    try:
        queue.create_run(
            "h1",
            kind=KIND_HYDRATION,
            session_id="s1",
            topic_id="topic-a",
            options={"full_text": True},
            planned=[
                (
                    "W1",
                    {
                        "identifier": "10.1000/x",
                        "identifiers": {"doi": "10.1000/x"},
                        "title": "A title",
                        "year": 2024,
                        "quartile": "Q1",
                        "pmc_version": "PMC1.2",
                    },
                    "pending",
                ),
                (
                    "W2",
                    {"identifier": "", "identifiers": {}, "title": "Known", "year": 2023},
                    "known",
                ),
            ],
        )
        items = {item.work_key: item for item in queue.items("h1")}
        assert items["W1"].payload["identifier"] == "10.1000/x"
        assert items["W1"].payload["identifiers"] == {"doi": "10.1000/x"}
        assert items["W1"].payload["pmc_version"] == "PMC1.2"
        assert items["W2"].payload["year"] == 2023

        assert [item.work_key for item in queue.retryable("h1")] == ["W1"]
        revisitable = {item.work_key for item in queue.open_items("h1")}
        assert revisitable == {"W1", "W2"}
        assert set(HYDRATION_REVISITABLE) == {"pending", "error", "known", "attached", "enriched"}

        queue.record_many("h1", [("W2", "attached", "p2", "", "run-b")], attempt=False)
        assert {i.work_key: i for i in queue.items("h1")}["W2"].attempts == 0
    finally:
        queue.close()


def test_a_status_from_the_other_kind_is_refused(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "kinds.db")
    try:
        queue.create_run("p", kind=KIND_PMC, session_id="s", source={})
        queue.plan("p", ["PMC1.1"])
        # "enriched" is a hydration outcome: the import never produces it.
        with pytest.raises(ValueError, match="unknown status"):
            queue.record_many("p", [("PMC1.1", "enriched", None, "", "")])

        queue.create_run(
            "h",
            kind=KIND_HYDRATION,
            session_id="s",
            topic_id=None,
            planned=[("W1", {}, "pending"), ("W2", {}, "pending")],
        )
        # Both kinds settle a row as not_found, and hydration has its own
        # terminal "no_route": neither is folded into "skipped", because the
        # reason is what a resumed run reports back.
        queue.record_many("h", [("W1", "not_found", None, "", "")])
        queue.record_many("h", [("W2", "no_route", None, "", "")])
        assert [(item.work_key, item.status) for item in queue.items("h")] == [
            ("W1", "not_found"),
            ("W2", "no_route"),
        ]
        with pytest.raises(ValueError, match="import"):
            queue.plan("h", ["W1"])
    finally:
        queue.close()


def test_settling_belongs_to_the_import_kind(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "settle.db")
    try:
        queue.create_run("h", kind=KIND_HYDRATION, session_id="s", topic_id=None, planned=[])
        with pytest.raises(ValueError, match="import"):
            queue.settled_among("h", ["W1"])
        with pytest.raises(ValueError, match="unknown run"):
            queue.record_many("missing", [("PMC1.1", "known", None, "", "")])
    finally:
        queue.close()


def test_a_v1_import_bookmark_is_migrated_without_loss(tmp_path: Path) -> None:
    path = tmp_path / "old-pmc.db"
    _old_bookmark(
        path,
        PMC_V1_SCHEMA,
        [
            ("INSERT INTO meta(key, value) VALUES ('schema_version', '1')", ()),
            (
                "INSERT INTO runs(run_id, created_at, updated_at, session_id, source, options)"
                " VALUES ('r1', '2026-01-01', '2026-01-02', 's1', '{\"inventory\": \"a.csv\"}',"
                " '{\"allow_unknown_license\": true}')",
                (),
            ),
            (
                "INSERT INTO items(run_id, version, status, paper_id, attempts, last_error,"
                " corpus_run_id, updated_at) VALUES"
                " ('r1', 'PMC1.1', 'attached', 'p1', 1, '', 'run-a', '2026-01-02'),"
                " ('r1', 'PMC2.1', 'skipped_license', NULL, 1, 'no licence', '', '2026-01-02')",
                (),
            ),
        ],
    )

    queue = BookmarkQueue(path)
    try:
        header = queue.get_run("r1")
        assert header is not None
        assert header["kind"] == KIND_PMC
        assert header["source"] == {"inventory": "a.csv"}
        assert header["options"] == {"allow_unknown_license": True}
        assert queue.counts("r1") == {"planned": 2, "attached": 1, "skipped_license": 1}
        assert queue.settled_among("r1", ["PMC1.1", "PMC2.1"]) == {"PMC1.1", "PMC2.1"}
        items = {item.work_key: item for item in queue.items("r1")}
        assert items["PMC1.1"].paper_id == "p1"
        assert items["PMC1.1"].corpus_run_id == "run-a"
        assert items["PMC2.1"].last_error == "no licence"
        assert items["PMC1.1"].attempts == 1
    finally:
        queue.close()
    assert _version(path) == "4"
    BookmarkQueue(path).close()  # idempotent


def test_a_v3_hydration_bookmark_is_migrated_without_loss(tmp_path: Path) -> None:
    path = tmp_path / "old-hyd.db"
    _old_bookmark(
        path,
        HYDRATION_V3_SCHEMA,
        [
            ("INSERT INTO meta(key, value) VALUES ('schema_version', '3')", ()),
            (
                "INSERT INTO runs(run_id, created_at, updated_at, session_id, topic_id, options)"
                " VALUES ('h1', '2026-01-01', '2026-01-02', 's1', 'topic-a', '{\"full_text\": true}')",
                (),
            ),
            (
                "INSERT INTO items(run_id, openalex_id, identifier, identifiers, title, year,"
                " quartile, pmc_version, status, paper_id, attempts, last_error, corpus_run_id,"
                " updated_at) VALUES ('h1', 'W1', '10.1000/x', '{\"doi\": \"10.1000/x\"}',"
                " 'A title', 2024, 'Q1', 'PMC1.2', 'pending', NULL, 0, '', '', '2026-01-02')",
                (),
            ),
        ],
    )

    queue = BookmarkQueue(path)
    try:
        header = queue.get_run("h1")
        assert header is not None
        assert header["kind"] == KIND_HYDRATION
        assert header["topic_id"] == "topic-a"
        assert header["options"] == {"full_text": True}
        item = queue.items("h1")[0]
        assert item.work_key == "W1"
        assert item.payload == {
            "identifier": "10.1000/x",
            "identifiers": {"doi": "10.1000/x"},
            "title": "A title",
            "year": 2024,
            "quartile": "Q1",
            "pmc_version": "PMC1.2",
        }
        assert [i.work_key for i in queue.retryable("h1")] == ["W1"]
    finally:
        queue.close()
    assert _version(path) == "4"


def test_a_v2_hydration_bookmark_without_options_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "old-hyd-v2.db"
    _old_bookmark(
        path,
        HYDRATION_V2_SCHEMA,
        [
            ("INSERT INTO meta(key, value) VALUES ('schema_version', '2')", ()),
            (
                "INSERT INTO runs(run_id, created_at, updated_at, session_id, topic_id)"
                " VALUES ('h2', '2026-01-01', '2026-01-02', 's1', NULL)",
                (),
            ),
            (
                "INSERT INTO items(run_id, openalex_id, status, updated_at)"
                " VALUES ('h2', 'W9', 'error', '2026-01-02')",
                (),
            ),
        ],
    )

    queue = BookmarkQueue(path)
    try:
        header = queue.get_run("h2")
        assert header is not None
        assert header["options"] == {}
        item = queue.items("h2")[0]
        assert item.status == "error"
        assert item.payload["pmc_version"] is None
    finally:
        queue.close()


def test_a_v1_hydration_bookmark_without_pmc_version_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "old-hyd-v1.db"
    _old_bookmark(
        path,
        HYDRATION_V1_SCHEMA,
        [
            ("INSERT INTO meta(key, value) VALUES ('schema_version', '1')", ()),
            (
                "INSERT INTO runs(run_id, created_at, updated_at, session_id, topic_id)"
                " VALUES ('h1', '2026-01-01', '2026-01-02', 's1', NULL)",
                (),
            ),
            (
                "INSERT INTO items(run_id, openalex_id, title, status, updated_at)"
                " VALUES ('h1', 'W7', 'Old', 'attached', '2026-01-02')",
                (),
            ),
        ],
    )

    queue = BookmarkQueue(path)
    try:
        item = queue.items("h1")[0]
        assert item.work_key == "W7"
        assert item.status == "attached"
        assert item.payload["pmc_version"] is None
        assert {"W7"} == {i.work_key for i in queue.open_items("h1")}
    finally:
        queue.close()


def test_an_unknown_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "future.db"
    _old_bookmark(
        path,
        PMC_V1_SCHEMA,
        [("INSERT INTO meta(key, value) VALUES ('schema_version', '99')", ())],
    )
    with pytest.raises(ValueError, match="schema 99"):
        BookmarkQueue(path)


def test_an_older_import_bookmark_is_absorbed_without_loss(tmp_path: Path) -> None:
    legacy = tmp_path / "old-pmc-sidecar.db"
    _old_bookmark(
        legacy,
        PMC_V1_SCHEMA,
        [
            ("INSERT INTO meta(key, value) VALUES ('schema_version', '1')", ()),
            (
                "INSERT INTO runs(run_id, created_at, updated_at, session_id, source, options)"
                " VALUES ('r1', '2026-01-01', '2026-01-02', 's1', '{}',"
                " '{\"allow_unknown_license\": true}')",
                (),
            ),
            (
                "INSERT INTO items(run_id, version, status, paper_id, attempts, last_error,"
                " corpus_run_id, updated_at) VALUES"
                " ('r1', 'PMC1.1', 'attached', 'p1', 1, '', 'run-a', '2026-01-02'),"
                " ('r1', 'PMC2.1', 'skipped_license', NULL, 1, 'no licence', '', '2026-01-02')",
                (),
            ),
        ],
    )

    path = tmp_path / "corpus.db.bookmark.db"
    queue = BookmarkQueue(path)
    try:
        assert queue.absorb(legacy) == {"runs": 1, "items": 2}
        assert queue.get_run("r1")["kind"] == KIND_PMC  # type: ignore[index]
        assert queue.counts("r1") == {"planned": 2, "attached": 1, "skipped_license": 1}
        assert queue.settled_among("r1", ["PMC1.1", "PMC2.1"]) == {"PMC1.1", "PMC2.1"}
        # The source is the only record of the killed run: it is not rewritten.
        assert _version(legacy) == "1"
        # A second absorb adds nothing.
        assert queue.absorb(legacy) == {"runs": 0, "items": 0}
    finally:
        queue.close()


def test_an_older_hydration_bookmark_is_absorbed_with_its_payload(tmp_path: Path) -> None:
    legacy = tmp_path / "old-hydrate-sidecar.db"
    _old_bookmark(
        legacy,
        HYDRATION_V3_SCHEMA,
        [
            ("INSERT INTO meta(key, value) VALUES ('schema_version', '3')", ()),
            (
                "INSERT INTO runs(run_id, created_at, updated_at, session_id, topic_id, options)"
                " VALUES ('h1', '2026-01-01', '2026-01-02', 's1', 'topic-a', '{}')",
                (),
            ),
            (
                "INSERT INTO items(run_id, openalex_id, identifier, identifiers, title, year,"
                " quartile, pmc_version, status, updated_at) VALUES"
                " ('h1', 'W1', '10.1000/x', '{\"doi\": \"10.1000/x\"}', 'A title', 2024,"
                " 'Q1', 'PMC1.2', 'pending', '2026-01-02')",
                (),
            ),
        ],
    )

    queue = BookmarkQueue(tmp_path / "corpus.db.bookmark.db")
    try:
        assert queue.absorb(legacy) == {"runs": 1, "items": 1}
        assert queue.get_run("h1")["kind"] == KIND_HYDRATION  # type: ignore[index]
        item = queue.items("h1")[0]
        assert item.payload["identifier"] == "10.1000/x"
        assert item.payload["identifiers"] == {"doi": "10.1000/x"}
        assert item.payload["pmc_version"] == "PMC1.2"
    finally:
        queue.close()


def test_absorb_refuses_to_write_through_a_read_only_bookmark(tmp_path: Path) -> None:
    path = tmp_path / "corpus.db.bookmark.db"
    BookmarkQueue(path).close()
    queue = BookmarkQueue(path, writable=False)
    try:
        with pytest.raises(ValueError, match="writable"):
            queue.absorb(tmp_path / "legacy.db")
    finally:
        queue.close()


def test_absorb_refuses_a_foreign_sqlite_file(tmp_path: Path) -> None:
    foreign = tmp_path / "foreign.db"
    con = sqlite3.connect(foreign)
    con.execute("CREATE TABLE something (x INTEGER)")
    con.commit()
    con.close()

    queue = BookmarkQueue(tmp_path / "corpus.db.bookmark.db")
    try:
        with pytest.raises(ValueError, match="not a bookmark file"):
            queue.absorb(foreign)
    finally:
        queue.close()
