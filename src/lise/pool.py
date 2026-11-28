"""The pool: a local catalogue over scientific works, built from snapshots.

A network API answers one question at a time and charges latency for it. The
pool answers the same questions from a local SQLite catalogue in microseconds:
what exists, which domain and field it belongs to, which journal quartile it
carries, whether a full text is already mirrored, and whether it may be kept.
Snapshots fill the catalogue; the network is only used to hydrate what the
catalogue marks as available but not yet local.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "POOL_SCHEMA_VERSION",
    "SCHEMA",
    "Pool",
    "PoolError",
    "init_pool",
    "normalise_issn",
    "quartiles",
]

POOL_SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS works (
    openalex_id TEXT PRIMARY KEY,
    doi TEXT,
    pmid TEXT,
    pmcid TEXT,
    title TEXT NOT NULL,
    year INTEGER NOT NULL,
    issn_l TEXT,
    journal TEXT,
    work_type TEXT,
    domain TEXT,
    field TEXT,
    subfield TEXT,
    topic TEXT,
    is_oa INTEGER,
    license TEXT,
    is_retracted INTEGER NOT NULL DEFAULT 0,
    cited_by_count INTEGER NOT NULL DEFAULT 0,
    has_full_text INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS works_year ON works(year);
CREATE INDEX IF NOT EXISTS works_domain ON works(domain, field, year);
CREATE INDEX IF NOT EXISTS works_doi ON works(doi);
CREATE INDEX IF NOT EXISTS works_pmcid ON works(pmcid);
CREATE INDEX IF NOT EXISTS works_issn ON works(issn_l, year);
CREATE INDEX IF NOT EXISTS works_ft ON works(has_full_text, year);
CREATE TABLE IF NOT EXISTS journals (
    issn_l TEXT NOT NULL,
    year INTEGER NOT NULL,
    field TEXT NOT NULL,
    title TEXT,
    sjr REAL,
    quartile TEXT,
    PRIMARY KEY (issn_l, year, field)
);
CREATE INDEX IF NOT EXISTS journals_year ON journals(year, quartile);
CREATE TABLE IF NOT EXISTS fulltext (
    pmcid TEXT PRIMARY KEY,
    sha256 TEXT,
    chars INTEGER,
    has_supplement INTEGER NOT NULL DEFAULT 0,
    source TEXT
);
"""

_ISSN = re.compile(r"^(\d{4})-?(\d{3}[\dX])$")
_QUARTILES = ("Q1", "Q2", "Q3", "Q4")


class PoolError(ValueError):
    """The pool was asked for something it cannot answer."""


def normalise_issn(text: str) -> str:
    """Return the canonical XXXX-XXXX ISSN, or "" when it is not one."""
    raw = text.strip().upper()
    if not raw:
        return ""
    match = _ISSN.match(raw)
    if match is None:
        return ""
    return f"{match.group(1)}-{match.group(2)}"


def quartiles(rows: Sequence[tuple[str, float]], *, buckets: int = 4) -> dict[str, str]:
    """Assign Q1..Q4 by descending SJR inside one field-year cohort."""
    ranked = sorted(rows, key=lambda item: item[1], reverse=True)
    total = len(ranked)
    if total == 0:
        return {}
    result: dict[str, str] = {}
    for index, (key, _) in enumerate(ranked):
        bucket = min(buckets - 1, index * buckets // total)
        result[key] = _QUARTILES[bucket]
    return result


def init_pool(path: Path) -> None:
    """Create the catalogue schema and record its version."""
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
        connection.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(POOL_SCHEMA_VERSION),),
        )


@dataclass(frozen=True)
class Pool:
    """A read-mostly catalogue; writes happen in one builder transaction."""

    path: Path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def query(
        self,
        *,
        domain: str | None = None,
        field: str | None = None,
        topic: str | None = None,
        quartile: Sequence[str] | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        has_full_text: bool | None = None,
        license_open: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return works matching the filters, best journal quartile first."""
        if limit < 1 or limit > 10_000:
            raise PoolError("limit must be between 1 and 10000")
        clauses: list[str] = []
        params: list[Any] = []
        if domain:
            clauses.append("w.domain = ?")
            params.append(domain)
        if field:
            clauses.append("w.field = ?")
            params.append(field)
        if topic:
            clauses.append("w.topic LIKE ?")
            params.append(f"%{topic}%")
        if year_from is not None:
            clauses.append("w.year >= ?")
            params.append(year_from)
        if year_to is not None:
            clauses.append("w.year <= ?")
            params.append(year_to)
        if has_full_text is not None:
            clauses.append("w.has_full_text = ?")
            params.append(1 if has_full_text else 0)
        if license_open is not None:
            clauses.append("w.is_oa = ?")
            params.append(1 if license_open else 0)
        if quartile:
            unknown = [item for item in quartile if item not in _QUARTILES]
            if unknown:
                raise PoolError(f"unknown quartile(s): {', '.join(unknown)}")
            marks = ",".join("?" for _ in quartile)
            clauses.append(f"j.quartile IN ({marks})")
            params.extend(quartile)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT w.*, j.quartile AS quartile, j.sjr AS sjr "
            "FROM works w LEFT JOIN ("
            "SELECT issn_l, year, MIN(quartile) AS quartile, MAX(sjr) AS sjr "
            "FROM journals GROUP BY issn_l, year"
            ") j ON j.issn_l = w.issn_l AND j.year = w.year "
            f"{where} "
            "ORDER BY CASE j.quartile WHEN 'Q1' THEN 1 WHEN 'Q2' THEN 2 "
            "WHEN 'Q3' THEN 3 WHEN 'Q4' THEN 4 ELSE 5 END, w.cited_by_count DESC "
            "LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        with self.connect() as connection:
            return [dict(row) for row in connection.execute(sql, params)]

    def get(self, identifier: str) -> dict[str, Any] | None:
        """Look one work up by DOI, PMID, PMCID or OpenAlex id."""
        key = identifier.strip()
        if not key:
            raise PoolError("identifier must not be empty")
        column, value = "openalex_id", key
        lowered = key.lower()
        if lowered.startswith("doi:") or lowered.startswith("10."):
            column, value = "doi", lowered.removeprefix("doi:")
        elif lowered.startswith("pmid:"):
            column, value = "pmid", key.split(":", 1)[1]
        elif lowered.startswith("pmcid:"):
            column, value = "pmcid", key.split(":", 1)[1].upper()
        elif lowered.startswith("pmc"):
            column, value = "pmcid", key.upper()
        with self.connect() as connection:
            row = connection.execute(
                f"SELECT * FROM works WHERE {column} = ? LIMIT 1", (value,)
            ).fetchone()
            return dict(row) if row is not None else None

    def stats(self) -> dict[str, int]:
        with self.connect() as connection:
            return {
                "works": connection.execute("SELECT COUNT(*) FROM works").fetchone()[0],
                "with_full_text": connection.execute(
                    "SELECT COUNT(*) FROM works WHERE has_full_text = 1"
                ).fetchone()[0],
                "journals": connection.execute("SELECT COUNT(*) FROM journals").fetchone()[0],
                "fulltext": connection.execute("SELECT COUNT(*) FROM fulltext").fetchone()[0],
            }
