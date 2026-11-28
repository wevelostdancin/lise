"""Builders that fill the pool from snapshots and public tables.

Everything here streams: an OpenAlex snapshot is hundreds of gigabytes and the
Scimago table has millions of rows, so each builder reads line by line and
writes in batches inside one transaction per batch.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from lise.pool import normalise_issn, quartiles

__all__ = [
    "import_fulltext",
    "import_openalex",
    "import_openalex_lines",
    "import_pmc_inventory",
    "import_scimago",
    "import_topics",
    "import_works",
    "iter_openalex",
    "openalex_row",
    "refresh_quartiles",
]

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
    "topic_id",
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


def import_topics(path: Path, pool_path: Path, *, batch: int = 1_000) -> int:
    """Load the OpenAlex topic vocabulary: 4516 rows, the search key of a topic.

    The vocabulary is what turns a free-text topic into canonical ids, so a work
    can be found by its second and third topic and not only the first.
    """
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError(f"topic vocabulary {path} is not a JSON array")
    rows: list[tuple[Any, ...]] = []
    for record in records:
        if not isinstance(record, Mapping):
            continue
        topic_id = _ident(record.get("id"))
        name = record.get("display_name")
        if not topic_id or not isinstance(name, str) or not name:
            continue
        keywords = record.get("keywords")
        rows.append(
            (
                topic_id,
                name,
                str(record.get("description") or ""),
                "; ".join(str(word) for word in keywords) if isinstance(keywords, list) else "",
                _nested_id(record.get("subfield")),
                _nested_name(record.get("subfield")),
                _nested_id(record.get("field")),
                _nested_name(record.get("field")),
                _nested_id(record.get("domain")),
                _nested_name(record.get("domain")),
            )
        )
    with sqlite3.connect(pool_path) as connection:
        for start in range(0, len(rows), batch):
            connection.executemany(
                "INSERT OR REPLACE INTO topics"
                "(id, display_name, description, keywords, subfield_id, subfield,"
                " field_id, field, domain_id, domain) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows[start : start + batch],
            )
        connection.commit()
    return len(rows)


def _nested_id(value: Any) -> str | None:
    """The id of a nested vocabulary entry, or None."""
    if not isinstance(value, Mapping):
        return None
    return _ident(value.get("id"))


def _nested_name(value: Any) -> str | None:
    """The display name of a nested vocabulary entry, or None."""
    name = _name(value)
    return name or None


def import_works(pool_path: Path, works: Iterable[Mapping[str, Any]], *, batch: int = 2_000) -> int:
    """Insert or update catalogue rows from an OpenAlex-shaped stream."""
    total = 0
    pending: list[tuple[Any, ...]] = []
    links: list[tuple[str, str, float | None]] = []
    rewritten: list[str] = []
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
                    _value(row, "topic_id"),
                    1 if _value(row, "is_oa") else 0,
                    _value(row, "license"),
                    1 if _value(row, "is_retracted") else 0,
                    int(_value(row, "cited_by_count", 0) or 0),
                    _value(row, "updated_at"),
                )
            )
            if "work_topics" in row:
                # The row carries the authoritative topic set, so links the work
                # no longer has are dropped instead of lingering as stale ones.
                rewritten.append(openalex_id)
                links.extend(_work_links(openalex_id, row))
            if len(pending) >= batch:
                _write_works(connection, pending, links, rewritten)
                total += len(pending)
                pending = []
                links = []
                rewritten = []
        if pending:
            _write_works(connection, pending, links, rewritten)
            total += len(pending)
        connection.commit()
    return total


def _work_links(openalex_id: str, row: Mapping[str, Any]) -> list[tuple[str, str, float | None]]:
    """The topic links of one work: every topic it carries, not only the first."""
    raw = row.get("work_topics")
    if not isinstance(raw, list):
        return []
    links: list[tuple[str, str, float | None]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        topic_id = item.get("topic_id")
        if not isinstance(topic_id, str) or not topic_id:
            continue
        score = item.get("score")
        links.append(
            (openalex_id, topic_id, float(score) if isinstance(score, (int, float)) else None)
        )
    return links


def _write_works(
    connection: sqlite3.Connection,
    rows: list[tuple[Any, ...]],
    links: list[tuple[str, str, float | None]] | None = None,
    rewritten: list[str] | None = None,
) -> None:
    marks = ", ".join("?" for _ in _WORK_COLUMNS)
    updates = ", ".join(f"{column}=excluded.{column}" for column in _WORK_COLUMNS[1:])
    connection.executemany(
        f"INSERT INTO works({', '.join(_WORK_COLUMNS)}) VALUES ({marks}) "
        f"ON CONFLICT(openalex_id) DO UPDATE SET {updates}",
        rows,
    )
    if rewritten:
        connection.executemany(
            "DELETE FROM work_topics WHERE work_id = ?", [(work_id,) for work_id in rewritten]
        )
    if links:
        connection.executemany(
            "INSERT OR REPLACE INTO work_topics(work_id, topic_id, score) VALUES (?, ?, ?)",
            links,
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
                    _value(row, "pmc_version"),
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
        "INSERT OR REPLACE INTO fulltext"
        "(pmcid, sha256, chars, has_supplement, source, pmc_version) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        rows,
    )
    connection.executemany(
        "UPDATE works SET has_full_text = 1 WHERE pmcid = ?",
        [(row[0],) for row in rows],
    )


def _name(value: Any) -> str | None:
    if isinstance(value, Mapping):
        name = value.get("display_name")
        return name if isinstance(name, str) else None
    return None


def _topic_score(item: Any) -> float:
    """The score OpenAlex gives a topic assignment, 0 when it is missing."""
    score = item.get("score") if isinstance(item, Mapping) else None
    return float(score) if isinstance(score, (int, float)) else 0.0


def _ident(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value.rstrip("/").rsplit("/", 1)[-1]


def openalex_row(work: Mapping[str, Any]) -> dict[str, Any] | None:
    """Map one OpenAlex work to the flat shape the catalogue stores."""
    openalex_id = _ident(work.get("id"))
    title = work.get("title") or work.get("display_name")
    year = work.get("publication_year")
    if not openalex_id or not isinstance(title, str) or not title:
        return None
    if not isinstance(year, int) or year < 1500:
        return None
    raw_ids = work.get("ids")
    ids: Mapping[str, Any] = raw_ids if isinstance(raw_ids, Mapping) else {}
    topics = work.get("topics")
    members = topics if isinstance(topics, list) else []
    # OpenAlex orders topics by score, but the catalogue must not depend on that
    # ordering: the primary topic is the highest score, whatever the order.
    top: Mapping[str, Any] = max(members, key=_topic_score, default={}) if members else {}
    primary = work.get("primary_location")
    primary = primary if isinstance(primary, Mapping) else {}
    source = primary.get("source")
    source = source if isinstance(source, Mapping) else {}
    best = work.get("best_oa_location")
    best = best if isinstance(best, Mapping) else {}
    open_access = work.get("open_access")
    open_access = open_access if isinstance(open_access, Mapping) else {}
    doi = work.get("doi")
    return {
        "openalex_id": openalex_id,
        "doi": doi.removeprefix("https://doi.org/").lower() if isinstance(doi, str) else None,
        "pmid": _ident(ids.get("pmid")),
        "pmcid": _ident(ids.get("pmcid")),
        "title": title,
        "year": year,
        "issn_l": source.get("issn_l"),
        "journal": source.get("display_name"),
        "work_type": work.get("type"),
        "domain": _name(top.get("domain")),
        "field": _name(top.get("field")),
        "subfield": _name(top.get("subfield")),
        "topic": top.get("display_name"),
        "topic_id": _ident(top.get("id")),
        "work_topics": [
            {"topic_id": _ident(item.get("id")), "score": item.get("score")}
            for item in members
            if isinstance(item, Mapping) and _ident(item.get("id"))
        ],
        "is_oa": bool(open_access.get("is_oa")),
        "license": best.get("license") or primary.get("license") or None,
        "is_retracted": bool(work.get("is_retracted")),
        "cited_by_count": int(work.get("cited_by_count") or 0),
        "updated_at": work.get("updated_date"),
    }


def iter_openalex(path: Path) -> Iterator[dict[str, Any]]:
    """Project one OpenAlex JSONL snapshot line into a catalogue row."""
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                work = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(work, Mapping):
                continue
            row = openalex_row(work)
            if row is not None:
                yield row


def refresh_quartiles(pool_path: Path) -> int:
    """Copy the best journal quartile into every work, once per build.

    The join at query time forced a filesort over the whole match set; the
    denormalised rank turns ordering into an index scan.
    """
    with sqlite3.connect(pool_path) as connection:
        cursor = connection.execute(
            "UPDATE works SET "
            "best_quartile_rank = COALESCE(("
            "  SELECT MIN(CAST(substr(j.quartile, 2) AS INTEGER)) FROM journals j "
            "  WHERE j.issn_l = works.issn_l AND j.year = works.year), 5), "
            "max_sjr = ("
            "  SELECT MAX(j.sjr) FROM journals j "
            "  WHERE j.issn_l = works.issn_l AND j.year = works.year)"
        )
        connection.commit()
        return cursor.rowcount


def import_openalex_lines(
    lines: Iterable[str], pool_path: Path, *, limit: int | None = None
) -> int:
    """Stream JSONL lines (a file or stdin) without buffering them all."""

    def rows() -> Iterator[dict[str, Any]]:
        for index, line in enumerate(lines):
            if limit is not None and index >= limit:
                return
            text = line.strip()
            if not text:
                continue
            try:
                work = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(work, Mapping):
                row = openalex_row(work)
                if row is not None:
                    yield row

    return import_works(pool_path, rows())


def import_openalex(path: Path, pool_path: Path, *, limit: int | None = None) -> int:
    """Stream an OpenAlex JSONL snapshot into the catalogue."""

    def bounded() -> Iterator[dict[str, Any]]:
        for index, row in enumerate(iter_openalex(path)):
            if limit is not None and index >= limit:
                return
            yield row

    return import_works(pool_path, bounded())


def import_pmc_inventory(path: Path, pool_path: Path) -> int:
    """Mark every version listed by the PMC S3 inventory as having a body."""
    from lise.ingest.pmc_s3 import read_inventory

    def rows() -> Iterator[dict[str, Any]]:
        for version in read_inventory(path):
            # The version is the part the bucket needs to fetch the object; the
            # corpus identifies the article without it.
            yield {"pmcid": version.split(".")[0], "source": "pmc-oa", "pmc_version": version}

    return import_fulltext(pool_path, rows())
