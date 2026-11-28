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

from lise.models import normalize_identifier

__all__ = [
    "POOL_SCHEMA_VERSION",
    "SCHEMA",
    "Pool",
    "PoolError",
    "init_pool",
    "normalise_issn",
    "quartiles",
]

POOL_SCHEMA_VERSION = 3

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
    -- The primary OpenAlex topic id, kept next to its display name so the
    -- taxonomy can be joined without a second lookup per row.
    topic_id TEXT,
    is_oa INTEGER,
    license TEXT,
    is_retracted INTEGER NOT NULL DEFAULT 0,
    cited_by_count INTEGER NOT NULL DEFAULT 0,
    has_full_text INTEGER NOT NULL DEFAULT 0,
    -- Denormalised at build time: the join-and-CASE ordering forced a filesort
    -- over the whole match set (170 ms on 500k works), the rank makes it an
    -- index scan.
    best_quartile_rank INTEGER NOT NULL DEFAULT 5,
    max_sjr REAL,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS works_year ON works(year);
CREATE INDEX IF NOT EXISTS works_domain ON works(domain, field, year);
CREATE INDEX IF NOT EXISTS works_doi ON works(doi);
CREATE INDEX IF NOT EXISTS works_pmcid ON works(pmcid);
CREATE INDEX IF NOT EXISTS works_issn ON works(issn_l, year);
CREATE INDEX IF NOT EXISTS works_ft ON works(has_full_text, year);
CREATE INDEX IF NOT EXISTS works_rank ON works(best_quartile_rank, cited_by_count DESC);
CREATE INDEX IF NOT EXISTS works_domain_rank
    ON works(domain, best_quartile_rank, cited_by_count DESC);
CREATE INDEX IF NOT EXISTS works_field_rank
    ON works(field, best_quartile_rank, cited_by_count DESC);
CREATE INDEX IF NOT EXISTS works_topic_rank
    ON works(topic_id, best_quartile_rank, cited_by_count DESC);
-- The OpenAlex topic vocabulary: 4516 rows, a few megabytes. A work carries up
-- to three topics, and one column held only the first, so a second topic was
-- unsearchable.
CREATE TABLE IF NOT EXISTS topics (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '',
    subfield_id TEXT,
    subfield TEXT,
    field_id TEXT,
    field TEXT,
    domain_id TEXT,
    domain TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS topics_fts USING fts5(
    display_name,
    description,
    keywords,
    content='topics',
    content_rowid='rowid',
    tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS topics_ai AFTER INSERT ON topics BEGIN
    INSERT INTO topics_fts(rowid, display_name, description, keywords)
    VALUES (new.rowid, new.display_name, new.description, new.keywords);
END;
CREATE TRIGGER IF NOT EXISTS topics_ad AFTER DELETE ON topics BEGIN
    INSERT INTO topics_fts(topics_fts, rowid, display_name, description, keywords)
    VALUES ('delete', old.rowid, old.display_name, old.description, old.keywords);
END;
CREATE TRIGGER IF NOT EXISTS topics_au AFTER UPDATE ON topics BEGIN
    INSERT INTO topics_fts(topics_fts, rowid, display_name, description, keywords)
    VALUES ('delete', old.rowid, old.display_name, old.description, old.keywords);
    INSERT INTO topics_fts(rowid, display_name, description, keywords)
    VALUES (new.rowid, new.display_name, new.description, new.keywords);
END;
CREATE TABLE IF NOT EXISTS work_topics (
    work_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    score REAL,
    PRIMARY KEY (work_id, topic_id)
);
CREATE INDEX IF NOT EXISTS work_topics_topic ON work_topics(topic_id, work_id);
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
    source TEXT,
    -- Which version of the article the inventory listed (PMC123.2). The bridge
    -- used to strip it and then guess .1 when fetching from the bucket.
    pmc_version TEXT
);
"""

#: Below this many candidate works a topic query is answered by fetching the
#: candidates and sorting them (0.9 ms per 1000); above it, scanning the ranked
#: index and probing the link table is cheaper. Measured on 200k works / 600k
#: links: 2000 works 3.1 ms vs 5.3 ms, 5012 works 6.0 ms vs 3.9 ms.
_TOPIC_CANDIDATE_LIMIT = 3_000

#: Words of a free-text topic query, in any script; FTS5 needs explicit tokens.
_TOPIC_TOKENS = re.compile(r"[^\W_]+", re.UNICODE)
_TOPIC_ID = re.compile(r"T\d+")

#: A query longer than this is not a topic; the first words are the topic.
_MAX_TOPIC_TOKENS = 12
#: Short words make a prefix search return noise ("or" -> anything starting "or").
_PREFIX_MIN_CHARS = 3

#: SQLite's default parameter ceiling is 999; a plan may name more PMCIDs.
_PARAM_LIMIT = 500

#: Words that carry no topic. The vocabulary is English, so its function words
#: are exactly the tokens that turn "the of and" into five unrelated topics.
_TOPIC_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "for",
        "from",
        "in",
        "into",
        "is",
        "it",
        "of",
        "on",
        "or",
        "not",
        "near",
        "that",
        "the",
        "to",
        "was",
        "were",
        "with",
    }
)


def _topic_tokens(text: str) -> list[str]:
    """The searchable words of a topic query, in order.

    One-character words and bare numbers are dropped: a topic name never
    consists of them, and left in they turn a garbage query ("' OR '1'='1")
    into a fuzzy match against unrelated topics.
    """
    found = _TOPIC_TOKENS.findall(text.lower())
    useful = [
        token
        for token in found
        if len(token) >= 2 and not token.isdigit() and token not in _TOPIC_STOPWORDS
    ]
    return useful[:_MAX_TOPIC_TOKENS]


_ISSN = re.compile(r"^(\d{4})-?(\d{3}[\dX])$")
_QUARTILES = ("Q1", "Q2", "Q3", "Q4")
_QUARTILE_RANK = {name: index + 1 for index, name in enumerate(_QUARTILES)}
_RANK_QUARTILE = {rank: name for name, rank in _QUARTILE_RANK.items()}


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
    """Create the catalogue schema, refusing a catalogue of another version."""
    if path.exists():
        with sqlite3.connect(path) as connection:
            try:
                row = connection.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()
            except sqlite3.DatabaseError:
                row = None
        if row is not None and row[0] != str(POOL_SCHEMA_VERSION):
            raise PoolError(
                f"pool {path} has schema {row[0]}, this build needs {POOL_SCHEMA_VERSION};"
                " rebuild the catalogue"
            )
    with sqlite3.connect(path) as connection:
        # Readers and one writer share this file: WAL lets a hydrate read while
        # pool-sync writes instead of blocking on the rollback journal.
        connection.execute("PRAGMA journal_mode=WAL")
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
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def query(
        self,
        *,
        domain: str | None = None,
        field: str | None = None,
        work_topic: str | None = None,
        topic: str | None = None,
        quartile: Sequence[str] | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        has_full_text: bool | None = None,
        license_open: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return works matching the filters, best journal quartile first.

        `work_topic` is the OpenAlex topic of a work; `topic` is kept as an
        alias so an old caller keeps working. Neither is the corpus research
        thread, which lives in `lise.topics` and never in this catalogue.
        """
        if limit < 1 or limit > 10_000:
            raise PoolError("limit must be between 1 and 10000")
        with self.connect() as connection:
            return self._query(
                connection,
                domain=domain,
                field=field,
                work_topic=work_topic,
                topic=topic,
                quartile=quartile,
                year_from=year_from,
                year_to=year_to,
                has_full_text=has_full_text,
                license_open=license_open,
                limit=limit,
                offset=offset,
            )

    def _query(
        self,
        connection: sqlite3.Connection,
        *,
        domain: str | None,
        field: str | None,
        work_topic: str | None,
        topic: str | None,
        quartile: Sequence[str] | None,
        year_from: int | None,
        year_to: int | None,
        has_full_text: bool | None,
        license_open: bool | None,
        limit: int,
        offset: int,
    ) -> list[dict[str, Any]]:
        """Build and run the filtered query on an open connection."""
        clauses: list[str] = []
        params: list[Any] = []
        if domain:
            clauses.append("w.domain = ?")
            params.append(domain)
        if field:
            clauses.append("w.field = ?")
            params.append(field)
        sought_topic = work_topic or topic
        if sought_topic:
            clause, topic_params = self._topic_clause(connection, sought_topic)
            clauses.append(clause)
            params.extend(topic_params)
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
            clauses.append(f"w.best_quartile_rank IN ({marks})")
            params.extend(_QUARTILE_RANK[item] for item in quartile)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            "SELECT w.*, "
            "CASE w.best_quartile_rank WHEN 1 THEN 'Q1' WHEN 2 THEN 'Q2' "
            "WHEN 3 THEN 'Q3' WHEN 4 THEN 'Q4' ELSE NULL END AS quartile, "
            "w.max_sjr AS sjr "
            "FROM works w "
            f"{where} "
            "ORDER BY w.best_quartile_rank, w.cited_by_count DESC "
            "LIMIT ? OFFSET ?"
        )
        params.extend([limit, offset])
        return [dict(row) for row in connection.execute(sql, params)]

    def _topic_clause(self, connection: sqlite3.Connection, sought: str) -> tuple[str, list[Any]]:
        """How to restrict a query to a topic: vocabulary when it answers, text otherwise.

        The vocabulary turns "gene regulation" into canonical topic ids, so all
        three topics of a work become searchable instead of one column. The
        cheap plan differs by topic size: a rare topic is cheaper to fetch and
        sort (it is only a few hundred rows), a popular one is cheaper to scan
        in ranked order and probe.
        """
        ids = self.resolve_topics(sought, connection=connection)
        if ids:
            marks = ",".join("?" for _ in ids)
            # Count works, not links: a work that carries two of the resolved
            # topics would otherwise be counted twice and pick the expensive
            # plan for a small set (5.4 ms against 22 ms, same answer).
            candidates = connection.execute(
                "SELECT COUNT(*) FROM ("
                f" SELECT 1 FROM work_topics WHERE topic_id IN ({marks})"
                " GROUP BY work_id LIMIT ?)",
                [*ids, _TOPIC_CANDIDATE_LIMIT + 1],
            ).fetchone()[0]
            if candidates <= _TOPIC_CANDIDATE_LIMIT:
                marks = ",".join("?" for _ in ids)
                return (
                    f"w.openalex_id IN (SELECT wt.work_id FROM work_topics wt"
                    f" WHERE wt.topic_id IN ({marks}))",
                    list(ids),
                )
            marks = ",".join("?" for _ in ids)
            return (
                "EXISTS (SELECT 1 FROM work_topics wt"
                " WHERE wt.work_id = w.openalex_id"
                f" AND wt.topic_id IN ({marks}))",
                list(ids),
            )
        return "w.topic LIKE ?", [f"%{sought}%"]

    def resolve_topics(
        self,
        text: str,
        *,
        limit: int = 5,
        connection: sqlite3.Connection | None = None,
    ) -> list[str]:
        """Turn a free-text research topic into canonical OpenAlex topic ids.

        A topic id is accepted as is. Free text is tokenised into an AND query
        first, then into a prefix OR query: "CRISPR screens" must still find
        "CRISPR", and a miss returns no ids instead of guessing.
        """
        cleaned = text.strip()
        if not cleaned:
            return []
        if connection is None:
            with self.connect() as owned:
                return self.resolve_topics(cleaned, limit=limit, connection=owned)
        if (
            _TOPIC_ID.fullmatch(cleaned)
            and connection.execute("SELECT 1 FROM topics WHERE id = ?", (cleaned,)).fetchone()
        ):
            return [cleaned]
        tokens = _topic_tokens(cleaned)
        if not tokens:
            return []
        quoted = [f'"{token}"' for token in tokens]
        prefixes = [f'"{token}"*' for token in tokens if len(token) >= _PREFIX_MIN_CHARS]
        expressions = [" ".join(quoted)]
        if prefixes:
            expressions.append(" OR ".join(prefixes))
        for expression in expressions:
            rows = connection.execute(
                "SELECT t.id FROM topics_fts"
                " JOIN topics t ON t.rowid = topics_fts.rowid"
                " WHERE topics_fts MATCH ?"
                " ORDER BY bm25(topics_fts, 10.0, 1.0, 4.0) LIMIT ?",
                (expression, limit),
            ).fetchall()
            ids = [str(row[0]) for row in rows]
            if ids:
                return ids
        return []

    def topics_count(self) -> int:
        """How many vocabulary rows the catalogue carries; 0 means no taxonomy."""
        with self.connect() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM topics").fetchone()[0])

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

    def pmc_versions(self, pmcids: Sequence[str]) -> dict[str, str]:
        """The PMC object version recorded for each PMCID the catalogue knows.

        The bridge asks the bucket for one exact object (`PMC123.2`) instead of
        guessing `.1`, so the version belongs to the answer. A PMCID the
        catalogue knows without a recorded version is absent from the mapping,
        not mapped to an invented one.
        """
        # An ordered set, not a list: a 10k-row plan must not pay a quadratic
        # membership check over every PMCID it has already seen.
        wanted: dict[str, None] = {}
        for value in pmcids:
            normalised = normalize_identifier("pmcid", value) if value else None
            if normalised:
                wanted[normalised] = None
        found: dict[str, str] = {}
        with self.connect() as connection:
            for start in range(0, len(wanted), _PARAM_LIMIT):
                chunk = list(wanted)[start : start + _PARAM_LIMIT]
                marks = ",".join("?" for _ in chunk)
                rows = connection.execute(
                    "SELECT pmcid, pmc_version FROM fulltext"
                    " WHERE pmc_version IS NOT NULL AND pmc_version <> ''"
                    f" AND pmcid IN ({marks})",
                    chunk,
                ).fetchall()
                for pmcid, version in rows:
                    found[str(pmcid)] = str(version)
        return found

    def stats(self) -> dict[str, int]:
        with self.connect() as connection:
            return {
                "works": connection.execute("SELECT COUNT(*) FROM works").fetchone()[0],
                "with_full_text": connection.execute(
                    "SELECT COUNT(*) FROM works WHERE has_full_text = 1"
                ).fetchone()[0],
                "journals": connection.execute("SELECT COUNT(*) FROM journals").fetchone()[0],
                "fulltext": connection.execute("SELECT COUNT(*) FROM fulltext").fetchone()[0],
                "topics": connection.execute("SELECT COUNT(*) FROM topics").fetchone()[0],
                "work_topics": connection.execute("SELECT COUNT(*) FROM work_topics").fetchone()[0],
            }
