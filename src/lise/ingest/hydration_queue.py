"""A sidecar record of one hydration run, so a crash does not lose the work.

The corpus is the authority on what was read; this file is only a bookmark of
what was already asked for. It lives next to the corpus rather than inside the
catalogue, because rebuilding a catalogue slice must not erase the history of a
run, and one slice may be hydrated into several corpora.

A run answers three questions a crashed process could not: which candidates were
planned, what became of each, and how many attempts it took. The status of an
item is never trusted alone: before a retry the corpus is asked again, because a
crash between attaching a paper and recording its outcome leaves the queue behind
the truth.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "QUEUE_SCHEMA_VERSION",
    "HydrationQueue",
    "QueuedItem",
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
    topic_id TEXT
);
CREATE TABLE IF NOT EXISTS items (
    run_id TEXT NOT NULL,
    identifier TEXT NOT NULL,
    openalex_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    year INTEGER NOT NULL DEFAULT 0,
    quartile TEXT,
    status TEXT NOT NULL,
    paper_id TEXT,
    --: The corpus run manifest the batch that settled this item was written
    --: under; the hydration run and a corpus run are different ids.
    corpus_run_id TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, identifier)
);
CREATE INDEX IF NOT EXISTS items_open ON items(run_id, status);
"""

#: Statuses a retry may pick up; every other status is a settled outcome.
RETRYABLE = ("pending", "error")


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def queue_path(db_path: Path) -> Path:
    """Where the sidecar of a corpus lives: next to it, never inside it."""
    return Path(f"{db_path}.hydrate.db")


@dataclass(frozen=True)
class QueuedItem:
    """One planned candidate and what the last attempt made of it."""

    identifier: str
    status: str
    openalex_id: str = ""
    title: str = ""
    year: int = 0
    quartile: str | None = None
    paper_id: str | None = None
    attempts: int = 0
    last_error: str = ""
    corpus_run_id: str = ""


class HydrationQueue:
    """The bookmark of one hydration run, in its own SQLite file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        # Batches here are small and a checkpoint mid-run only adds latency.
        self._conn.execute("PRAGMA wal_autocheckpoint=65536")
        self._conn.executescript(SCHEMA)
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(QUEUE_SCHEMA_VERSION),),
        )
        self._conn.commit()

    def close(self) -> None:
        """Close the sidecar connection."""
        self._conn.close()

    def create_run(
        self,
        run_id: str,
        *,
        session_id: str,
        topic_id: str | None,
        candidates: Sequence[Any],
    ) -> None:
        """Record the plan once; a repeated run keeps what it already knows."""
        moment = _now()
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO runs(run_id, created_at, updated_at, session_id, topic_id)"
                " VALUES (?, ?, ?, ?, ?)",
                (run_id, moment, moment, session_id, topic_id),
            )
            self._conn.executemany(
                "INSERT OR IGNORE INTO items("
                " run_id, identifier, openalex_id, title, year, quartile, status, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run_id,
                        str(candidate.identifier or f"openalex_id:{candidate.openalex_id}"),
                        str(candidate.openalex_id),
                        str(candidate.title),
                        int(candidate.year),
                        candidate.quartile,
                        str(candidate.status),
                        moment,
                    )
                    for candidate in candidates
                ],
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one run header, or None when the sidecar never saw it."""
        row = self._conn.execute(
            "SELECT run_id, created_at, updated_at, session_id, topic_id"
            " FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def items(self, run_id: str) -> list[QueuedItem]:
        """Every planned item of a run, in plan order."""
        rows = self._conn.execute(
            "SELECT identifier, status, openalex_id, title, year, quartile, paper_id,"
            " attempts, last_error, corpus_run_id FROM items WHERE run_id = ? ORDER BY rowid",
            (run_id,),
        ).fetchall()
        return [
            QueuedItem(
                identifier=str(row["identifier"]),
                status=str(row["status"]),
                openalex_id=str(row["openalex_id"]),
                title=str(row["title"]),
                year=int(row["year"]),
                quartile=row["quartile"],
                paper_id=row["paper_id"],
                attempts=int(row["attempts"]),
                last_error=str(row["last_error"]),
                corpus_run_id=str(row["corpus_run_id"]),
            )
            for row in rows
        ]

    def retryable(self, run_id: str) -> list[QueuedItem]:
        """Items a retry would pick up: still pending, or failed last time."""
        marks = ", ".join("?" for _ in RETRYABLE)
        rows = self._conn.execute(
            "SELECT identifier, status, openalex_id, title, year, quartile, paper_id,"
            " attempts, last_error, corpus_run_id FROM items"
            f" WHERE run_id = ? AND status IN ({marks}) ORDER BY rowid",
            (run_id, *RETRYABLE),
        ).fetchall()
        return [
            QueuedItem(
                identifier=str(row["identifier"]),
                status=str(row["status"]),
                openalex_id=str(row["openalex_id"]),
                title=str(row["title"]),
                year=int(row["year"]),
                quartile=row["quartile"],
                paper_id=row["paper_id"],
                attempts=int(row["attempts"]),
                last_error=str(row["last_error"]),
                corpus_run_id=str(row["corpus_run_id"]),
            )
            for row in rows
        ]

    def record_many(
        self,
        run_id: str,
        outcomes: Sequence[tuple[str, str, str | None, str, str]],
        *,
        attempt: bool = True,
    ) -> None:
        """Write the outcomes of one batch in a single transaction.

        `attempt=False` records a status that needed no request — a paper the
        corpus already held — so the attempt counter keeps meaning "we asked the
        source", which is what a retry budget reads.
        """
        if not outcomes:
            return
        moment = _now()
        attempts = "attempts + 1" if attempt else "attempts"
        with self._conn:
            self._conn.executemany(
                "UPDATE items SET status = ?, paper_id = ?, last_error = ?,"
                f" corpus_run_id = ?, attempts = {attempts}, updated_at = ?"
                " WHERE run_id = ? AND identifier = ?",
                [
                    (status, paper_id, error, corpus_run, moment, run_id, identifier)
                    for identifier, status, paper_id, error, corpus_run in outcomes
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
