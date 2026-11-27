"""Run registration for evidence-backed corpus provenance.

The corpus layer needs exactly one operation of a run ledger: find a run by
find(run_id=...) is needed to resolve which session produced a run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from atlas.kernel import _now

if TYPE_CHECKING:
    from atlas.kernel import AtlasStore

__all__ = ["RunRecord", "RunRegistry", "SqliteRunRegistry"]


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    session_id: str


class RunRegistry(Protocol):
    def find(self, *, run_id: str) -> RunRecord | None: ...


class SqliteRunRegistry:
    """Write-ahead run records backed by the atlas kernel."""

    def __init__(self, store: AtlasStore) -> None:
        self._store = store

    def register(self, run_id: str, session_id: str) -> None:
        """Record a run before its side effect; a repeated id is an upsert."""
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO atlas_runs (run_id, session_id, created_at) VALUES (?, ?, ?)"
                " ON CONFLICT(run_id) DO UPDATE SET session_id = excluded.session_id",
                (run_id, session_id, _now()),
            )

    def find(self, *, run_id: str) -> RunRecord | None:
        """Return the run with this id, or None when unknown."""
        with self._store.locked() as conn:
            row = conn.execute(
                "SELECT run_id, session_id FROM atlas_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return (
            None if row is None else RunRecord(run_id=row["run_id"], session_id=row["session_id"])
        )
