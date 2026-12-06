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


@dataclass(frozen=True)
class SelectionEntry:
    """One decision about one article in one run."""

    paper_id: str
    stage: str
    score: float = 0.0
    reason: str = ""


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def record_selection(store: LiseStore, run_id: str, entries: Iterable[SelectionEntry]) -> int:
    """Append a new version of each decision; the earlier one is never replaced."""
    rows = list(entries)
    if not rows:
        return 0
    with store.write_transaction() as conn:
        for entry in rows:
            version = conn.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM run_selection_log"
                " WHERE run_id = ? AND paper_id = ? AND stage = ?",
                (run_id, entry.paper_id, entry.stage),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO run_selection_log"
                " (run_id, paper_id, stage, version, score, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    entry.paper_id,
                    entry.stage,
                    version,
                    float(entry.score),
                    entry.reason,
                    _now(),
                ),
            )
    return len(rows)


def prisma_summary(store: LiseStore, run_id: str) -> dict[str, int]:
    """Counts per stage for one run; each (paper, stage) counts at its latest version."""
    with store.locked() as conn:
        rows: list[sqlite3.Row] = conn.execute(
            "SELECT stage, COUNT(*) AS n FROM run_selection_log AS l"
            " WHERE run_id = ? AND l.version = ("
            "   SELECT MAX(v.version) FROM run_selection_log AS v"
            "   WHERE v.run_id = l.run_id AND v.paper_id = l.paper_id AND v.stage = l.stage"
            " ) GROUP BY stage",
            (run_id,),
        ).fetchall()
    counts: Mapping[str, int] = {str(row["stage"]): int(row["n"]) for row in rows}
    summary = {stage: counts.get(stage, 0) for stage in PRISMA_STAGES}
    for stage, count in counts.items():
        if stage not in summary:
            summary[stage] = count
    return summary
