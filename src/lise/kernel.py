"""SQLite kernel: one durable connection, schema migrations and lock discipline."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

__all__ = ["MIGRATIONS", "SCHEMA_VERSION", "LiseStore", "SchemaError", "SqliteKernel"]

SCHEMA_VERSION = 1


class SchemaError(RuntimeError):
    """The database schema is incompatible with this version of lise."""


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


# Every statement is idempotent, so opening a database twice is a no-op. The
# corpus tables and the FTS5 index/triggers follow the external-content layout:
# FTS5 keys on an integer rowid, while entity ids are TEXT uuids.
V1_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS schema_meta (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  version INTEGER NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  session_id TEXT,
  detail TEXT NOT NULL,
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS session_facts (
  session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  revision INTEGER NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (session_id, kind, revision)
)""",
    """CREATE TABLE IF NOT EXISTS corpus_topics (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  question TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS corpus_entities (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  topic_id TEXT,
  session_id TEXT,
  created_at TEXT NOT NULL,
  payload TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_topic ON corpus_entities (topic_id)",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_session ON corpus_entities (session_id)",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_kind ON corpus_entities (kind)",
    """CREATE TABLE IF NOT EXISTS corpus_links (
  src_id TEXT NOT NULL REFERENCES corpus_entities(id),
  dst_id TEXT NOT NULL REFERENCES corpus_entities(id),
  rel TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1.0 CHECK (confidence >= 0.0 AND confidence <= 1.0),
  reviewer_id TEXT NOT NULL DEFAULT 'agent',
  created_at TEXT NOT NULL,
  PRIMARY KEY (src_id, dst_id, rel)
)""",
    """CREATE TABLE IF NOT EXISTS corpus_hypothesis_versions (
  hypothesis_id TEXT NOT NULL REFERENCES corpus_entities(id),
  version INTEGER NOT NULL,
  status TEXT NOT NULL,
  note TEXT,
  evidence_count INTEGER NOT NULL DEFAULT 0,
  actor TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (hypothesis_id, version)
)""",
    """CREATE VIRTUAL TABLE IF NOT EXISTS corpus_entities_fts USING fts5(
  payload,
  content='corpus_entities',
  content_rowid='rowid',
  tokenize="unicode61 remove_diacritics 2"
)""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_ai AFTER INSERT ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(rowid, payload) VALUES (new.rowid, new.payload);
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_ad AFTER DELETE ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(corpus_entities_fts, rowid, payload) VALUES('delete', old.rowid, old.payload);
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_au AFTER UPDATE ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(corpus_entities_fts, rowid, payload) VALUES('delete', old.rowid, old.payload);
  INSERT INTO corpus_entities_fts(rowid, payload) VALUES (new.rowid, new.payload);
END""",
)

MIGRATIONS: dict[int, tuple[str, ...]] = {1: V1_STATEMENTS}


class LiseStore(Protocol):
    """The durable connection the corpus layer depends on."""

    def locked(self) -> contextlib.AbstractContextManager[sqlite3.Connection]: ...

    def write_transaction(self) -> contextlib.AbstractContextManager[sqlite3.Connection]: ...

    def add_audit(self, actor: str, action: str, session_id: str | None, detail: str) -> None: ...

    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None: ...

    def get_fact(self, session_id: str, kind: str) -> dict[str, Any] | None: ...


class SqliteKernel:
    """One SQLite connection guarded by one reentrant lock.

    locked() yields the shared connection for reads; write_transaction() takes
    BEGIN IMMEDIATE and commits or rolls back exactly once for the outermost
    block. Nested blocks use SAVEPOINTs so an inner failure can be caught
    without discarding the work of the outer block.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._depth = 0
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._migrate()

    def _migrate(self) -> None:
        """Bring the database to SCHEMA_VERSION inside a single transaction."""
        with self.write_transaction() as conn:
            legacy = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
            ).fetchone()
            if legacy is not None:
                raise SchemaError(
                    "incompatible lise 0.1 database: the old schema_version table is present; "
                    "start a new database or export the old one before migrating"
                )

            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
            ).fetchone()
            if table is None:
                current = 0
            else:
                row = conn.execute("SELECT version FROM schema_meta WHERE id = 1").fetchone()
                current = int(row["version"]) if row is not None else 0
            if current > SCHEMA_VERSION:
                raise SchemaError(
                    f"database schema version {current} is newer than this package "
                    f"(supports {SCHEMA_VERSION})"
                )

            for version in range(current + 1, SCHEMA_VERSION + 1):
                for statement in MIGRATIONS[version]:
                    conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_meta (id, version) VALUES (1, ?)"
                " ON CONFLICT(id) DO UPDATE SET version = excluded.version",
                (SCHEMA_VERSION,),
            )
            conn.execute("INSERT INTO corpus_entities_fts(corpus_entities_fts) VALUES('rebuild')")

    @property
    def schema_version(self) -> int:
        """The version recorded in schema_meta, or 0 when the table is absent."""
        with self.locked() as conn:
            table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
            ).fetchone()
            if table is None:
                return 0
            row = conn.execute("SELECT version FROM schema_meta WHERE id = 1").fetchone()
        return int(row["version"]) if row is not None else 0

    @contextlib.contextmanager
    def locked(self) -> Iterator[sqlite3.Connection]:
        """Hold the store lock and yield the shared connection for reads."""
        with self._lock:
            yield self._conn

    @contextlib.contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Serialize one write transaction, with SAVEPOINTs for nested blocks."""
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                savepoint = f"lise_sp_{self._depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield self._conn
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute(f"ROLLBACK TO {savepoint}")
                        self._conn.execute(f"RELEASE {savepoint}")
                    self._depth -= 1
                    raise
                else:
                    try:
                        self._conn.execute(f"RELEASE {savepoint}")
                    finally:
                        self._depth -= 1
                return

            # A transaction left open by an earlier failure must never be
            # committed by an unrelated later writer.
            if self._conn.in_transaction:
                self._conn.rollback()
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                yield self._conn
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._depth = 0

    def add_audit(self, actor: str, action: str, session_id: str | None, detail: str) -> None:
        """Append one attributed action to the audit journal."""
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO audit (actor, action, session_id, detail, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (actor, action, session_id, detail, _now()),
            )

    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None:
        """Append a new revision of one session fact; older revisions stay."""
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO session_facts (session_id, kind, revision, payload, created_at)"
                " VALUES (?, ?, (SELECT COALESCE(MAX(revision), 0) + 1"
                "                 FROM session_facts WHERE session_id = ? AND kind = ?), ?, ?)",
                (session_id, kind, session_id, kind, text, _now()),
            )

    def get_fact(self, session_id: str, kind: str) -> dict[str, Any] | None:
        """Return the latest revision of one fact, or None when never written."""
        with self.locked() as conn:
            row = conn.execute(
                "SELECT payload FROM session_facts WHERE session_id = ? AND kind = ?"
                " ORDER BY revision DESC LIMIT 1",
                (session_id, kind),
            ).fetchone()
        payload: dict[str, Any] | None = None
        if row is not None:
            payload = json.loads(row["payload"])
        return payload

    def close(self) -> None:
        """Close the shared connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SqliteKernel:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
