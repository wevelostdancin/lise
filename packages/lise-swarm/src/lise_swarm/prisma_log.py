"""The PRISMA selection log: every article, every stage, every reason.

The log is the audit trail of a run: a paper is never silently dropped, it is
recorded with the stage it reached and why it stopped. Counts for the report
are derived from the rows, never from a counter the caller remembers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from lise.kernel import LiseStore

__all__ = [
    "PRISMA_STAGES",
    "SelectionEntry",
    "ensure_prisma_table",
    "prisma_summary",
    "record_selection",
]

#: Stable stage names; the report groups by them in this order.
PRISMA_STAGES = (
    "pool",
    "excluded_retracted",
    "excluded_year",
    "excluded_covered",
    "excluded_no_identifier",
    "excluded_no_year",
    "excluded_license",
    "excluded_no_artifact",
    "excluded_cap",
    "abstract_triage",
    "deep_read",
    "section_zoom",
)

_SCHEMA = """CREATE TABLE IF NOT EXISTS run_selection_log (
  run_id TEXT NOT NULL,
  paper_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  score REAL NOT NULL DEFAULT 0,
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  PRIMARY KEY (run_id, paper_id, stage)
)"""


@dataclass(frozen=True)
class SelectionEntry:
    """One decision about one article in one run."""

    paper_id: str
    stage: str
    score: float = 0.0
    reason: str = ""


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def ensure_prisma_table(store: LiseStore) -> None:
    with store.write_transaction() as conn:
        conn.execute(_SCHEMA)


def record_selection(store: LiseStore, run_id: str, entries: Iterable[SelectionEntry]) -> int:
    """Write the decisions of one wave; the same (paper, stage) is replaced."""
    rows = list(entries)
    if not rows:
        return 0
    with store.write_transaction() as conn:
        for entry in rows:
            conn.execute(
                "INSERT INTO run_selection_log"
                " (run_id, paper_id, stage, score, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(run_id, paper_id, stage) DO UPDATE SET"
                " score = excluded.score, reason = excluded.reason,"
                " created_at = excluded.created_at",
                (run_id, entry.paper_id, entry.stage, float(entry.score), entry.reason, _now()),
            )
    return len(rows)


def prisma_summary(store: LiseStore, run_id: str) -> dict[str, int]:
    """Counts per stage for one run, ordered like PRISMA_STAGES."""
    with store.locked() as conn:
        rows: list[sqlite3.Row] = conn.execute(
            "SELECT stage, COUNT(*) AS n FROM run_selection_log WHERE run_id = ? GROUP BY stage",
            (run_id,),
        ).fetchall()
    counts: Mapping[str, int] = {str(row["stage"]): int(row["n"]) for row in rows}
    summary = {stage: counts.get(stage, 0) for stage in PRISMA_STAGES}
    for stage, count in counts.items():
        if stage not in summary:
            summary[stage] = count
    return summary
