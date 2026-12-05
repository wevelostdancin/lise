"""The lake: one local SQLite catalogue of works, citations and vectors.

Nothing here reaches the network: the store is built from snapshots a caller
already owns, and every query answers from the file. BM25 is SQLite's FTS5;
the dense index is a sign-quantized binary vector per work, so a search costs
a few XOR/bit_count operations rather than a linear algebra dependency.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lise.models import ValidationError

__all__ = ["SCHEMA_VERSION", "LakeStore", "WorkVector", "quantize"]

SCHEMA_VERSION = 1

_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_CHUNK = 500

_SCHEMA: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS lake_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS works (
  work_id TEXT PRIMARY KEY,
  doi TEXT NOT NULL DEFAULT '',
  pmid TEXT NOT NULL DEFAULT '',
  pmcid TEXT NOT NULL DEFAULT '',
  arxiv_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  abstract TEXT NOT NULL DEFAULT '',
  year INTEGER,
  published_day TEXT NOT NULL DEFAULT '',
  is_oa INTEGER NOT NULL DEFAULT 0,
  license TEXT NOT NULL DEFAULT '',
  is_retracted INTEGER NOT NULL DEFAULT 0,
  best_quartile_rank TEXT NOT NULL DEFAULT '',
  cited_by_count INTEGER NOT NULL DEFAULT 0,
  oa_body_uri TEXT NOT NULL DEFAULT ''
)""",
    "CREATE INDEX IF NOT EXISTS idx_works_year ON works (year)",
    "CREATE INDEX IF NOT EXISTS idx_works_doi ON works (doi) WHERE doi != ''",
    "CREATE INDEX IF NOT EXISTS idx_works_pmid ON works (pmid) WHERE pmid != ''",
    """CREATE VIRTUAL TABLE IF NOT EXISTS works_fts USING fts5(
  title,
  abstract,
  content='works',
  content_rowid='rowid',
  tokenize="porter unicode61 remove_diacritics 2"
)""",
    """CREATE TRIGGER IF NOT EXISTS works_fts_ai AFTER INSERT ON works BEGIN
  INSERT INTO works_fts(rowid, title, abstract) VALUES (new.rowid, new.title, new.abstract);
END""",
    """CREATE TRIGGER IF NOT EXISTS works_fts_ad AFTER DELETE ON works BEGIN
  INSERT INTO works_fts(works_fts, rowid, title, abstract)
  VALUES ('delete', old.rowid, old.title, old.abstract);
END""",
    """CREATE TRIGGER IF NOT EXISTS works_fts_au AFTER UPDATE ON works BEGIN
  INSERT INTO works_fts(works_fts, rowid, title, abstract)
  VALUES ('delete', old.rowid, old.title, old.abstract);
  INSERT INTO works_fts(rowid, title, abstract) VALUES (new.rowid, new.title, new.abstract);
END""",
    """CREATE TABLE IF NOT EXISTS citations (
  citing_id TEXT NOT NULL,
  cited_id TEXT NOT NULL,
  PRIMARY KEY (citing_id, cited_id)
) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS idx_citations_cited ON citations (cited_id, citing_id)",
    """CREATE TABLE IF NOT EXISTS pending_citations (
  citing_id TEXT NOT NULL,
  cited_id TEXT NOT NULL,
  PRIMARY KEY (citing_id, cited_id)
) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS work_aliases (
  alias TEXT PRIMARY KEY,
  work_id TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS work_vectors (
  work_id TEXT PRIMARY KEY,
  dims INTEGER NOT NULL CHECK (dims > 0),
  bits BLOB NOT NULL
)""",
)


@dataclass(frozen=True)
class WorkVector:
    """One sign-quantized embedding: a work id, its dimension and the bits."""

    work_id: str
    dims: int
    bits: int


def quantize(values: Sequence[float]) -> int:
    """Sign-quantize a dense vector: bit i is set when value i is positive."""
    bits = 0
    for index, value in enumerate(values):
        if value > 0:
            bits |= 1 << index
    return bits


def _pack(bits: int, dims: int) -> bytes:
    return bits.to_bytes((dims + 7) // 8, "little")


def _unpack(raw: bytes, dims: int) -> int:
    return int.from_bytes(raw[: (dims + 7) // 8], "little")


class LakeStore:
    """A local literature catalogue: write snapshots in, read ranked works out."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # The swarm calls the retriever off the event loop, so one connection
        # is opened from a worker thread: SQLite serialises access itself.
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        known = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lake_meta'"
        ).fetchone()
        if known is not None:
            row = self._conn.execute(
                "SELECT value FROM lake_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is not None and int(row["value"]) != SCHEMA_VERSION:
                self._conn.close()
                raise ValidationError(
                    f"lake schema version {row['value']} is not {SCHEMA_VERSION}; rebuild the lake"
                )
        with self._conn:
            for statement in _SCHEMA:
                self._conn.execute(statement)
            self._conn.execute(
                "INSERT OR REPLACE INTO lake_meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
        self._vector_cache: dict[str, WorkVector] | None = None
        self._dense_cache: dict[int, list[tuple[int, str]]] = {}

    # -- lifecycle --------------------------------------------------------

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> LakeStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- writes -----------------------------------------------------------

    def upsert_works(self, rows: Iterable[Mapping[str, Any]]) -> int:
        """Insert or merge works; an empty field never erases a stored value."""
        written = 0
        with self._conn:
            for row in rows:
                work_id = str(row.get("work_id") or "").strip()
                if not work_id:
                    raise ValidationError("a work needs a work_id")
                values: list[Any] = [
                    work_id,
                    str(row.get("doi") or ""),
                    str(row.get("pmid") or ""),
                    str(row.get("pmcid") or ""),
                    str(row.get("arxiv_id") or ""),
                    str(row.get("title") or ""),
                    str(row.get("abstract") or ""),
                    None if row.get("year") is None else int(row["year"]),
                    str(row.get("published_day") or ""),
                    1 if row.get("is_oa") else 0,
                    str(row.get("license") or ""),
                    1 if row.get("is_retracted") else 0,
                    str(row.get("best_quartile_rank") or ""),
                    int(row.get("cited_by_count") or 0),
                    str(row.get("oa_body_uri") or ""),
                ]
                self._conn.execute(_UPSERT_WORK, values)
                written += 1
        return written

    def add_alias(self, alias: str, work_id: str) -> None:
        """Remember that an external id names an existing work after a merge."""
        clean_alias = str(alias).strip()
        if not clean_alias:
            raise ValidationError("an alias must be non-empty")
        known = self._conn.execute(
            "SELECT 1 FROM works WHERE work_id = ?", (str(work_id),)
        ).fetchone()
        if known is None:
            raise ValidationError(f"alias names an unknown work: {work_id}")
        current = self._conn.execute(
            "SELECT work_id FROM work_aliases WHERE alias = ?", (clean_alias,)
        ).fetchone()
        if current is not None:
            if str(current["work_id"]) == str(work_id):
                return
            raise ValidationError(f"alias {clean_alias!r} already names {current['work_id']}")
        with self._conn:
            self._conn.execute(
                "INSERT INTO work_aliases (alias, work_id) VALUES (?, ?)",
                (clean_alias, str(work_id)),
            )

    def buffer_citations(self, pairs: Iterable[tuple[str, str]]) -> int:
        """Stage edges on disk so a huge snapshot never accumulates in RAM."""
        cleaned = [(str(src), str(dst)) for src, dst in pairs]
        if not cleaned:
            return 0
        with self._conn:
            for citing, cited in cleaned:
                self._conn.execute(
                    "INSERT OR IGNORE INTO pending_citations (citing_id, cited_id) VALUES (?, ?)",
                    (citing, cited),
                )
        return len(cleaned)

    def resolve_buffered_citations(self) -> tuple[int, int]:
        """Turn staged edges into citations; return (inserted, unresolved)."""
        with self._conn:
            unresolved = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM pending_citations AS p"
                    " LEFT JOIN work_aliases AS a ON a.alias = p.cited_id"
                    " WHERE NOT (p.cited_id IN (SELECT work_id FROM works)"
                    "            OR a.work_id IS NOT NULL)"
                ).fetchone()[0]
            )
            before = int(self._conn.execute("SELECT COUNT(*) FROM citations").fetchone()[0])
            self._conn.execute(
                "INSERT OR IGNORE INTO citations (citing_id, cited_id)"
                " SELECT p.citing_id, COALESCE(a.work_id, p.cited_id)"
                " FROM pending_citations AS p"
                " LEFT JOIN work_aliases AS a ON a.alias = p.cited_id"
                " WHERE p.citing_id != COALESCE(a.work_id, p.cited_id)"
                " AND (p.cited_id IN (SELECT work_id FROM works) OR a.work_id IS NOT NULL)"
            )
            after = int(self._conn.execute("SELECT COUNT(*) FROM citations").fetchone()[0])
            self._conn.execute("DELETE FROM pending_citations")
        return after - before, unresolved

    def resolve_alias(self, alias: str) -> str | None:
        """Return the work an external id was merged into, or None."""
        row = self._conn.execute(
            "SELECT work_id FROM work_aliases WHERE alias = ?", (str(alias),)
        ).fetchone()
        return None if row is None else str(row["work_id"])

    def add_citations(self, pairs: Iterable[tuple[str, str]]) -> int:
        """Record citing -> cited edges, refusing edges with unknown endpoints.

        Every endpoint is validated first, including a self-edge: a typo must
        be refused, not silently dropped as "a work citing itself".
        """
        cleaned = [(str(src), str(dst)) for src, dst in pairs]
        if not cleaned:
            return 0
        known: set[str] = set()
        endpoints = {value for pair in cleaned for value in pair}
        for start in range(0, len(endpoints), _CHUNK):
            chunk = sorted(endpoints)[start : start + _CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            found = self._conn.execute(
                f"SELECT work_id FROM works WHERE work_id IN ({placeholders})", chunk
            ).fetchall()
            known.update(str(row["work_id"]) for row in found)
        missing = sorted(endpoints - known)
        if missing:
            raise ValidationError(f"citation names an unknown work: {missing[0]}")
        inserted = 0
        with self._conn:
            for src, dst in cleaned:
                if src == dst:
                    continue
                cursor = self._conn.execute(
                    "INSERT OR IGNORE INTO citations (citing_id, cited_id) VALUES (?, ?)",
                    (src, dst),
                )
                inserted += cursor.rowcount
        return inserted

    def upsert_vectors(self, rows: Iterable[tuple[str, Sequence[float]]]) -> int:
        """Store sign-quantized vectors; a work keeps one vector, last write wins."""
        written = 0
        with self._conn:
            for work_id, values in rows:
                vector = list(values)
                if not vector:
                    raise ValidationError(f"work {work_id} has an empty embedding")
                known = self._conn.execute(
                    "SELECT 1 FROM works WHERE work_id = ?", (str(work_id),)
                ).fetchone()
                if known is None:
                    raise ValidationError(f"vector names an unknown work: {work_id}")
                self._conn.execute(
                    "INSERT INTO work_vectors (work_id, dims, bits) VALUES (?, ?, ?)"
                    " ON CONFLICT(work_id) DO UPDATE SET dims = excluded.dims,"
                    " bits = excluded.bits",
                    (str(work_id), len(vector), _pack(quantize(vector), len(vector))),
                )
                written += 1
        self._vector_cache = None
        self._dense_cache.clear()
        return written

    # -- reads ------------------------------------------------------------

    def search_lexical(
        self,
        query: str,
        *,
        limit: int = 50,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[tuple[str, float]]:
        """BM25 over title+abstract; every query token must match."""
        terms = _TOKEN.findall(query)
        if not terms:
            raise ValidationError(f"query {query!r} has no searchable term")
        return self.search_terms(
            terms, require_all=True, limit=limit, year_from=year_from, year_to=year_to
        )

    def search_terms(
        self,
        terms: Sequence[str],
        *,
        require_all: bool = True,
        limit: int = 50,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[tuple[str, float]]:
        """BM25 over an explicit term list, so a caller can OR-expand synonyms."""
        cleaned: list[str] = []
        for term in terms:
            cleaned.extend(_TOKEN.findall(str(term)))
        if not cleaned:
            raise ValidationError("search needs at least one term")
        if limit <= 0:
            raise ValidationError("limit must be positive")
        joiner = " AND " if require_all else " OR "
        expression = joiner.join(f'"{term}"' for term in cleaned)
        sql = (
            "SELECT w.work_id AS work_id, bm25(works_fts) AS rank"
            " FROM works_fts JOIN works AS w ON w.rowid = works_fts.rowid"
            " WHERE works_fts MATCH ?"
        )
        params: list[Any] = [expression]
        if year_from is not None:
            sql += " AND w.year IS NOT NULL AND w.year >= ?"
            params.append(int(year_from))
        if year_to is not None:
            sql += " AND w.year IS NOT NULL AND w.year <= ?"
            params.append(int(year_to))
        sql += " ORDER BY rank, w.work_id LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [(str(row["work_id"]), -float(row["rank"])) for row in rows]

    def ancestors_of(self, work_ids: Sequence[str], *, limit: int = 100) -> list[tuple[str, int]]:
        """Works the seeds cite, most frequently co-cited first."""
        return self._neighbours(work_ids, column="cited_id", of="citing_id", limit=limit)

    def descendants_of(self, work_ids: Sequence[str], *, limit: int = 100) -> list[tuple[str, int]]:
        """Works that cite the seeds, most frequently first."""
        return self._neighbours(work_ids, column="citing_id", of="cited_id", limit=limit)

    def _neighbours(
        self, work_ids: Sequence[str], *, column: str, of: str, limit: int
    ) -> list[tuple[str, int]]:
        ids = list(dict.fromkeys(str(value) for value in work_ids))
        if not ids or limit <= 0:
            return []
        counts: dict[str, int] = {}
        for start in range(0, len(ids), _CHUNK):
            chunk = ids[start : start + _CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT {column} AS neighbour, COUNT(*) AS n FROM citations"
                f" WHERE {of} IN ({placeholders}) GROUP BY {column}",
                chunk,
            ).fetchall()
            for row in rows:
                key = str(row["neighbour"])
                counts[key] = counts.get(key, 0) + int(row["n"])
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:limit]

    def find_work_id(
        self,
        *,
        doi: str | None = None,
        pmid: str | None = None,
        pmcid: str | None = None,
        arxiv_id: str | None = None,
    ) -> str | None:
        """Resolve a work already stored under any of these identifiers."""
        for column, value in (
            ("doi", doi),
            ("pmid", pmid),
            ("pmcid", pmcid),
            ("arxiv_id", arxiv_id),
        ):
            if not value:
                continue
            row = self._conn.execute(
                f"SELECT work_id FROM works WHERE {column} = ? ORDER BY work_id LIMIT 1", (value,)
            ).fetchone()
            if row is not None:
                return str(row["work_id"])
        return None

    def get_many(self, work_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Full rows for the requested ids; unknown ids are absent."""
        ids = list(dict.fromkeys(str(value) for value in work_ids))
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(ids), _CHUNK):
            chunk = ids[start : start + _CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT * FROM works WHERE work_id IN ({placeholders})", chunk
            ).fetchall()
            for row in rows:
                found[str(row["work_id"])] = dict(row)
        return found

    def vectors(self) -> dict[str, WorkVector]:
        """The whole binary index, cached: a search must not refetch 100k rows."""
        if self._vector_cache is None:
            self._vector_cache = {
                str(row["work_id"]): WorkVector(
                    work_id=str(row["work_id"]),
                    dims=int(row["dims"]),
                    bits=_unpack(row["bits"], int(row["dims"])),
                )
                for row in self._conn.execute(
                    "SELECT work_id, dims, bits FROM work_vectors"
                ).fetchall()
            }
        return self._vector_cache

    def dense_items(self, dims: int) -> list[tuple[int, str]]:
        """(bits, work_id) pairs for one dimension, cached for a search loop."""
        if dims not in self._dense_cache:
            rows = self._conn.execute(
                "SELECT work_id, bits FROM work_vectors WHERE dims = ?", (dims,)
            ).fetchall()
            self._dense_cache[dims] = [
                (_unpack(row["bits"], dims), str(row["work_id"])) for row in rows
            ]
        return self._dense_cache[dims]

    def counts(self) -> dict[str, int]:
        """Row counts for the three tables a caller monitors."""
        works = self._conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]
        citations = self._conn.execute("SELECT COUNT(*) FROM citations").fetchone()[0]
        vectors = self._conn.execute("SELECT COUNT(*) FROM work_vectors").fetchone()[0]
        return {"works": int(works), "citations": int(citations), "vectors": int(vectors)}


_UPSERT_WORK = """INSERT INTO works (
  work_id, doi, pmid, pmcid, arxiv_id, title, abstract, year, published_day,
  is_oa, license, is_retracted, best_quartile_rank, cited_by_count, oa_body_uri
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(work_id) DO UPDATE SET
  doi = COALESCE(NULLIF(excluded.doi, ''), works.doi),
  pmid = COALESCE(NULLIF(excluded.pmid, ''), works.pmid),
  pmcid = COALESCE(NULLIF(excluded.pmcid, ''), works.pmcid),
  arxiv_id = COALESCE(NULLIF(excluded.arxiv_id, ''), works.arxiv_id),
  title = COALESCE(NULLIF(excluded.title, ''), works.title),
  abstract = COALESCE(NULLIF(excluded.abstract, ''), works.abstract),
  year = COALESCE(excluded.year, works.year),
  published_day = COALESCE(NULLIF(excluded.published_day, ''), works.published_day),
  is_oa = MAX(excluded.is_oa, works.is_oa),
  license = COALESCE(NULLIF(excluded.license, ''), works.license),
  is_retracted = MAX(excluded.is_retracted, works.is_retracted),
  best_quartile_rank = COALESCE(NULLIF(excluded.best_quartile_rank, ''), works.best_quartile_rank),
  cited_by_count = MAX(excluded.cited_by_count, works.cited_by_count),
  oa_body_uri = COALESCE(NULLIF(excluded.oa_body_uri, ''), works.oa_body_uri)
"""
