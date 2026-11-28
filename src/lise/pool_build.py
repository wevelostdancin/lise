"""Builders that fill the pool from snapshots and public tables.

Everything here streams: an OpenAlex snapshot is hundreds of gigabytes and the
Scimago table has millions of rows, so each builder reads line by line and
writes in batches inside one transaction per batch.
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.pool import normalise_issn, quartiles

__all__ = [
    "SyncReport",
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
    "sync_openalex",
    "sync_openalex_lines",
    "sync_pmc_inventory",
    "sync_works",
]

#: `PMC123.2` — the version part decides whether the catalogue is behind.
_PMC_VERSION = re.compile(r"^PMC(\d+)(?:\.(\d+))?$")


def _version_rank(version: str) -> tuple[int, int] | None:
    """Order PMC versions numerically: PMC1.10 is newer than PMC1.9, not older."""
    match = _PMC_VERSION.fullmatch(version.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2) or 0)


@dataclass(frozen=True)
class SyncReport:
    """What one incremental catalogue update changed, and what it left alone."""

    source: str
    seen: int
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    #: The source lags behind the catalogue: older version or older timestamp.
    stale: int = 0
    #: The same key repeated inside one batch; the newest row/version won.
    duplicate: int = 0
    #: Catalogue rows the source no longer lists (PMC inventory only).
    absent: int = 0
    pruned: int = 0
    #: Works whose denormalised journal quartile was recomputed.
    ranked: int = 0
    #: The source was cut by `limit`, so absence was not established.
    truncated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "seen": self.seen,
            "added": self.added,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "stale": self.stale,
            "duplicate": self.duplicate,
            "absent": self.absent,
            "pruned": self.pruned,
            "ranked": self.ranked,
            "truncated": self.truncated,
        }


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


def _moment(text: str) -> datetime | None:
    """Parse an ISO timestamp as a naive UTC moment, or None if it is not one."""
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _compare_updates(incoming: str, stored: str) -> int:
    """Order a source row against the stored one: -1 older, 0 same, 1 newer.

    An empty or unreadable timestamp carries no signal, so the stored row wins;
    there is no text fallback, because comparing a date with garbage as text
    would invent an order. ISO strings compared as text disagree when the same
    instant is spelled differently ("Z" against "+00:00"), so timestamps are
    compared as moments.
    """
    if not incoming or not stored:
        return 0
    left, right = _moment(incoming), _moment(stored)
    if left is None or right is None:
        # A timestamp this code cannot read is not an order: the stored row
        # wins instead of being overwritten by a lexicographic accident.
        return 0
    return (left > right) - (left < right)


def _pmcid(value: Any) -> Any:
    """Normalize a PMCID for matching: PMC123, never pmc123 or a bare 123."""
    if not isinstance(value, str) or not value.strip():
        return value
    text = value.strip().upper()
    if text.startswith("PMC"):
        return text
    return f"PMC{text}" if text.isdigit() else text


def _work_values(row: Mapping[str, Any]) -> tuple[Any, ...] | None:
    """One catalogue row as the column tuple `works` takes, or None if invalid."""
    openalex_id = str(_value(row, "openalex_id", ""))
    title = str(_value(row, "title", ""))
    year = _value(row, "year", 0)
    if not openalex_id or not title or not isinstance(year, int) or year < 1500:
        return None
    return (
        openalex_id,
        _value(row, "doi"),
        _value(row, "pmid"),
        _pmcid(_value(row, "pmcid")),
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


def import_works(pool_path: Path, works: Iterable[Mapping[str, Any]], *, batch: int = 2_000) -> int:
    """Insert or update catalogue rows from an OpenAlex-shaped stream."""
    total = 0
    pending: list[tuple[Any, ...]] = []
    links: list[tuple[str, str, float | None]] = []
    rewritten: list[str] = []
    with sqlite3.connect(pool_path) as connection:
        for row in works:
            values = _work_values(row)
            if values is None:
                continue
            openalex_id = str(values[0])
            pending.append(values)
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
    # A work written after its PMCID was already catalogued used to keep the
    # default 0, and a work that changed PMCID kept a flag for the old one.
    # The flag is a function of the row, so recompute it for what was written.
    _sync_fulltext_flags(connection, [str(values[0]) for values in rows])


def _sync_fulltext_flags(connection: sqlite3.Connection, work_ids: Sequence[str]) -> None:
    """Make `has_full_text` agree with the fulltext rows for these works."""
    unique = list(dict.fromkeys(work_ids))
    for start in range(0, len(unique), 500):
        chunk = unique[start : start + 500]
        marks = ", ".join("?" for _ in chunk)
        connection.execute(
            "UPDATE works SET has_full_text = EXISTS ("
            "  SELECT 1 FROM fulltext f WHERE f.pmcid = works.pmcid)"
            f" WHERE openalex_id IN ({marks})",
            chunk,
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
            # No key means "this caller does not know", not "no supplements":
            # the merge keeps what the catalogue was told before.
            supplement = row.get("has_supplement")
            pending.append(
                (
                    pmcid,
                    _value(row, "sha256"),
                    _value(row, "chars"),
                    None if supplement is None else (1 if supplement else 0),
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
    # An inventory row knows the version and the source, not the digest, the
    # size or the supplements; REPLACE used to wipe those columns of a row it
    # could not describe, so the merge keeps what the caller did not supply.
    # `has_supplement` is separate because it is tri-state: absent means "this
    # caller does not know", while an explicit false must be able to clear a
    # flag that a previous mirror set.
    unknown = [row[:3] + row[4:] for row in rows if row[3] is None]
    known = [row for row in rows if row[3] is not None]
    if unknown:
        connection.executemany(
            "INSERT INTO fulltext"
            "(pmcid, sha256, chars, has_supplement, source, pmc_version) "
            "VALUES (?, ?, ?, 0, ?, ?) "
            "ON CONFLICT(pmcid) DO UPDATE SET "
            "sha256 = COALESCE(excluded.sha256, fulltext.sha256), "
            "chars = COALESCE(excluded.chars, fulltext.chars), "
            "source = COALESCE(fulltext.source, excluded.source), "
            "pmc_version = COALESCE(excluded.pmc_version, fulltext.pmc_version)",
            unknown,
        )
    if known:
        connection.executemany(
            "INSERT INTO fulltext"
            "(pmcid, sha256, chars, has_supplement, source, pmc_version) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(pmcid) DO UPDATE SET "
            "sha256 = COALESCE(excluded.sha256, fulltext.sha256), "
            "chars = COALESCE(excluded.chars, fulltext.chars), "
            "has_supplement = excluded.has_supplement, "
            "source = COALESCE(fulltext.source, excluded.source), "
            "pmc_version = COALESCE(excluded.pmc_version, fulltext.pmc_version)",
            known,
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
        "pmcid": _pmcid(_ident(ids.get("pmcid"))),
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


def refresh_quartiles(
    pool_path: Path, *, work_ids: Sequence[str] | None = None, batch: int = 500
) -> int:
    """Copy the best journal quartile into works: every one, or just these ids.

    The join at query time forced a filesort over the whole match set; the
    denormalised rank turns ordering into an index scan. A full build can afford
    one statement over the whole catalogue; an incremental sync must not pay for
    it to rank the few works it wrote, and a new work with rank 5 would sort
    after every Q1 work until the next rebuild.
    """
    update = (
        "UPDATE works SET "
        "best_quartile_rank = COALESCE(("
        "  SELECT MIN(CAST(substr(j.quartile, 2) AS INTEGER)) FROM journals j "
        "  WHERE j.issn_l = works.issn_l AND j.year = works.year), 5), "
        "max_sjr = ("
        "  SELECT MAX(j.sjr) FROM journals j "
        "  WHERE j.issn_l = works.issn_l AND j.year = works.year)"
    )
    with sqlite3.connect(pool_path) as connection:
        if work_ids is None:
            cursor = connection.execute(update)
            connection.commit()
            return int(cursor.rowcount)
        ranked = _rank_works(connection, work_ids, batch=batch)
        connection.commit()
        return ranked


def _rank_works(
    connection: sqlite3.Connection, work_ids: Sequence[str], *, batch: int = 500
) -> int:
    """Recompute the denormalised quartile for these works, in this transaction."""
    update = (
        "UPDATE works SET "
        "best_quartile_rank = COALESCE(("
        "  SELECT MIN(CAST(substr(j.quartile, 2) AS INTEGER)) FROM journals j "
        "  WHERE j.issn_l = works.issn_l AND j.year = works.year), 5), "
        "max_sjr = ("
        "  SELECT MAX(j.sjr) FROM journals j "
        "  WHERE j.issn_l = works.issn_l AND j.year = works.year)"
    )
    ranked = 0
    unique = list(dict.fromkeys(work_ids))
    for start in range(0, len(unique), max(1, batch)):
        chunk = unique[start : start + batch]
        marks = ", ".join("?" for _ in chunk)
        cursor = connection.execute(f"{update} WHERE openalex_id IN ({marks})", chunk)
        ranked += int(cursor.rowcount)
    return ranked


def import_openalex_lines(
    lines: Iterable[str], pool_path: Path, *, limit: int | None = None
) -> int:
    """Stream JSONL lines (a file or stdin) without buffering them all."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")

    def rows() -> Iterator[dict[str, Any]]:
        # `limit` counts works, not lines: a malformed line produces no work and
        # must not consume the budget, exactly as in the file path.
        kept = 0
        for line in lines:
            if limit is not None and kept >= limit:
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
                    kept += 1
                    yield row

    return import_works(pool_path, rows())


def import_openalex(path: Path, pool_path: Path, *, limit: int | None = None) -> int:
    """Stream an OpenAlex JSONL snapshot into the catalogue."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")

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


def sync_pmc_inventory(
    path: Path,
    pool_path: Path,
    *,
    prune: bool = False,
    limit: int | None = None,
    batch: int = 2_000,
) -> SyncReport:
    """Bring the fulltext table up to date from one inventory, writing only changes.

    The inventory says what the bucket holds now, so the catalogue is the
    reference for what changed: the same version is left alone, a newer version
    replaces the row, an older one is reported as stale, and a PMCID the
    catalogue knows but the inventory no longer lists is *absent*. Absent rows
    are always counted and deleted only with `prune`: the corpus may already
    hold a copy, and dropping a catalogue row is a statement about the bucket.
    """
    from lise.ingest.pmc_s3 import read_inventory

    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")
    if batch < 1:
        raise ValueError("batch must be at least 1")
    if prune and limit is not None:
        raise ValueError("refusing to prune a truncated scan: drop limit")
    seen = added = updated = unchanged = stale = duplicate = 0
    with sqlite3.connect(pool_path) as connection:
        # The inventory is millions of versions; the set of seen PMCIDs belongs
        # on disk, not in this process's memory, and no file order is assumed.
        connection.execute("PRAGMA temp_store = FILE")
        connection.execute("DROP TABLE IF EXISTS temp.seen_pmc")
        connection.execute("CREATE TEMP TABLE seen_pmc (pmcid TEXT PRIMARY KEY)")
        pending: list[tuple[str, str]] = []

        def flush() -> None:
            nonlocal added, updated, unchanged, stale, duplicate
            if not pending:
                return
            # One PMCID, one decision: the inventory should list an article
            # once, but a repeated key inside a batch must not count twice or
            # let the older of the two versions win.
            newest: dict[str, str] = {}
            for pmcid, version in pending:
                previous = newest.get(pmcid)
                if previous is None:
                    newest[pmcid] = version
                    continue
                duplicate += 1
                if (_version_rank(version) or (-1, -1)) > (_version_rank(previous) or (-1, -1)):
                    newest[pmcid] = version
            pmcids = list(newest)
            connection.executemany(
                "INSERT OR IGNORE INTO seen_pmc(pmcid) VALUES (?)",
                [(pmcid,) for pmcid in pmcids],
            )
            marks = ", ".join("?" for _ in pmcids)
            known = {
                str(row[0]): str(row[1] or "")
                for row in connection.execute(
                    f"SELECT pmcid, pmc_version FROM fulltext WHERE pmcid IN ({marks})",
                    pmcids,
                )
            }
            writes: list[tuple[str, str]] = []
            for pmcid, version in newest.items():
                current = known.get(pmcid)
                if current is None:
                    added += 1
                    writes.append((pmcid, version))
                    continue
                if current == version:
                    unchanged += 1
                    continue
                before, after = _version_rank(current), _version_rank(version)
                if before is not None and after is not None and after <= before:
                    stale += 1
                    continue
                updated += 1
                writes.append((pmcid, version))
            if writes:
                connection.executemany(
                    # Never relabel an existing row: a `host` row describes a
                    # local copy, and turning it into `pmc-oa` would let a later
                    # prune delete a catalogue entry whose bytes are on disk.
                    "INSERT INTO fulltext(pmcid, source, pmc_version)"
                    " VALUES (?, 'pmc-oa', ?)"
                    " ON CONFLICT(pmcid) DO UPDATE SET pmc_version = excluded.pmc_version",
                    writes,
                )
                ids = list(dict.fromkeys(pmcid for pmcid, _ in writes))
                marks = ", ".join("?" for _ in ids)
                connection.execute(
                    f"UPDATE works SET has_full_text = 1 WHERE pmcid IN ({marks})", ids
                )
            connection.commit()
            pending.clear()

        stream = iter(read_inventory(path))
        truncated = False
        while True:
            version = next(stream, None)
            if version is None:
                break
            if limit is not None and seen >= limit:
                # The extra record already read is the proof of truncation: a
                # file that ended exactly at the limit was read whole, so its
                # absence can still be trusted.
                truncated = True
                break
            seen += 1
            pending.append((version.split(".")[0], version))
            if len(pending) >= batch:
                flush()
        flush()

        if prune and seen == 0:
            raise ValueError("refusing to prune against an inventory that lists no versions")
        absent = 0
        pruned = 0
        if not truncated:
            # Snapshot the absent PMCIDs once: deleting while a cursor over
            # `fulltext` is open would make the rest of the scan unpredictable.
            connection.execute("DROP TABLE IF EXISTS temp.gone_pmc")
            connection.execute("CREATE TEMP TABLE gone_pmc (pmcid TEXT PRIMARY KEY)")
            connection.execute(
                "INSERT OR IGNORE INTO gone_pmc(pmcid)"
                " SELECT f.pmcid FROM fulltext f WHERE f.source = 'pmc-oa'"
                " AND NOT EXISTS (SELECT 1 FROM seen_pmc s WHERE s.pmcid = f.pmcid)"
            )
            absent = int(connection.execute("SELECT COUNT(*) FROM gone_pmc").fetchone()[0])
        # A truncated scan cannot establish absence: the rest of the inventory
        # was never looked at, so every PMC row beyond the limit would look gone.
        if prune:
            while True:
                chunk = [
                    str(row[0])
                    for row in connection.execute(
                        "SELECT pmcid FROM gone_pmc LIMIT ?", (batch,)
                    ).fetchall()
                ]
                if not chunk:
                    break
                marks = ", ".join("?" for _ in chunk)
                connection.execute(
                    f"DELETE FROM fulltext WHERE pmcid IN ({marks}) AND source = 'pmc-oa'", chunk
                )
                connection.execute(
                    "UPDATE works SET has_full_text = EXISTS ("
                    "  SELECT 1 FROM fulltext f WHERE f.pmcid = works.pmcid)"
                    f" WHERE pmcid IN ({marks})",
                    chunk,
                )
                connection.execute(f"DELETE FROM gone_pmc WHERE pmcid IN ({marks})", chunk)
                connection.commit()
                pruned += len(chunk)
        connection.execute("DROP TABLE temp.seen_pmc")
        connection.execute("DROP TABLE IF EXISTS temp.gone_pmc")
        connection.commit()
    return SyncReport(
        source="pmc-inventory",
        seen=seen,
        added=added,
        updated=updated,
        unchanged=unchanged,
        stale=stale,
        duplicate=duplicate,
        absent=absent,
        pruned=pruned,
        truncated=truncated,
    )


def sync_works(
    pool_path: Path,
    works: Iterable[Mapping[str, Any]],
    *,
    batch: int = 500,
    truncated: bool = False,
) -> SyncReport:
    """Write only the works whose snapshot row is newer than the catalogue row.

    An OpenAlex snapshot is a full dump; the catalogue already holds most of it,
    so re-upserting every row pays for writes that change nothing. A row with an
    `updated_at` not newer than the stored one is skipped; when either side has
    no timestamp the question cannot be answered, and the stored row wins. A
    work repeated inside one batch keeps its newest row, so a stale duplicate
    cannot roll the catalogue back behind a row the same batch already saw.
    """
    if batch < 1:
        raise ValueError("batch must be at least 1")
    seen = added = updated = unchanged = stale = duplicate = ranked = 0
    with sqlite3.connect(pool_path) as connection:
        pending: dict[str, tuple[tuple[Any, ...], Mapping[str, Any]]] = {}

        def flush() -> None:
            nonlocal added, updated, unchanged, stale, duplicate, ranked
            if not pending:
                return
            ids = list(pending)
            marks = ", ".join("?" for _ in ids)
            stored = {
                str(row[0]): str(row[1] or "")
                for row in connection.execute(
                    f"SELECT openalex_id, updated_at FROM works WHERE openalex_id IN ({marks})",
                    ids,
                )
            }
            write: list[tuple[Any, ...]] = []
            links: list[tuple[str, str, float | None]] = []
            rewritten: list[str] = []
            for openalex_id, (values, row) in pending.items():
                current = stored.get(openalex_id)
                if current is None:
                    added += 1
                else:
                    order = _compare_updates(str(values[-1] or ""), current)
                    if order < 0:
                        stale += 1
                        continue
                    if order == 0:
                        unchanged += 1
                        continue
                    updated += 1
                write.append(values)
                if "work_topics" in row:
                    # The row carries the authoritative topic set, as in import.
                    rewritten.append(openalex_id)
                    links.extend(_work_links(openalex_id, row))
            if write:
                _write_works(connection, write, links, rewritten)
                # Rank inside the same transaction as the write: a process that
                # dies between them would leave a new work at rank 5, and the
                # resync would see it as unchanged and never rank it.
                ranked += _rank_works(connection, [str(values[0]) for values in write])
            connection.commit()
            pending.clear()

        for row in works:
            values = _work_values(row)
            if values is None:
                continue
            seen += 1
            openalex_id = str(values[0])
            previous = pending.get(openalex_id)
            if previous is not None:
                duplicate += 1
                if _compare_updates(str(values[-1] or ""), str(previous[0][-1] or "")) <= 0:
                    continue
            pending[openalex_id] = (values, row)
            if len(pending) >= batch:
                flush()
        flush()
    connection.close()
    return SyncReport(
        source="openalex",
        seen=seen,
        added=added,
        updated=updated,
        unchanged=unchanged,
        stale=stale,
        duplicate=duplicate,
        ranked=ranked,
        truncated=truncated,
    )


def sync_openalex(path: Path, pool_path: Path, *, limit: int | None = None) -> SyncReport:
    """Sync the catalogue from an OpenAlex JSONL snapshot on disk."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")

    def bounded() -> Iterator[dict[str, Any]]:
        for index, row in enumerate(iter_openalex(path)):
            if limit is not None and index >= limit:
                return
            yield row

    return sync_works(pool_path, bounded(), truncated=limit is not None)


def sync_openalex_lines(
    lines: Iterable[str], pool_path: Path, *, limit: int | None = None
) -> SyncReport:
    """Sync the catalogue from JSONL lines (a file or stdin) without buffering."""
    if limit is not None and limit < 1:
        raise ValueError("limit must be at least 1")

    def rows() -> Iterator[dict[str, Any]]:
        # Same budget as sync_openalex: works, not raw lines.
        kept = 0
        for line in lines:
            if limit is not None and kept >= limit:
                return
            text = line.strip()
            if not text:
                continue
            try:
                work = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(work, Mapping):
                projected = openalex_row(work)
                if projected is not None:
                    kept += 1
                    yield projected

    return sync_works(pool_path, rows(), truncated=limit is not None)
