"""SQLite kernel: the durable connection, schema and lock discipline.

One shared connection, guarded by one reentrant lock, is enough for lise: the
corpus layer is embedded and its writes are serialized. WAL keeps readers from
blocking the writer, and check_same_thread=False lets the connection be used
from the threads the host hands work to.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

__all__ = ["SCHEMA_VERSION", "LiseStore", "SqliteKernel"]

SCHEMA_VERSION = 2


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


#: Tables that carried the project's former name. Renaming them keeps a database
#: created before the rename readable; the step is skipped once it has run.
_LEGACY_TABLES: tuple[tuple[str, str], ...] = (("atlas_runs", "lise_runs"),)


def _migrate_legacy_tables(conn: sqlite3.Connection) -> None:
    """Rename tables left behind by the former project name (idempotent)."""
    for old, new in _LEGACY_TABLES:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (old,)
        ).fetchone()
        if exists is None:
            continue
        taken = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (new,)
        ).fetchone()
        if taken is None:
            conn.execute(f"ALTER TABLE {old} RENAME TO {new}")


# The corpus tables and the FTS5 index/triggers are copied verbatim (apart from
# the column comments) from the Loom project (see NOTICE). The other
# tables are trimmed to what lise needs. Every statement
# is idempotent, so reopening a database is just another init.
_SCHEMA: tuple[str, ...] = (
    # -- audit / explore facts / run registry -------------------------------
    """CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor TEXT,
  action TEXT,
  session_id TEXT,
  detail TEXT,
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS session_facts (
  session_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  revision INTEGER NOT NULL,   -- append-only: (session_id, kind, revision)
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (session_id, kind, revision)
)""",
    """CREATE TABLE IF NOT EXISTS lise_runs (
  run_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  created_at TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS schema_version (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  version INTEGER NOT NULL
)""",
    # -- corpus tables (derived from Loom, Apache-2.0) -----------------------
    # Typed research corpus: metadata rows only. The payload is a small typed
    # JSON body; bulk data lives on disk and only its path + sha256 enters.
    """CREATE TABLE IF NOT EXISTS corpus_entities (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  topic_id TEXT,
  session_id TEXT,
  step_id TEXT,
  created_at TEXT NOT NULL,
  payload TEXT NOT NULL
)""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_topic ON corpus_entities (topic_id)",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_session ON corpus_entities (session_id)",
    "CREATE INDEX IF NOT EXISTS idx_corpus_entities_kind ON corpus_entities (kind)",
    # Directed relations between entities: claim->paper, hypothesis->claim, ...
    """CREATE TABLE IF NOT EXISTS corpus_links (
  src_id TEXT NOT NULL,
  dst_id TEXT NOT NULL,
  rel TEXT NOT NULL,
  PRIMARY KEY (src_id, dst_id, rel)
)""",
    """CREATE TABLE IF NOT EXISTS corpus_topics (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  question TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  -- The last attachment summary of a session in this topic (spec 8.4).
  summary TEXT NOT NULL DEFAULT ''
)""",
    # Promotion proposals: a pending row never touches the filesystem.
    """CREATE TABLE IF NOT EXISTS corpus_promotions (
  id TEXT PRIMARY KEY,
  algorithm_id TEXT NOT NULL,
  session_id TEXT,
  target TEXT NOT NULL,           -- skill | pipeline
  status TEXT NOT NULL,           -- pending | approved
  slug TEXT NOT NULL,
  payload TEXT NOT NULL,          -- JSON proposal (target_path, sha256, ...)
  created_at TEXT NOT NULL,
  approved_at TEXT,
  approved_by TEXT
)""",
    "CREATE INDEX IF NOT EXISTS idx_corpus_promotions_algorithm ON corpus_promotions (algorithm_id)",
    # -- FTS5 index over the corpus payloads --------------------------------
    # FTS5 over corpus payloads. corpus_entities.id is a TEXT uuid while an
    # external-content FTS5 table keys on an INTEGER rowid: the index follows
    # the implicit rowid of the table instead. unicode61 folds case for every
    # script, which SQLite lower() does not.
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
  INSERT INTO corpus_entities_fts(corpus_entities_fts, rowid, payload)
  VALUES('delete', old.rowid, old.payload);
END""",
    """CREATE TRIGGER IF NOT EXISTS corpus_entities_au AFTER UPDATE ON corpus_entities BEGIN
  INSERT INTO corpus_entities_fts(corpus_entities_fts, rowid, payload)
  VALUES('delete', old.rowid, old.payload);
  INSERT INTO corpus_entities_fts(rowid, payload) VALUES (new.rowid, new.payload);
END""",
)


class LiseStore(Protocol):
    """The durable connection the corpus layer depends on."""

    def locked(self) -> contextlib.AbstractContextManager[sqlite3.Connection]: ...

    def write_transaction(self) -> contextlib.AbstractContextManager[sqlite3.Connection]: ...

    def add_audit(self, actor: str, action: str, session_id: str | None, detail: str) -> None: ...

    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None: ...


class SqliteKernel:
    """One SQLite connection guarded by one reentrant lock.

    locked() yields it for reads; write_transaction() takes BEGIN IMMEDIATE
    and commits/rolls back exactly once for the outermost block. Nested write
    blocks use SAVEPOINTs, so a service can compose corpus writes and audit
    events without one inner failure discarding the outer work.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._tx_depth = 0
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._init_schema()

    def _init_schema(self) -> None:
        """Create all tables, indexes and the FTS5 index (idempotent on reopen)."""
        with self.write_transaction() as conn:
            _migrate_legacy_tables(conn)
            for statement in _SCHEMA:
                conn.execute(statement)
            # An existing database may carry corpus rows added before the index
            # existed; a rebuild keeps the external-content index in sync.
            conn.execute("INSERT INTO corpus_entities_fts(corpus_entities_fts) VALUES('rebuild')")
            conn.execute(
                "INSERT INTO schema_version (id, version) VALUES (1, ?)"
                " ON CONFLICT(id) DO UPDATE SET version = excluded.version",
                (SCHEMA_VERSION,),
            )

    @property
    def schema_version(self) -> int:
        with self.locked() as conn:
            row = conn.execute("SELECT version FROM schema_version WHERE id = 1").fetchone()
        return int(row["version"]) if row is not None else 0

    @contextlib.contextmanager
    def locked(self) -> Iterator[sqlite3.Connection]:
        """Hold the store lock and yield the shared connection for reads."""
        with self._lock:
            yield self._conn

    @contextlib.contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        """Run one serialized write transaction and yield the connection.

        The outermost block takes BEGIN IMMEDIATE and commits (or rolls back)
        exactly once. A nested block uses a SAVEPOINT, so an inner failure can
        be rolled back and caught without discarding already-applied outer
        work. A transaction left open by an earlier failed writer is rolled
        back first: it must never be committed by an unrelated later write.
        """
        with self._lock:
            if self._tx_depth > 0:
                self._tx_depth += 1
                savepoint = f"lise_sp_{self._tx_depth}"
                self._conn.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield self._conn
                except BaseException:
                    with contextlib.suppress(sqlite3.Error):
                        self._conn.execute(f"ROLLBACK TO {savepoint}")
                        self._conn.execute(f"RELEASE {savepoint}")
                    self._tx_depth -= 1
                    raise
                else:
                    try:
                        self._conn.execute(f"RELEASE {savepoint}")
                    finally:
                        self._tx_depth -= 1
                return

            if self._conn.in_transaction:
                self._conn.rollback()
            self._conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self._conn
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            finally:
                self._tx_depth = 0

    def add_audit(self, actor: str, action: str, session_id: str | None, detail: str) -> None:
        """Append one attributed human action to the journal."""
        with self.write_transaction() as conn:
            conn.execute(
                "INSERT INTO audit (actor, action, session_id, detail, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (actor, action, session_id, detail, _now()),
            )

    def set_fact(self, session_id: str, kind: str, payload: Mapping[str, Any]) -> None:
        """Append a new revision of one explore fact.

        Facts are append-only: a second write for the same kind keeps the
        previous value as an earlier revision. The payload is stored as
        canonical JSON text; facts are small (profile, decision, digest).
        """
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
        return None if row is None else json.loads(row["payload"])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> SqliteKernel:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
