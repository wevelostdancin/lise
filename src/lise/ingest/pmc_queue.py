"""The bookmark of a bulk import from the PMC Open Access bucket.

A bulk run walks an inventory of millions of versions and lives for hours; the
process can die at any point. The corpus says what was read, but not which
versions were already asked for and refused for licence or retraction, so a
rerun pays for the same metadata twice and cannot report what is left. This file
answers exactly those two questions, and only them.

It is not the hydration bookmark with another key. `hydrate` plans a few hundred
catalogue rows and can write the whole plan before the first request. An
inventory is a stream, so the plan here is written one batch ahead: rows are
inserted as `pending` right before their batch is fetched, and a kill loses at
most one batch of unattempted versions. The key is the article version
(`PMC1.2`), not the PMCID: a new version of a known article is new work for the
importer, and a settled row of an older version must not close it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "QUEUE_SCHEMA_VERSION",
    "RETRYABLE",
    "SETTLED",
    "PmcQueue",
    "queue_path",
]

QUEUE_SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    session_id TEXT NOT NULL,
    -- How the run got its versions, so --resume can replay the same stream.
    source TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS items (
    run_id TEXT NOT NULL,
    -- The article version: a new version is new work, an old one is history.
    version TEXT NOT NULL,
    status TEXT NOT NULL,
    paper_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    corpus_run_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, version)
);
CREATE INDEX IF NOT EXISTS items_status ON items(run_id, status);
"""

#: Outcomes a retry must not revisit: the decision was made on real metadata.
#: A licence refusal is a verdict of this run, not an accident; changing the
#: policy means a new run, not a silent second opinion inside the old one.
SETTLED = (
    "attached",
    "known",
    "skipped_retracted",
    "skipped_license",
    "skipped_incomplete",
)
#: Outcomes a resumed run picks up again.
RETRYABLE = ("pending", "error")


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def queue_path(db_path: Path) -> Path:
    """Where the bookmark of the bulk import lives: next to the corpus."""
    return Path(f"{db_path}.ingest-pmc.db")


class PmcQueue:
    """The bookmark of one bulk run, in its own SQLite file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA wal_autocheckpoint=65536")
        self._conn.executescript(SCHEMA)
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(QUEUE_SCHEMA_VERSION),),
        )
        self._conn.commit()

    def close(self) -> None:
        """Close the bookmark connection."""
        self._conn.close()

    def create_run(
        self, run_id: str, *, session_id: str, source: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Record one run once; reusing an id must describe the same stream.

        A repeated run id resumes the same bookmark, so a different source or
        session is a caller error rather than a silent overwrite: the plan that
        was recorded would no longer describe what is being fetched.
        """
        moment = _now()
        serialised = json.dumps(dict(source), sort_keys=True)
        with self._conn:
            row = self._conn.execute(
                "SELECT session_id, source FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO runs(run_id, created_at, updated_at, session_id, source)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (run_id, moment, moment, session_id, serialised),
                )
            else:
                try:
                    stored = json.loads(str(row["source"]))
                except json.JSONDecodeError:
                    stored = {}
                if str(row["session_id"]) != session_id or stored != dict(source):
                    raise ValueError(
                        f"run {run_id!r} was recorded for another session or source;"
                        " pass a new --run-id or resume the recorded one"
                    )
                self._conn.execute(
                    "UPDATE runs SET updated_at = ? WHERE run_id = ?", (moment, run_id)
                )
        header = self.get_run(run_id)
        if header is None:  # pragma: no cover - the insert above guarantees it
            raise ValueError(f"run {run_id!r} disappeared after it was recorded")
        return header

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one run header with its source decoded, or None."""
        row = self._conn.execute(
            "SELECT run_id, created_at, updated_at, session_id, source FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        try:
            source = json.loads(str(row["source"]))
        except json.JSONDecodeError:
            source = {}
        return {
            "run_id": str(row["run_id"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "session_id": str(row["session_id"]),
            "source": dict(source) if isinstance(source, Mapping) else {},
        }

    def settled_among(self, run_id: str, versions: Sequence[str]) -> set[str]:
        """Which of these versions the run already finished.

        The bookmark is asked about one batch at a time, so a resumed run never
        loads millions of finished versions into memory to skip them.
        """
        found: set[str] = set()
        for start in range(0, len(versions), 500):
            batch = versions[start : start + 500]
            marks = ", ".join("?" for _ in batch)
            # The status filter stays in Python on purpose: adding `status IN`
            # to this query made SQLite scan the run by status instead of
            # probing the (run_id, version) primary key, and a 100-version
            # batch went from 0.1 ms to 32 ms on a 200k-row journal.
            rows = self._conn.execute(
                f"SELECT version, status FROM items WHERE run_id = ? AND version IN ({marks})",
                (run_id, *batch),
            ).fetchall()
            found.update(str(row[0]) for row in rows if str(row[1]) in SETTLED)
        return found

    def plan(self, run_id: str, versions: Sequence[str]) -> None:
        """Write the next batch as pending before any of it is fetched."""
        if not versions:
            return
        moment = _now()
        with self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO items(run_id, version, status, updated_at)"
                " VALUES (?, ?, 'pending', ?)",
                [(run_id, version, moment) for version in versions],
            )
            self._conn.execute("UPDATE runs SET updated_at = ? WHERE run_id = ?", (moment, run_id))

    def record_many(
        self,
        run_id: str,
        outcomes: Sequence[tuple[str, str, str | None, str, str]],
    ) -> None:
        """Write the outcomes of one batch in a single transaction.

        Every row here was planned *and* fetched, so the attempt is counted: the
        counter means "the source was asked", and a version the bookmark skipped
        never reaches this method.
        """
        if not outcomes:
            return
        moment = _now()
        with self._conn:
            self._conn.executemany(
                "UPDATE items SET status = ?, paper_id = ?, last_error = ?,"
                " corpus_run_id = ?, attempts = attempts + 1, updated_at = ?"
                " WHERE run_id = ? AND version = ?",
                [
                    (status, paper_id, error, corpus_run, moment, run_id, version)
                    for version, status, paper_id, error, corpus_run in outcomes
                ],
            )
            self._conn.execute("UPDATE runs SET updated_at = ? WHERE run_id = ?", (moment, run_id))

    def counts(self, run_id: str) -> dict[str, int]:
        """Count items by status, with the planned total."""
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS total FROM items WHERE run_id = ? GROUP BY status",
            (run_id,),
        ).fetchall()
        counts = {"planned": sum(int(row["total"]) for row in rows)}
        for row in rows:
            counts[str(row["status"])] = int(row["total"])
        return counts
