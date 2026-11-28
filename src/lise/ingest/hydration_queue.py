"""A sidecar record of one hydration run, so a crash does not lose the work.

The corpus is the authority on what was read; this file is only a bookmark of
what was already asked for. It lives next to the corpus rather than inside the
catalogue, because rebuilding a catalogue slice must not erase the history of a
run, and one slice may be hydrated into several corpora.

A run answers three questions a crashed process could not: which catalogue rows
were planned, what became of each, and how many attempts it took. Rows are keyed
by the OpenAlex id of the work, not by the identifier used to fetch it: two rows
may share a DOI, and a paper the corpus knows under another identifier must not
be requested again. The status of an item is never trusted alone: before a retry
the corpus is asked again, because a crash between attaching a paper and
recording its outcome leaves the queue behind the truth.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "QUEUE_SCHEMA_VERSION",
    "RETRYABLE",
    "REVISITABLE",
    "HydrationQueue",
    "QueuedItem",
    "queue_path",
]

QUEUE_SCHEMA_VERSION = 3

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
    topic_id TEXT,
    -- The licence policy the run was planned under (allow_non_commercial,
    -- allow_unknown_license, full_text). A resume that asked for a different
    -- policy would widen or narrow the gate silently, so it is refused.
    options TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS items (
    run_id TEXT NOT NULL,
    -- The catalogue row: unique per work, where a DOI is not.
    openalex_id TEXT NOT NULL,
    identifier TEXT NOT NULL DEFAULT '',
    -- Every identifier the row carries, so a retry asks the corpus about all of
    -- them instead of only the one the fetch would use.
    identifiers TEXT NOT NULL DEFAULT '{}',
    title TEXT NOT NULL DEFAULT '',
    year INTEGER NOT NULL DEFAULT 0,
    quartile TEXT,
    -- The bucket object the row was planned against (PMC123.2); a resume that
    -- forgot it would fall back to the API door and lose the supplements.
    pmc_version TEXT,
    status TEXT NOT NULL,
    paper_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    corpus_run_id TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, openalex_id)
);
CREATE INDEX IF NOT EXISTS items_open ON items(run_id, status);
"""

#: Statuses a retry may pick up; every other status is a settled outcome.
RETRYABLE = ("pending", "error")
#: Statuses that may hide unrequested work: a paper can be present without its
#: text, and a resumed run must be allowed to fill that.
REVISITABLE = ("pending", "error", "known", "attached", "enriched")


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def queue_path(db_path: Path) -> Path:
    """Where the sidecar of a corpus lives: next to it, never inside it."""
    return Path(f"{db_path}.hydrate.db")


@dataclass(frozen=True)
class QueuedItem:
    """One planned catalogue row and what the last attempt made of it."""

    openalex_id: str
    identifier: str
    status: str
    identifiers: Mapping[str, str] = field(default_factory=dict)
    title: str = ""
    year: int = 0
    quartile: str | None = None
    pmc_version: str | None = None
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
        try:
            self._migrate()
        except Exception:
            self._conn.close()
            raise

    def _migrate(self) -> None:
        """Create the sidecar or bring an older one to the current schema.

        A bookmark has no rebuild path — it is the only record of what a killed
        run had asked for — so a version this build cannot read is refused
        instead of being silently stamped with a newer number.
        """
        stored = 0
        try:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
        except sqlite3.DatabaseError:
            row = None
        if row is not None:
            try:
                stored = int(row[0])
            except (TypeError, ValueError):
                raise ValueError(
                    f"bookmark {self.path} has an unreadable schema {row[0]!r}"
                ) from None
        if stored > QUEUE_SCHEMA_VERSION:
            raise ValueError(
                f"bookmark {self.path} has schema {stored}, this build needs"
                f" {QUEUE_SCHEMA_VERSION}; remove it and start a new run"
            )
        self._conn.executescript(SCHEMA)
        columns = {str(item[1]) for item in self._conn.execute("PRAGMA table_info(items)")}
        if "pmc_version" not in columns:
            self._conn.execute("ALTER TABLE items ADD COLUMN pmc_version TEXT")
        run_columns = {str(item[1]) for item in self._conn.execute("PRAGMA table_info(runs)")}
        if "options" not in run_columns:
            # v2 bookmarks have no record of the policy; they keep working, and a
            # resume of one simply has nothing to compare against.
            self._conn.execute("ALTER TABLE runs ADD COLUMN options TEXT NOT NULL DEFAULT '{}'")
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
        options: Mapping[str, Any] | None = None,
    ) -> None:
        """Record the plan once; a repeated run keeps what it already knows."""
        moment = _now()
        recorded = json.dumps(dict(options or {}), sort_keys=True)
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO runs("
                " run_id, created_at, updated_at, session_id, topic_id, options)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, moment, moment, session_id, topic_id, recorded),
            )
            self._conn.executemany(
                "INSERT OR IGNORE INTO items("
                " run_id, openalex_id, identifier, identifiers, title, year, quartile,"
                " pmc_version, status, paper_id, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run_id,
                        str(candidate.openalex_id),
                        str(candidate.identifier),
                        json.dumps(dict(candidate.identifiers), sort_keys=True),
                        str(candidate.title),
                        int(candidate.year),
                        candidate.quartile,
                        getattr(candidate, "pmc_version", None),
                        str(candidate.status),
                        candidate.paper_id,
                        moment,
                    )
                    for candidate in candidates
                ],
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one run header, or None when the sidecar never saw it."""
        row = self._conn.execute(
            "SELECT run_id, created_at, updated_at, session_id, topic_id, options"
            " FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        header = dict(row)
        try:
            stored = json.loads(header.pop("options") or "{}")
        except (TypeError, ValueError):
            stored = {}
        header["options"] = stored if isinstance(stored, dict) else {}
        return header

    def items(self, run_id: str) -> list[QueuedItem]:
        """Every planned row of a run, in plan order."""
        return self._items(run_id, None)

    def retryable(self, run_id: str) -> list[QueuedItem]:
        """Items a retry would pick up: still pending or failed last time."""
        return self._items(run_id, RETRYABLE)

    def open_items(self, run_id: str) -> list[QueuedItem]:
        """Items a resume must look at, including ones that may lack a text."""
        return self._items(run_id, REVISITABLE)

    def _items(self, run_id: str, statuses: Sequence[str] | None) -> list[QueuedItem]:
        """Select the items of a run, optionally only those in given statuses."""
        sql = (
            "SELECT openalex_id, identifier, identifiers, status, title, year, quartile,"
            " pmc_version, paper_id, attempts, last_error, corpus_run_id"
            " FROM items WHERE run_id = ?"
        )
        params: list[Any] = [run_id]
        if statuses is not None:
            marks = ", ".join("?" for _ in statuses)
            sql += f" AND status IN ({marks})"
            params.extend(statuses)
        rows = self._conn.execute(sql + " ORDER BY rowid", params).fetchall()
        return [self._item(row) for row in rows]

    @staticmethod
    def _item(row: sqlite3.Row) -> QueuedItem:
        """One queue row as a typed item."""
        raw = row["identifiers"]
        try:
            parsed = json.loads(raw) if isinstance(raw, str) and raw else {}
        except json.JSONDecodeError:
            parsed = {}
        return QueuedItem(
            openalex_id=str(row["openalex_id"]),
            identifier=str(row["identifier"]),
            status=str(row["status"]),
            identifiers={str(k): str(v) for k, v in parsed.items()} if parsed else {},
            title=str(row["title"]),
            year=int(row["year"]),
            quartile=row["quartile"],
            pmc_version=row["pmc_version"],
            paper_id=row["paper_id"],
            attempts=int(row["attempts"]),
            last_error=str(row["last_error"]),
            corpus_run_id=str(row["corpus_run_id"]),
        )

    def record_many(
        self,
        run_id: str,
        outcomes: Sequence[tuple[str, str, str | None, str, str]],
        *,
        attempt: bool = True,
    ) -> None:
        """Write the outcomes of one batch in a single transaction.

        Attempts are counted only when the source was actually asked: a paper the
        corpus already held needs no request, and a retry budget that counted it
        would read nonsense.
        """
        if not outcomes:
            return
        moment = _now()
        attempts = "attempts + 1" if attempt else "attempts"
        with self._conn:
            self._conn.executemany(
                "UPDATE items SET status = ?, paper_id = ?, last_error = ?,"
                f" corpus_run_id = ?, attempts = {attempts}, updated_at = ?"
                " WHERE run_id = ? AND openalex_id = ?",
                [
                    (status, paper_id, error, corpus_run, moment, run_id, openalex_id)
                    for openalex_id, status, paper_id, error, corpus_run in outcomes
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
