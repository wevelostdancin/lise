"""Builders that fill the pool from snapshots and public tables.

Everything here streams: an OpenAlex snapshot is hundreds of gigabytes and the
Scimago table has millions of rows, so each builder reads line by line and
writes in batches inside one transaction per batch.
"""

from __future__ import annotations

import csv
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from lise.pool import normalise_issn, quartiles

__all__ = ["import_fulltext", "import_scimago", "import_works"]

_WORK_COLUMNS = (
    "openalex_id",
    "doi",
    "pmid",
    "pmcid",
    "title",
    "year",
    "issn_l",
    "journal",
    "work_type",
    "domain",
    "field",
    "subfield",
    "topic",
    "is_oa",
    "license",
    "is_retracted",
    "cited_by_count",
    "updated_at",
)


def _value(row: Mapping[str, Any], key: str, default: Any = None) -> Any:
    value = row.get(key, default)
    return default if value is None else value


def import_scimago(path: Path, pool_path: Path, *, batch: int = 5_000) -> int:
    """Read the public Scimago table and write journal quartiles by field-year.

    Scimago publishes SJR, not quartiles; the quartile is the rank inside the
    field-year cohort, which is exactly how the published ranks are built.
    """
    cohorts: dict[tuple[str, int], list[tuple[str, float]]] = defaultdict(list)
    titles: dict[str, str] = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            issn = normalise_issn(str(row.get("Issn") or ""))
            if not issn:
                continue
            field = str(row.get("field") or "").strip()
            raw_year = str(row.get("year") or "").strip()
            if not field or not raw_year.isdigit():
                continue
            raw_sjr = str(row.get("SJR") or "").strip().replace(",", ".")
            try:
                sjr = float(raw_sjr)
            except ValueError:
                continue
            cohorts[(field, int(raw_year))].append((issn, sjr))
            titles.setdefault(issn, str(row.get("Title") or "").strip())

    rows: list[tuple[str, int, str, str, float, str]] = []
    for (field, year), members in cohorts.items():
        ranked = quartiles(members)
        for issn, sjr in members:
            rows.append((issn, year, field, titles.get(issn, ""), sjr, ranked[issn]))

    with sqlite3.connect(pool_path) as connection:
        for start in range(0, len(rows), batch):
            connection.executemany(
                "INSERT OR REPLACE INTO journals(issn_l, year, field, title, sjr, quartile) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows[start : start + batch],
            )
        connection.commit()
    return len(rows)


def import_works(pool_path: Path, works: Iterable[Mapping[str, Any]], *, batch: int = 2_000) -> int:
    """Insert or update catalogue rows from an OpenAlex-shaped stream."""
    total = 0
    pending: list[tuple[Any, ...]] = []
    with sqlite3.connect(pool_path) as connection:
        for row in works:
            openalex_id = str(_value(row, "openalex_id", ""))
            title = str(_value(row, "title", ""))
            year = _value(row, "year", 0)
            if not openalex_id or not title or not isinstance(year, int) or year < 1500:
                continue
            pending.append(
                (
                    openalex_id,
                    _value(row, "doi"),
                    _value(row, "pmid"),
                    _value(row, "pmcid"),
                    title,
                    year,
                    _value(row, "issn_l"),
                    _value(row, "journal"),
                    _value(row, "work_type"),
                    _value(row, "domain"),
                    _value(row, "field"),
                    _value(row, "subfield"),
                    _value(row, "topic"),
                    1 if _value(row, "is_oa") else 0,
                    _value(row, "license"),
                    1 if _value(row, "is_retracted") else 0,
                    int(_value(row, "cited_by_count", 0) or 0),
                    _value(row, "updated_at"),
                )
            )
            if len(pending) >= batch:
                _write_works(connection, pending)
                total += len(pending)
                pending = []
        if pending:
            _write_works(connection, pending)
            total += len(pending)
        connection.commit()
    return total


def _write_works(connection: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> None:
    marks = ", ".join("?" for _ in _WORK_COLUMNS)
    updates = ", ".join(f"{column}=excluded.{column}" for column in _WORK_COLUMNS[1:])
    connection.executemany(
        f"INSERT INTO works({', '.join(_WORK_COLUMNS)}) VALUES ({marks}) "
        f"ON CONFLICT(openalex_id) DO UPDATE SET {updates}",
        rows,
    )


def import_fulltext(
    pool_path: Path, rows: Iterable[Mapping[str, Any]], *, batch: int = 5_000
) -> int:
    """Mark which PMCIDs have a mirrored body and whether they carry supplements."""
    total = 0
    pending: list[tuple[Any, ...]] = []
    with sqlite3.connect(pool_path) as connection:
        for row in rows:
            pmcid = str(_value(row, "pmcid", "")).upper()
            if not pmcid.startswith("PMC"):
                continue
            pending.append(
                (
                    pmcid,
                    _value(row, "sha256"),
                    _value(row, "chars"),
                    1 if _value(row, "has_supplement") else 0,
                    _value(row, "source"),
                )
            )
            if len(pending) >= batch:
                _write_fulltext(connection, pending)
                total += len(pending)
                pending = []
        if pending:
            _write_fulltext(connection, pending)
            total += len(pending)
        connection.commit()
    return total


def _write_fulltext(connection: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> None:
    connection.executemany(
        "INSERT OR REPLACE INTO fulltext(pmcid, sha256, chars, has_supplement, source) "
        "VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    connection.executemany(
        "UPDATE works SET has_full_text = 1 WHERE pmcid = ?",
        [(row[0],) for row in rows],
    )
