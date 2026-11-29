"""The one bookmark both bulk runs share.

A bulk import and a hydration run are the same record with different keys: which
rows were planned, what became of each, and how many attempts it took. "runs"
holds what changes the meaning of a run (its kind, session, source stream and the
policy decisions), "items" holds one row per unit of work, keyed by the work
itself — an article version for the import, an OpenAlex work for hydration.

The kind chooses the vocabulary around that shared frame: which statuses are
settled, and what the free-form payload means. The payload exists so the
hydration plan keeps its catalogue row without the import paying for columns it
never fills; a reader of one kind never interprets the other's payload.

A bookmark has no rebuild path — it is the only record of what a killed run had
asked for — so an older file is migrated in place, a newer one is refused, and a
read-only open refuses to migrate rather than change a file it cannot write.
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
    "BOOKMARK_SCHEMA_VERSION",
    "HYDRATION_REVISITABLE",
    "HYDRATION_SETTLED",
    "KIND_HYDRATION",
    "KIND_PMC",
    "PMC_SETTLED",
    "RETRYABLE",
    "BookmarkItem",
    "BookmarkQueue",
    "bookmark_path",
]

BOOKMARK_SCHEMA_VERSION = 4

#: The two runs a bookmark can record. The kind is part of the run header, not
#: of the file: one corpus keeps one bookmark for both.
KIND_PMC = "pmc-import"
KIND_HYDRATION = "hydration"

#: Outcomes a resumed run picks up again; every other status is settled work.
RETRYABLE = ("pending", "error")

#: Import outcomes a retry must not revisit: the decision was made on metadata,
#: and a licence refusal is a verdict of that run, not an accident.
PMC_SETTLED = (
    "attached",
    "known",
    "skipped_retracted",
    "skipped_license",
    "skipped_incomplete",
    # A 404/410 is terminal for that version: the object is gone.
    "not_found",
)

#: Hydration outcomes that need no new request. "skipped" is the row the
#: hydrator could not turn into a paper at all; "not_found" and "no_route" are
#: its own terminal reasons, kept by name so a resumed report still says why.
HYDRATION_SETTLED = (
    "attached",
    "known",
    "enriched",
    "skipped",
    "skipped_retracted",
    "skipped_license",
    "skipped_incomplete",
    "not_found",
    "no_route",
)

#: Statuses that may hide unrequested work: a paper can be present without its
#: text, and a resumed hydration must be allowed to fill that.
HYDRATION_REVISITABLE = ("pending", "error", "known", "attached", "enriched")

_STATUSES: Mapping[str, frozenset[str]] = {
    KIND_PMC: frozenset(RETRYABLE) | frozenset(PMC_SETTLED),
    KIND_HYDRATION: frozenset(RETRYABLE) | frozenset(HYDRATION_SETTLED),
}

#: The version-4 shape. Migrations rename the old tables aside and create these,
#: so there is one definition of the current schema and no hand-built copy of it.
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        session_id TEXT NOT NULL,
        topic_id TEXT,
        -- How the run got its work, so --resume can replay the same stream.
        source TEXT NOT NULL DEFAULT '{}',
        -- Decisions that are not part of the stream but change outcomes, e.g.
        -- the licence policy. A resume must not silently judge by another one.
        options TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE IF NOT EXISTS items (
        run_id TEXT NOT NULL,
        -- The unit of work: an article version for the import, an OpenAlex
        -- work for hydration. A new version is new work; other identifiers of
        -- the same work are payload, not another row.
        work_key TEXT NOT NULL,
        status TEXT NOT NULL,
        -- Kind-specific fields: the hydration catalogue row, empty for imports.
        payload TEXT NOT NULL DEFAULT '{}',
        paper_id TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        last_error TEXT NOT NULL DEFAULT '',
        corpus_run_id TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (run_id, work_key)
    )""",
    "CREATE INDEX IF NOT EXISTS items_status ON items(run_id, status)",
)


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def bookmark_path(db_path: Path) -> Path:
    """Where the bookmark of a corpus lives: next to it, never inside it."""
    return Path(f"{db_path}.bookmark.db")


def _decoded(raw: object) -> dict[str, Any]:
    """A JSON object column as a dict; a corrupt value reads as an empty one."""
    try:
        parsed = json.loads(str(raw))
    except json.JSONDecodeError:
        return {}
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def _status(kind: str, status: str) -> str:
    """Refuse a status the kind never produces, before it reaches the file."""
    if kind not in _STATUSES:
        raise ValueError(f"unknown run kind {kind!r}: expected one of {sorted(_STATUSES)}")
    if status not in _STATUSES[kind]:
        raise ValueError(f"unknown status {status!r} for a {kind} run")
    return status


def _legacy_catalogue(row: Mapping[str, Any]) -> dict[str, Any]:
    """The hydration catalogue row of a pre-4 bookmark, as its payload object."""
    identifiers: dict[str, str] = {}
    raw = row.get("identifiers")
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, Mapping):
            identifiers = {str(key): str(value) for key, value in parsed.items()}
    return {
        "identifier": str(row.get("identifier") or ""),
        "identifiers": identifiers,
        "title": str(row.get("title") or ""),
        "year": int(row.get("year") or 0),
        "quartile": row.get("quartile"),
        "pmc_version": row.get("pmc_version"),
    }


@dataclass(frozen=True)
class BookmarkItem:
    """One planned unit of work and what the last attempt made of it."""

    work_key: str
    status: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    paper_id: str | None = None
    attempts: int = 0
    last_error: str = ""
    corpus_run_id: str = ""


class BookmarkQueue:
    """The bookmark of one bulk run or hydration run, in its own SQLite file."""

    def __init__(self, path: Path, *, writable: bool = True) -> None:
        self.path = path
        self._writable = writable
        if not writable:
            # A dry run reads the bookmark of a recorded run without creating it
            # and without touching the meta row a writable open would rewrite.
            try:
                self._conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
            except sqlite3.Error:
                raise ValueError(f"{path} is not a bookmark file") from None
            self._conn.row_factory = sqlite3.Row
            try:
                self._check_readable()
            except Exception:
                self._conn.close()
                raise
            return
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA wal_autocheckpoint=65536")
            self._create_or_migrate()
        except Exception:
            self._conn.close()
            raise

    def close(self) -> None:
        """Close the bookmark connection."""
        self._conn.close()

    # -- schema ---------------------------------------------------------

    def _tables(self) -> set[str]:
        rows = self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {str(row[0]) for row in rows}

    def _columns(self, table: str) -> set[str]:
        rows = self._conn.execute(f"PRAGMA table_info({table})")
        return {str(row[1]) for row in rows}

    def _stored_version(self) -> int | None:
        row = self._conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            return None
        try:
            return int(row[0])
        except (TypeError, ValueError):
            raise ValueError(f"bookmark {self.path} has an unreadable schema {row[0]!r}") from None

    def _check_readable(self) -> None:
        """Refuse what this build cannot read; a read-only open cannot migrate."""
        try:
            tables = self._tables()
        except sqlite3.DatabaseError:
            raise ValueError(f"{self.path} is not a bookmark file") from None
        if "items" not in tables or "runs" not in tables or "meta" not in tables:
            raise ValueError(f"{self.path} is not a bookmark file")
        if "work_key" not in self._columns("items"):
            raise ValueError(
                f"bookmark {self.path} has an older schema; open it with a writable run"
                " to migrate it, or start a new run"
            )
        version = self._stored_version()
        if version != BOOKMARK_SCHEMA_VERSION:
            raise ValueError(
                f"bookmark {self.path} has schema {version}, this build needs"
                f" {BOOKMARK_SCHEMA_VERSION}; remove it and start a new run"
            )

    def _create_or_migrate(self) -> None:
        """Create a fresh bookmark or bring an older one to version 4, atomically."""
        tables = self._tables()
        if not {"meta", "runs", "items"} <= tables:
            with self._conn:
                self._create_schema()
            return
        version = self._stored_version()
        if "work_key" in self._columns("items"):
            # Already the current shape; only a stale stamp can be wrong.
            if version != BOOKMARK_SCHEMA_VERSION:
                if version is not None and version > BOOKMARK_SCHEMA_VERSION:
                    raise ValueError(
                        f"bookmark {self.path} has schema {version}, this build needs"
                        f" {BOOKMARK_SCHEMA_VERSION}; remove it and start a new run"
                    )
                with self._conn:
                    self._stamp()
            return
        if version is not None and version > BOOKMARK_SCHEMA_VERSION:
            raise ValueError(
                f"bookmark {self.path} has schema {version}, this build needs"
                f" {BOOKMARK_SCHEMA_VERSION}; remove it and start a new run"
            )
        item_columns = self._columns("items")
        if "version" in item_columns:
            self._migrate_import()
        elif "openalex_id" in item_columns:
            self._migrate_hydration()
        else:
            raise ValueError(f"{self.path} is not a bookmark file")

    def _create_schema(self) -> None:
        for statement in SCHEMA:
            self._conn.execute(statement)
        self._stamp()

    def _stamp(self) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(BOOKMARK_SCHEMA_VERSION),),
        )

    def _replace_tables(self, runs_sql: str, items_sql: str, params: tuple[Any, ...]) -> None:
        """Rename the old tables aside, create the new ones, copy, drop, stamp.

        One transaction: a killed migration leaves the old file intact, and the
        rows it moved are exactly the rows it copied.
        """
        with self._conn:
            self._conn.execute("ALTER TABLE runs RENAME TO runs_old")
            self._conn.execute("ALTER TABLE items RENAME TO items_old")
            self._create_schema()
            self._conn.execute(runs_sql, params)
            self._conn.execute(items_sql)
            self._conn.execute("DROP TABLE items_old")
            self._conn.execute("DROP TABLE runs_old")

    def _migrate_import(self) -> None:
        """Version 1 of the bulk-import bookmark: keyed by article version."""
        self._replace_tables(
            "INSERT INTO runs(run_id, kind, created_at, updated_at, session_id, topic_id,"
            " source, options) SELECT run_id, ?, created_at, updated_at, session_id, NULL,"
            " COALESCE(source, '{}'), COALESCE(options, '{}') FROM runs_old",
            "INSERT INTO items(run_id, work_key, status, payload, paper_id, attempts,"
            " last_error, corpus_run_id, updated_at) SELECT run_id, version, status, '{}',"
            " paper_id, COALESCE(attempts, 0), COALESCE(last_error, ''),"
            " COALESCE(corpus_run_id, ''), updated_at FROM items_old",
            (KIND_PMC,),
        )

    def _migrate_hydration(self) -> None:
        """Versions 1-3 of the hydration bookmark: keyed by the OpenAlex work.

        Older files lack columns rather than carrying empty ones (v1 has no
        pmc_version, v2 no runs.options), so the copy asks the file what it has.
        """
        run_columns = self._columns("runs")
        item_columns = self._columns("items")
        options = "COALESCE(options, '{}')" if "options" in run_columns else "'{}'"
        pmc_version = "pmc_version" if "pmc_version" in item_columns else "NULL"
        identifiers = (
            "CASE WHEN identifiers IS NULL OR identifiers = ''"
            " OR NOT json_valid(identifiers) THEN json('{}') ELSE json(identifiers) END"
        )
        self._replace_tables(
            "INSERT INTO runs(run_id, kind, created_at, updated_at, session_id, topic_id,"
            f" source, options) SELECT run_id, ?, created_at, updated_at, session_id,"
            f" topic_id, '{{}}', {options} FROM runs_old",
            "INSERT INTO items(run_id, work_key, status, payload, paper_id, attempts,"
            " last_error, corpus_run_id, updated_at) SELECT run_id, openalex_id, status,"
            f" json_object('identifier', COALESCE(identifier, ''),"
            f" 'identifiers', {identifiers},"
            " 'title', COALESCE(title, ''), 'year', COALESCE(year, 0),"
            f" 'quartile', quartile, 'pmc_version', {pmc_version}),"
            " paper_id, COALESCE(attempts, 0), COALESCE(last_error, ''),"
            " COALESCE(corpus_run_id, ''), updated_at FROM items_old",
            (KIND_HYDRATION,),
        )

    def absorb(self, legacy_path: Path) -> dict[str, int]:
        """Copy an older bookmark file into this one; the source is not changed.

        The two sidecars of one corpus are being merged into one file, and the
        files that exist today are the only record of what a killed run had
        asked for: they are read, never rewritten. The copy is idempotent by run
        id and work key, so a repeat after a crash adds nothing.
        """
        if not self._writable:
            raise ValueError(f"{legacy_path} can only be absorbed by a writable bookmark")
        if not legacy_path.exists():
            return {"runs": 0, "items": 0}
        source = sqlite3.connect(f"{legacy_path.resolve().as_uri()}?mode=ro", uri=True)
        source.row_factory = sqlite3.Row
        try:
            tables = {
                str(row[0])
                for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if not {"runs", "items"} <= tables:
                raise ValueError(f"{legacy_path} is not a bookmark file")
            item_columns = {str(row[1]) for row in source.execute("PRAGMA table_info(items)")}
            if "version" in item_columns:
                fallback_kind = KIND_PMC
            elif "openalex_id" in item_columns or "work_key" in item_columns:
                fallback_kind = KIND_HYDRATION
            else:
                raise ValueError(f"{legacy_path} is not a bookmark file")
            before_runs = self._conn.total_changes
            with self._conn:
                for run in source.execute("SELECT * FROM runs"):
                    record = dict(run)
                    self._conn.execute(
                        "INSERT OR IGNORE INTO runs(run_id, kind, created_at, updated_at,"
                        " session_id, topic_id, source, options)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(record["run_id"]),
                            str(record.get("kind") or fallback_kind),
                            str(record["created_at"]),
                            str(record["updated_at"]),
                            str(record["session_id"]),
                            record.get("topic_id"),
                            str(record.get("source") or "{}"),
                            str(record.get("options") or "{}"),
                        ),
                    )
            before_items = self._conn.total_changes
            with self._conn:
                for item in source.execute("SELECT * FROM items"):
                    record = dict(item)
                    payload = record.get("payload")
                    if payload is None:
                        payload = (
                            "{}"
                            if fallback_kind == KIND_PMC
                            else json.dumps(_legacy_catalogue(record), sort_keys=True)
                        )
                    work_key = record.get("work_key")
                    if work_key is None:
                        work_key = record.get("version") or record.get("openalex_id")
                    self._conn.execute(
                        "INSERT OR IGNORE INTO items(run_id, work_key, status, payload,"
                        " paper_id, attempts, last_error, corpus_run_id, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(record["run_id"]),
                            str(work_key),
                            str(record["status"]),
                            str(payload),
                            record.get("paper_id"),
                            int(record.get("attempts") or 0),
                            str(record.get("last_error") or ""),
                            str(record.get("corpus_run_id") or ""),
                            str(record["updated_at"]),
                        ),
                    )
            return {
                "runs": before_items - before_runs,
                "items": self._conn.total_changes - before_items,
            }
        finally:
            source.close()

    # -- runs -----------------------------------------------------------

    def create_run(
        self,
        run_id: str,
        *,
        kind: str,
        session_id: str,
        topic_id: str | None = None,
        source: Mapping[str, Any] | None = None,
        options: Mapping[str, Any] | None = None,
        planned: Sequence[tuple[str, Mapping[str, Any], str]] = (),
    ) -> dict[str, Any]:
        """Record one run once; reusing an id must describe the same run.

        A repeated run id resumes the same bookmark, so a different kind,
        session, source or policy is a caller error rather than a silent
        overwrite: the plan that was recorded would no longer describe what is
        being fetched. Planned rows are idempotent — a re-plan of the same work
        keeps what the file already knows.
        """
        if kind not in _STATUSES:
            raise ValueError(f"unknown run kind {kind!r}: expected one of {sorted(_STATUSES)}")
        rows = [
            (str(key), json.dumps(dict(payload or {}), sort_keys=True), _status(kind, status))
            for key, payload, status in planned
        ]
        moment = _now()
        serialised_source = json.dumps(dict(source or {}), sort_keys=True)
        serialised_options = json.dumps(dict(options or {}), sort_keys=True)
        with self._conn:
            row = self._conn.execute(
                "SELECT kind, session_id, topic_id, source, options FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO runs(run_id, kind, created_at, updated_at, session_id,"
                    " topic_id, source, options) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        kind,
                        moment,
                        moment,
                        session_id,
                        topic_id,
                        serialised_source,
                        serialised_options,
                    ),
                )
            else:
                if (
                    str(row["kind"]) != kind
                    or str(row["session_id"]) != session_id
                    or row["topic_id"] != topic_id
                    or _decoded(row["source"]) != dict(source or {})
                    or _decoded(row["options"]) != dict(options or {})
                ):
                    raise ValueError(
                        f"run {run_id!r} was recorded for another session, source or policy"
                        " (or another run kind); pass a new --run-id or resume the recorded one"
                    )
                self._conn.execute(
                    "UPDATE runs SET updated_at = ? WHERE run_id = ?", (moment, run_id)
                )
            if rows:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO items(run_id, work_key, status, payload, updated_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    [(run_id, key, status, payload, moment) for key, payload, status in rows],
                )
        header = self.get_run(run_id)
        if header is None:  # pragma: no cover - the insert above guarantees it
            raise ValueError(f"run {run_id!r} disappeared after it was recorded")
        return header

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        """Return one run header with its source and options decoded, or None."""
        row = self._conn.execute(
            "SELECT run_id, kind, created_at, updated_at, session_id, topic_id, source, options"
            " FROM runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "run_id": str(row["run_id"]),
            "kind": str(row["kind"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "session_id": str(row["session_id"]),
            "topic_id": row["topic_id"],
            "source": _decoded(row["source"]),
            "options": _decoded(row["options"]),
        }

    def _run_kind(self, run_id: str) -> str:
        """The kind of a recorded run; work operations need it."""
        row = self._conn.execute("SELECT kind FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown run {run_id!r}")
        return str(row["kind"])

    # -- items ----------------------------------------------------------

    def plan(self, run_id: str, work_keys: Sequence[str]) -> None:
        """Write the next import batch as pending before any of it is fetched.

        Planning without a payload belongs to the import: a hydration run plans
        its catalogue rows together with their payload through create_run.
        """
        kind = self._run_kind(run_id)
        if kind != KIND_PMC:
            raise ValueError(f"plan() belongs to a {KIND_PMC} run, not a {kind} run")
        if not work_keys:
            return
        moment = _now()
        with self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO items(run_id, work_key, status, updated_at)"
                " VALUES (?, ?, 'pending', ?)",
                [(run_id, str(key), moment) for key in work_keys],
            )
            self._conn.execute("UPDATE runs SET updated_at = ? WHERE run_id = ?", (moment, run_id))

    def settled_among(self, run_id: str, work_keys: Sequence[str]) -> set[str]:
        """Which of these import keys the run already finished.

        The bookmark is asked about one batch at a time, so a resumed run never
        loads millions of finished versions into memory to skip them.
        """
        kind = self._run_kind(run_id)
        if kind != KIND_PMC:
            raise ValueError(f"settled_among() belongs to a {KIND_PMC} run, not a {kind} run")
        settled = frozenset(PMC_SETTLED)
        found: set[str] = set()
        for start in range(0, len(work_keys), 500):
            batch = [str(key) for key in work_keys[start : start + 500]]
            marks = ", ".join("?" for _ in batch)
            # The status filter stays in Python on purpose: adding a status IN
            # clause here made SQLite scan the run by status instead of probing
            # the (run_id, work_key) primary key.
            rows = self._conn.execute(
                f"SELECT work_key, status FROM items WHERE run_id = ? AND work_key IN ({marks})",
                (run_id, *batch),
            ).fetchall()
            found.update(str(row[0]) for row in rows if str(row[1]) in settled)
        return found

    def items(self, run_id: str, statuses: Sequence[str] | None = None) -> list[BookmarkItem]:
        """Every planned item of a run, optionally only those in given statuses."""
        sql = (
            "SELECT work_key, status, payload, paper_id, attempts, last_error, corpus_run_id"
            " FROM items WHERE run_id = ?"
        )
        params: list[Any] = [run_id]
        if statuses is not None:
            marks = ", ".join("?" for _ in statuses)
            sql += f" AND status IN ({marks})"
            params.extend(statuses)
        rows = self._conn.execute(sql + " ORDER BY rowid", params).fetchall()
        return [self._item(row) for row in rows]

    def retryable(self, run_id: str) -> list[BookmarkItem]:
        """Items a retry picks up: still pending or failed last time."""
        return self.items(run_id, RETRYABLE)

    def open_items(self, run_id: str) -> list[BookmarkItem]:
        """Hydration items a resume must look at, including ones that may lack a text."""
        kind = self._run_kind(run_id)
        if kind != KIND_HYDRATION:
            raise ValueError(f"open_items() belongs to a {KIND_HYDRATION} run, not a {kind} run")
        return self.items(run_id, HYDRATION_REVISITABLE)

    @staticmethod
    def _item(row: sqlite3.Row) -> BookmarkItem:
        """One bookmark row as a typed item."""
        return BookmarkItem(
            work_key=str(row["work_key"]),
            status=str(row["status"]),
            payload=_decoded(row["payload"]),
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
        kind = self._run_kind(run_id)
        for _, status, _, _, _ in outcomes:
            _status(kind, status)
        if not outcomes:
            return
        moment = _now()
        attempts = "attempts + 1" if attempt else "attempts"
        with self._conn:
            self._conn.executemany(
                "UPDATE items SET status = ?, paper_id = ?, last_error = ?,"
                f" corpus_run_id = ?, attempts = {attempts}, updated_at = ?"
                " WHERE run_id = ? AND work_key = ?",
                [
                    (status, paper_id, error, corpus_run, moment, run_id, str(key))
                    for key, status, paper_id, error, corpus_run in outcomes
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
