"""Typed corpus storage over the durable kernel connection.

Entities are small canonical JSON payloads; links record how evidence bears on
a hypothesis. This module owns every SQL statement about corpus rows: the
service, the topic layer and the CLI call methods, never a connection.

Identity is enforced here as well as in the models: a paper is found by its
canonical identifier, a claim by its citation token, so five agents that read
the same paper end up with one node instead of five islands.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, Protocol
from uuid import uuid4

from lise.kernel import DuplicateKeyError, LiseStore
from lise.lexicon import query_extras
from lise.matching import CorpusNames
from lise.models import (
    CorpusEntity,
    EntityKind,
    Feedback,
    ValidationError,
    canonical_entity_names,
    canonical_identifiers,
    canonical_payload,
    identity_key,
    published_day,
)

__all__ = [
    "BlockHit",
    "CorpusStore",
    "CoverageRecord",
    "Link",
    "SearchHit",
    "SearchPage",
    "SqliteCorpusStore",
]

_COLUMNS = "e.id, e.kind, e.topic_id, e.session_id, e.created_at, e.payload"

#: SQLite builds differ on the parameter limit; batches stay well under it.
_GET_MANY_CHUNK = 500
_TOKEN = re.compile(r"\w+")

#: The one ranked entry point: the FTS table and its bm25 weights per kind.
_SEARCH_KINDS = {
    "claim": ("corpus_claims_fts", "bm25(corpus_claims_fts)"),
    "paper": ("corpus_papers_fts", "bm25(corpus_papers_fts, 4.0, 1.0)"),
}
_CURSOR_VERSION = 1
_CURSOR_MAX_CHARS = 512
_CURSOR_FIELDS = frozenset({"v", "t", "s", "i", "k", "q", "d", "w"})
_WRITE_EPOCH_KEY = "corpus_write_epoch"

#: A topic owns the entities tagged with it and the entities of the sessions
#: bound to it. Every reader must use this fragment, or counters and listings
#: disagree about what the topic contains.
_TOPIC_SCOPE = (
    "(e.topic_id = ? OR e.session_id IN ("
    " SELECT f.session_id FROM session_facts AS f"
    " WHERE f.kind = 'topic_id'"
    " AND f.revision = (SELECT MAX(g.revision) FROM session_facts AS g"
    "                   WHERE g.session_id = f.session_id AND g.kind = f.kind)"
    " AND json_extract(f.payload, '$.topic_id') = ?))"
)

#: Claims and methods are append-only: a quote that could be rewritten in place
#: would carry a fresh citation token over different text.
_IMMUTABLE_KINDS = frozenset({"claim", "method"})

#: One query for every topic and its per-kind counts, so listing topics does
#: not issue a query per topic on a corpus with hundreds of research threads.
_TOPIC_SUMMARIES = (
    "WITH latest AS ("
    " SELECT f.session_id AS session_id,"
    " json_extract(f.payload, '$.topic_id') AS topic_id"
    " FROM session_facts AS f"
    " WHERE f.kind = 'topic_id'"
    " AND f.revision = (SELECT MAX(g.revision) FROM session_facts AS g"
    "                   WHERE g.session_id = f.session_id AND g.kind = f.kind)),"
    # Count inside each branch instead of materialising one row per member.
    # The branches are disjoint by construction (the second skips an entity
    # tagged with the topic its session already points at), so UNION ALL of
    # counts is exact; the old shape materialised every membership row and
    # then grouped it again, which cost ~176 ms at 50k papers / 200 topics.
    " counts AS ("
    " SELECT topic_id, kind, SUM(n) AS n FROM ("
    "  SELECT e.topic_id AS topic_id, e.kind AS kind, COUNT(*) AS n"
    "  FROM corpus_entities AS e WHERE e.topic_id IS NOT NULL"
    "  GROUP BY e.topic_id, e.kind"
    "  UNION ALL"
    "  SELECT l.topic_id, e.kind, COUNT(*)"
    "  FROM corpus_entities AS e JOIN latest AS l ON l.session_id = e.session_id"
    "  WHERE l.topic_id IS NOT NULL"
    "  AND (e.topic_id IS NULL OR e.topic_id != l.topic_id)"
    "  GROUP BY l.topic_id, e.kind)"
    " GROUP BY topic_id, kind)"
    " SELECT t.id AS id, t.title AS title, t.question AS question,"
    " t.created_at AS created_at, c.kind AS kind, c.n AS n"
    " FROM corpus_topics AS t"
    " LEFT JOIN counts AS c ON c.topic_id = t.id"
    " ORDER BY t.created_at, t.id"
)


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def _published_at_value(body: Mapping[str, Any]) -> str | None:
    """The ISO date a payload carries, or None when the value is not one."""
    return published_day(body)


def _day(value: str | None, field: str) -> str | None:
    """Validate one day bound; None means unknown or open."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) != 10:
        raise ValidationError(f"{field} must be an ISO date (YYYY-MM-DD): {value!r}")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{field} must be an ISO date (YYYY-MM-DD): {value!r}") from None
    return value


def _read_write_epoch(conn: sqlite3.Connection) -> int:
    """Corpus write epoch: 0 until the first write inserts the lazy row."""
    row = conn.execute(
        "SELECT value FROM corpus_meta WHERE key = ?", (_WRITE_EPOCH_KEY,)
    ).fetchone()
    return int(row["value"]) if row is not None else 0


def _bump_write_epoch(conn: sqlite3.Connection) -> None:
    """Advance the epoch in the caller's write transaction, no migration."""
    conn.execute(
        "INSERT INTO corpus_meta (key, value) VALUES (?, 1)"
        " ON CONFLICT(key) DO UPDATE SET value = value + 1",
        (_WRITE_EPOCH_KEY,),
    )


def _cursor_json(payload: Mapping[str, Any]) -> bytes:
    """Canonical bytes for a cursor: sorted keys, no spaces, exact floats."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def _encode_cursor(query: str, kind: str, tier: int, score: float, last_id: str, epoch: int) -> str:
    """Opaque base64url page key, bound to the query, kind and write epoch."""
    payload: dict[str, Any] = {
        "v": _CURSOR_VERSION,
        "t": tier,
        "s": score,
        "i": last_id,
        "k": kind,
        "q": hashlib.sha256(query.encode("utf-8")).hexdigest(),
        "w": epoch,
    }
    payload["d"] = hashlib.sha256(_cursor_json(payload)).hexdigest()[:32]
    raw = _cursor_json(payload)
    cursor = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    if len(cursor) > _CURSOR_MAX_CHARS:
        raise ValidationError("invalid search cursor: too long")
    return cursor


def _decode_cursor(cursor: str, query: str, kind: str, epoch: int) -> tuple[int, float, str]:
    """Validate a cursor against the exact query, kind and corpus epoch."""
    if not isinstance(cursor, str) or not cursor or len(cursor) > _CURSOR_MAX_CHARS:
        raise ValidationError("invalid search cursor")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != cursor:
            raise ValueError("non-canonical cursor")
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error) as exc:
        raise ValidationError("invalid search cursor") from exc
    if not isinstance(payload, dict) or set(payload) != _CURSOR_FIELDS:
        raise ValidationError("invalid search cursor")
    expected = hashlib.sha256(query.encode("utf-8")).hexdigest()
    tier, score, last_id = payload["t"], payload["s"], payload["i"]
    written = payload["w"]
    valid = (
        payload["v"] == _CURSOR_VERSION
        and payload["k"] == kind
        and payload["q"] == expected
        and isinstance(written, int)
        and not isinstance(written, bool)
        and written >= 0
        and written == epoch
        and isinstance(tier, int)
        and not isinstance(tier, bool)
        and tier in (0, 1)
        and isinstance(score, (int, float))
        and not isinstance(score, bool)
        and math.isfinite(score)
        and isinstance(last_id, str)
        and bool(last_id)
        and isinstance(payload["d"], str)
    )
    if not valid:
        raise ValidationError("invalid search cursor: corpus changed")
    check = dict(payload)
    del check["d"]
    if hashlib.sha256(_cursor_json(check)).hexdigest()[:32] != payload["d"]:
        raise ValidationError("invalid search cursor")
    return tier, float(score), last_id


def _check_published_before(value: str | None) -> None:
    """Refuse a cutoff that is not an ISO date, instead of slicing silently."""
    if value is None:
        return
    problem = len(value) != 10
    if not problem:
        try:
            date.fromisoformat(value)
        except ValueError:
            problem = True
    if problem:
        raise ValueError(f"published_before must be an ISO date (YYYY-MM-DD): {value!r}")


def _as_entity(row: sqlite3.Row) -> CorpusEntity:
    """Turn a corpus row into its typed entity."""
    payload: dict[str, Any] = json.loads(row["payload"])
    return CorpusEntity(
        id=row["id"],
        kind=row["kind"],
        topic_id=row["topic_id"],
        session_id=row["session_id"],
        created_at=row["created_at"],
        payload=payload,
    )


_LATEST_VERSION = (
    "l.version = (SELECT MAX(v.version) FROM corpus_links AS v"
    " WHERE v.src_id = l.src_id AND v.dst_id = l.dst_id AND v.rel = l.rel)"
)


@dataclass(frozen=True)
class SearchHit:
    """One ranked result: a singular kind, a display title and a snippet."""

    id: str
    kind: str  # 'claim' or 'paper'
    title: str
    snippet: str
    score: float


@dataclass(frozen=True)
class SearchPage:
    """One keyset page; next_cursor is None when there is no extra row."""

    hits: tuple[SearchHit, ...]
    next_cursor: str | None


@dataclass(frozen=True)
class Link:
    """One version of a directed relation between two corpus entities."""

    src_id: str
    dst_id: str
    rel: str
    confidence: float
    reviewer_id: str
    created_at: str
    version: int = 1
    run_id: str | None = None
    justification: str | None = None
    source: str | None = None
    resolve_method: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    certainty: str = "high"
    certainty_reasons: str = "[]"


def _as_link(row: sqlite3.Row) -> Link:
    """Turn a link row into its typed value."""
    return Link(
        src_id=row["src_id"],
        dst_id=row["dst_id"],
        rel=row["rel"],
        confidence=row["confidence"],
        reviewer_id=row["reviewer_id"],
        created_at=row["created_at"],
        version=row["version"],
        run_id=row["run_id"],
        justification=row["justification"],
        source=row["source"],
        resolve_method=row["resolve_method"],
        valid_from=row["valid_from"],
        valid_to=row["valid_to"],
        certainty=row["certainty"],
        certainty_reasons=row["certainty_reasons"],
    )


@dataclass(frozen=True)
class CoverageRecord:
    """What one reading pass covered of one article artifact."""

    paper_id: str
    artifact_sha256: str
    pass_kind: str
    scope_key: str
    domain: str = "biomed"
    schema_sha256: str = ""
    prompt_version: str = ""
    model: str = ""
    claims_written: int = 0
    truncated: bool = False
    omitted_locators: tuple[str, ...] = ()
    run_id: str | None = None
    created_at: str = ""


@dataclass(frozen=True)
class BlockHit:
    """One addressable block matched by the block index."""

    paper_id: str
    locator: str
    kind: str
    start: int
    end: int
    snippet: str
    rank: float


def _as_feedback(row: sqlite3.Row) -> Feedback:
    """Turn one claim_feedback row into its typed record."""
    return Feedback(
        id=row["id"],
        claim_id=row["claim_id"],
        verdict=row["verdict"],
        note=row["note"],
        run_id=row["run_id"],
        created_at=row["created_at"],
    )


def _as_coverage(row: sqlite3.Row) -> CoverageRecord:
    return CoverageRecord(
        paper_id=row["paper_id"],
        artifact_sha256=row["artifact_sha256"],
        pass_kind=row["pass_kind"],
        scope_key=row["scope_key"],
        domain=row["domain"],
        schema_sha256=row["schema_sha256"],
        prompt_version=row["prompt_version"],
        model=row["model"],
        claims_written=row["claims_written"],
        truncated=bool(row["truncated"]),
        omitted_locators=tuple(json.loads(row["omitted_locators"] or "[]")),
        run_id=row["run_id"],
        created_at=row["created_at"],
    )


class CorpusStore(Protocol):
    """The corpus operations used by the rest of lise."""

    def add_entity(
        self,
        kind: EntityKind,
        payload: Mapping[str, Any],
        *,
        topic_id: str | None = None,
        session_id: str | None = None,
        dedupe_key: str | None = None,
        run_id: str | None = None,
    ) -> str: ...

    def link(
        self,
        src_id: str,
        dst_id: str,
        rel: str,
        *,
        justification: str,
        source: str,
        confidence: float = 1.0,
        reviewer_id: str = "agent",
        run_id: str | None = None,
        resolve_method: str | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        certainty: str = "high",
        certainty_reasons: str = "[]",
    ) -> None: ...

    def add_supplement(
        self,
        paper_id: str,
        *,
        filename: str,
        source_url: str,
        media_type: str = "",
        license: str = "",
        allowed_use: str = "unknown",
    ) -> None: ...

    def supplements_of(self, paper_id: str) -> list[dict[str, Any]]: ...

    def drop_discovered_supplements(self, paper_id: str, *, keep: Sequence[str]) -> int: ...

    def pending_supplements(self, *, limit: int = 100) -> list[dict[str, Any]]: ...

    def mark_supplement(
        self,
        paper_id: str,
        filename: str,
        *,
        status: str,
        artifact_sha256: str | None = None,
        bytes: int | None = None,
        retrieved_at: str | None = None,
        run_id: str | None = None,
        problem: str = "",
    ) -> None: ...

    def get(self, entity_id: str) -> CorpusEntity | None: ...

    def get_many(self, entity_ids: Sequence[str]) -> dict[str, CorpusEntity]: ...

    def update_payload(self, entity_id: str, payload: Mapping[str, Any]) -> None: ...

    def search(
        self,
        query: str,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        limit: int = 20,
        published_before: str | None = None,
    ) -> list[CorpusEntity]: ...

    def page(
        self,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        before_id: str | None = None,
        published_before: str | None = None,
    ) -> list[CorpusEntity]: ...

    def count(
        self,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        session_id: str | None = None,
        published_before: str | None = None,
    ) -> int: ...

    def overview(self) -> dict[str, Any]: ...

    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]: ...

    def by_session(self, session_id: str) -> list[CorpusEntity]: ...

    def claims_of(self, paper_id: str, *, limit: int = 200) -> list[CorpusEntity]: ...

    def find_claims(
        self, query: str, *, paper_id: str | None = None, limit: int = 10
    ) -> list[CorpusEntity]: ...

    def find_papers(self, query: str, *, limit: int = 10) -> list[CorpusEntity]: ...

    def search_page(
        self,
        query: str,
        *,
        kind: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SearchPage: ...

    def links_of(
        self, entity_id: str, *, rel: str | None = None, as_of: str | None = None
    ) -> list[Link]: ...

    def links_of_many(
        self,
        entity_ids: Sequence[str],
        *,
        rel: str | None = None,
        as_of: str | None = None,
    ) -> dict[str, list[Link]]: ...

    def record_coverage(self, entry: CoverageRecord) -> None: ...

    def coverage_of_many(
        self, paper_ids: Sequence[str], *, domain: str | None = None
    ) -> dict[str, list[CoverageRecord]]: ...

    def index_paper_blocks(
        self, paper_id: str, blocks: Sequence[tuple[str, str, int, int, str]]
    ) -> int: ...

    def search_paper_blocks(
        self,
        query: str,
        *,
        paper_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        limit: int = 50,
    ) -> list[BlockHit]: ...

    def claim_ids_for_cluster(
        self,
        *,
        domain: str = "biomed",
        outcome_class: str | None = None,
        study_type: str | None = None,
        published_before: str | None = None,
        topic_id: str | None = None,
        limit: int | None = None,
    ) -> list[str]: ...

    def entity_names_epoch(self) -> int: ...

    def names_snapshot(self) -> CorpusNames: ...

    def links_to(
        self, entity_id: str, *, rel: str | None = None, as_of: str | None = None
    ) -> list[Link]: ...

    def link_versions(self, src_id: str, dst_id: str, rel: str) -> list[Link]: ...

    def find_by_dedupe_key(self, dedupe_key: str) -> CorpusEntity | None: ...

    def index_identifiers(self, paper_id: str, identifiers: Mapping[str, str]) -> None: ...

    def identifiers_of(self, paper_id: str) -> dict[str, str]: ...

    def resolve_paper(self, identifiers: Mapping[str, str]) -> str | None: ...

    def find_entities_by_names(self, entity_type: str, names: Sequence[str]) -> dict[str, str]: ...

    def names_of_entity(self, node_id: str) -> list[str]: ...

    def all_entity_names(self) -> list[tuple[str, str, str]]: ...

    def add_hypothesis_version(
        self,
        hypothesis_id: str,
        *,
        version: int,
        status: str,
        note: str | None,
        evidence_count: int,
        actor: str,
        run_id: str | None = None,
    ) -> None: ...

    def hypothesis_versions(self, hypothesis_id: str) -> list[dict[str, Any]]: ...

    def add_feedback(
        self, claim_id: str, verdict: str, *, note: str | None = None, run_id: str | None = None
    ) -> Feedback: ...

    def feedback(
        self,
        *,
        run_id: str | None = None,
        claim_id: str | None = None,
        claim_ids: Sequence[str] | None = None,
    ) -> list[Feedback]: ...

    def add_topic(
        self,
        topic_id: str,
        *,
        title: str,
        question: str,
        created_at: str,
        domain: str = "biomed",
    ) -> None: ...

    def get_topic(self, topic_id: str) -> dict[str, Any] | None: ...

    def topic_summaries(self) -> list[dict[str, Any]]: ...


class SqliteCorpusStore:
    """Store corpus entities and their links through a LiseStore."""

    def __init__(self, store: LiseStore) -> None:
        self._store = store

    # -- entities ---------------------------------------------------------

    def add_entity(
        self,
        kind: EntityKind,
        payload: Mapping[str, Any],
        *,
        topic_id: str | None = None,
        session_id: str | None = None,
        dedupe_key: str | None = None,
        run_id: str | None = None,
    ) -> str:
        """Validate and append one entity; return its generated uuid.

        A dedupe_key makes the row unique: two agents that read the same paper
        cannot insert it twice, the second insert fails with IntegrityError.
        """
        body = canonical_payload(kind, payload)
        entity_id = uuid4().hex
        text = json.dumps(body, ensure_ascii=False, sort_keys=True)
        key = dedupe_key if dedupe_key is not None else None
        try:
            with self._store.write_transaction() as conn:
                conn.execute(
                    "INSERT INTO corpus_entities"
                    " (id, kind, topic_id, session_id, created_at, payload, dedupe_key, run_id,"
                    " published_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        entity_id,
                        kind,
                        topic_id,
                        session_id,
                        _now(),
                        text,
                        key,
                        run_id,
                        _published_at_value(body),
                    ),
                )
                if kind == "entity":
                    self._write_entity_names(
                        conn, entity_id, body["type"], canonical_entity_names(body)
                    )
                # Keyset cursors are pinned to corpus state: any insert changes
                # bm25's corpus statistics and invalidates earlier boundaries.
                _bump_write_epoch(conn)
        except sqlite3.IntegrityError as exc:
            # The store translates the driver error, so the service does not
            # have to know whether it runs on SQLite or on Postgres.
            raise DuplicateKeyError(
                f"an entity with this identity already exists: {key or kind}"
            ) from exc
        return entity_id

    # -- supplements -------------------------------------------------------
    #
    # An article may ship spreadsheets, tables and images next to its text. The
    # row records what the source promised and under which licence; the bytes are
    # fetched on request, because a supplement can be a gigabyte of microscopy.

    def add_supplement(
        self,
        paper_id: str,
        *,
        filename: str,
        source_url: str,
        media_type: str = "",
        license: str = "",
        allowed_use: str = "unknown",
    ) -> None:
        """Record a promised supplement without fetching it.

        A repeated discovery keeps what was already fetched, unless the URL
        changed: a new URL may be a new file, and the old bytes stop being proof.
        """
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO paper_supplements"
                " (paper_id, filename, source_url, media_type, license, allowed_use, status)"
                " VALUES (?, ?, ?, ?, ?, ?, 'discovered')"
                " ON CONFLICT(paper_id, filename) DO UPDATE SET"
                "   source_url = excluded.source_url,"
                "   media_type = excluded.media_type,"
                "   license = excluded.license,"
                "   allowed_use = excluded.allowed_use,"
                "   status = CASE WHEN paper_supplements.source_url = excluded.source_url"
                "     THEN paper_supplements.status ELSE 'discovered' END,"
                "   artifact_sha256 = CASE WHEN paper_supplements.source_url ="
                "     excluded.source_url THEN paper_supplements.artifact_sha256 ELSE NULL END,"
                "   bytes = CASE WHEN paper_supplements.source_url = excluded.source_url"
                "     THEN paper_supplements.bytes ELSE NULL END,"
                "   retrieved_at = CASE WHEN paper_supplements.source_url ="
                "     excluded.source_url THEN paper_supplements.retrieved_at ELSE NULL END",
                (paper_id, filename, source_url, media_type, license, allowed_use),
            )

    def supplements_of(self, paper_id: str) -> list[dict[str, Any]]:
        """Every supplement recorded for one paper, in filename order."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT paper_id, filename, source_url, media_type, license, allowed_use,"
                " status, artifact_sha256, bytes, retrieved_at, run_id, problem"
                " FROM paper_supplements WHERE paper_id = ? ORDER BY filename",
                (paper_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def drop_discovered_supplements(self, paper_id: str, *, keep: Sequence[str]) -> int:
        """Forget promises the source no longer makes; fetched bytes stay.

        A file that vanished from the metadata was never really available, so a
        row that never got its bytes is noise. A fetched row keeps its artifact:
        the bytes are here even if the source stopped listing them.
        """
        with self._store.write_transaction() as conn:
            marks = ", ".join("?" for _ in keep)
            where = f" AND filename NOT IN ({marks})" if keep else ""
            cursor = conn.execute(
                "DELETE FROM paper_supplements WHERE paper_id = ? AND status = 'discovered'"
                + where,
                (paper_id, *keep),
            )
            return int(cursor.rowcount)

    def pending_supplements(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Supplements whose bytes were never fetched, oldest paper first."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT paper_id, filename, source_url, media_type, license, allowed_use,"
                " status, artifact_sha256, bytes, retrieved_at, run_id, problem"
                " FROM paper_supplements WHERE status IN ('discovered', 'error')"
                " ORDER BY paper_id, filename LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_supplement(
        self,
        paper_id: str,
        filename: str,
        *,
        status: str,
        artifact_sha256: str | None = None,
        bytes: int | None = None,
        retrieved_at: str | None = None,
        run_id: str | None = None,
        problem: str = "",
    ) -> None:
        """Record the outcome of one supplement fetch."""
        with self._store.write_transaction() as conn:
            conn.execute(
                # A failure must not erase what an earlier success recorded.
                "UPDATE paper_supplements SET status = ?,"
                " artifact_sha256 = COALESCE(?, artifact_sha256),"
                " bytes = COALESCE(?, bytes),"
                " retrieved_at = COALESCE(?, retrieved_at),"
                " run_id = COALESCE(?, run_id), problem = ?"
                " WHERE paper_id = ? AND filename = ?",
                (
                    status,
                    artifact_sha256,
                    bytes,
                    retrieved_at,
                    run_id,
                    problem,
                    paper_id,
                    filename,
                ),
            )

    def get(self, entity_id: str) -> CorpusEntity | None:
        """Return one entity by id, or None when it is absent."""
        with self._store.locked() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE e.id = ?", (entity_id,)
            ).fetchone()
        return None if row is None else _as_entity(row)

    def update_payload(self, entity_id: str, payload: Mapping[str, Any]) -> None:
        """Validate a replacement payload against the stored entity kind."""
        with self._store.write_transaction() as conn:
            row = conn.execute(
                "SELECT kind FROM corpus_entities WHERE id = ?", (entity_id,)
            ).fetchone()
            if row is None:
                raise ValidationError(f"unknown corpus entity {entity_id!r}")
            kind = row["kind"]
            if kind in _IMMUTABLE_KINDS:
                raise ValidationError(
                    f"a {kind} is append-only: attach a new one and link it as a"
                    " superseding record instead of rewriting the old one"
                )
            body = canonical_payload(kind, payload)
            conn.execute(
                "UPDATE corpus_entities SET payload = ?, published_at = ? WHERE id = ?",
                (
                    json.dumps(body, ensure_ascii=False, sort_keys=True),
                    _published_at_value(body),
                    entity_id,
                ),
            )
            if kind == "entity":
                conn.execute("DELETE FROM corpus_entity_names WHERE node_id = ?", (entity_id,))
                try:
                    self._write_entity_names(
                        conn, entity_id, body["type"], canonical_entity_names(body)
                    )
                except DuplicateKeyError as exc:
                    raise ValidationError(str(exc)) from exc
            if kind == "paper":
                self._replace_identifiers(conn, entity_id, canonical_identifiers(body))
            key = identity_key(kind, body)
            if key is not None or kind == "entity":
                current = conn.execute(
                    "SELECT dedupe_key FROM corpus_entities WHERE id = ?", (entity_id,)
                ).fetchone()
                if current is not None and current["dedupe_key"] != key:
                    try:
                        conn.execute(
                            "UPDATE corpus_entities SET dedupe_key = ? WHERE id = ?",
                            (key, entity_id),
                        )
                    except sqlite3.IntegrityError as exc:
                        raise ValidationError(
                            f"identity conflict: {key} already belongs to another entity"
                        ) from exc
            # A payload rewrite can change FTS rows and paper facets.
            _bump_write_epoch(conn)

    def get_many(self, entity_ids: Sequence[str]) -> dict[str, CorpusEntity]:
        """Return many entities in one query, keyed by id; unknown ids are absent."""
        unique = list(dict.fromkeys(entity_ids))
        if not unique:
            return {}
        found: dict[str, CorpusEntity] = {}
        for start in range(0, len(unique), _GET_MANY_CHUNK):
            chunk = unique[start : start + _GET_MANY_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            sql = f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE e.id IN ({placeholders})"
            with self._store.locked() as conn:
                rows = conn.execute(sql, chunk).fetchall()
            found.update({row["id"]: _as_entity(row) for row in rows})
        return found

    def _replace_identifiers(
        self,
        conn: sqlite3.Connection,
        paper_id: str,
        identifiers: Mapping[str, str],
    ) -> None:
        """Make the identifier index match the payload exactly.

        A paper that gained or lost an identifier must not keep answering to the
        old one: a stale index makes a new paper silently resolve to this row.
        """
        conn.execute("DELETE FROM paper_identifiers WHERE paper_id = ?", (paper_id,))
        for scheme, value in identifiers.items():
            try:
                conn.execute(
                    "INSERT INTO paper_identifiers"
                    " (scheme, value, paper_id, created_at) VALUES (?, ?, ?, ?)",
                    (scheme, value, paper_id, _now()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValidationError(
                    f"identifier {scheme}:{value} already belongs to another paper"
                ) from exc

    def _write_entity_names(
        self,
        conn: sqlite3.Connection,
        node_id: str,
        entity_type: str,
        names: Sequence[str],
    ) -> None:
        """Index every normalized name, refusing one owned by another node."""
        for name in names:
            owner = conn.execute(
                "SELECT node_id FROM corpus_entity_names WHERE type = ? AND name = ?",
                (entity_type, name),
            ).fetchone()
            if owner is not None and owner["node_id"] != node_id:
                raise DuplicateKeyError(
                    f"entity name {name!r} already belongs to {owner['node_id']}"
                )
            conn.execute(
                "INSERT INTO corpus_entity_names (type, name, node_id, created_at)"
                " VALUES (?, ?, ?, ?) ON CONFLICT(type, name) DO NOTHING",
                (entity_type, name, node_id, _now()),
            )
        conn.execute("UPDATE corpus_meta SET value = value + 1 WHERE key = 'entity_names_epoch'")

    def find_entities_by_names(self, entity_type: str, names: Sequence[str]) -> dict[str, str]:
        """Return the node id of each normalized name that is indexed."""
        unique = list(dict.fromkeys(names))
        found: dict[str, str] = {}
        for start in range(0, len(unique), _GET_MANY_CHUNK):
            chunk = unique[start : start + _GET_MANY_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            sql = (
                "SELECT name, node_id FROM corpus_entity_names"
                f" WHERE type = ? AND name IN ({placeholders})"
            )
            with self._store.locked() as conn:
                rows = conn.execute(sql, (entity_type, *chunk)).fetchall()
            found.update({row["name"]: row["node_id"] for row in rows})
        return found

    def names_of_entity(self, node_id: str) -> list[str]:
        """Return the normalized names owned by one node, sorted."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT name FROM corpus_entity_names WHERE node_id = ? ORDER BY name",
                (node_id,),
            ).fetchall()
        return [row["name"] for row in rows]

    def all_entity_names(self) -> list[tuple[str, str, str]]:
        """Return every indexed name as (type, name, node_id), sorted."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT type, name, node_id FROM corpus_entity_names ORDER BY type, name"
            ).fetchall()
        return [(row["type"], row["name"], row["node_id"]) for row in rows]

    def names_snapshot(self) -> CorpusNames:
        """One immutable vocabulary per epoch, cached on the underlying store."""
        return self._store.names_snapshot()

    def find_by_dedupe_key(self, dedupe_key: str) -> CorpusEntity | None:
        """Return the entity that already owns this identity key, or None."""
        with self._store.locked() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE e.dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
        return None if row is None else _as_entity(row)

    # -- pagination -------------------------------------------------------

    def _scope(
        self,
        *,
        kind: str | None,
        topic_id: str | None,
        session_id: str | None,
        published_before: str | None = None,
        run_id: str | None = None,
    ) -> tuple[str, list[Any]]:
        """Build the WHERE clause shared by page and count."""
        _check_published_before(published_before)
        filters = ""
        params: list[Any] = []
        if kind is not None:
            filters += " AND e.kind = ?"
            params.append(kind)
        if topic_id is not None:
            filters += f" AND {_TOPIC_SCOPE}"
            params.extend((topic_id, topic_id))
        if session_id is not None:
            filters += " AND e.session_id = ?"
            params.append(session_id)
        if run_id is not None:
            # The run a row belongs to is its lineage, not its session: one web
            # session serves every run of the deployment.
            filters += " AND json_extract(e.payload, '$.lineage.run_id') = ?"
            params.append(run_id)
        if published_before is not None:
            filters += " AND e.published_at IS NOT NULL AND e.published_at < ?"
            params.append(published_before)
        return filters, params

    def page(
        self,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        before_id: str | None = None,
        published_before: str | None = None,
    ) -> list[CorpusEntity]:
        """Return one page of entities, newest first, without loading the rest.

        ``before_id`` walks the corpus by rowid cursor: the page starts strictly
        below the entity with that id, so deep pages cost the same as shallow ones.
        """
        if before_id is not None and offset:
            raise ValueError("pass either offset or before_id, not both")
        if limit <= 0:
            return []
        filters, params = self._scope(
            kind=kind,
            topic_id=topic_id,
            session_id=session_id,
            run_id=run_id,
            published_before=published_before,
        )
        table = "corpus_entities AS e"
        if (
            published_before is not None
            and topic_id is None
            and session_id is None
            and run_id is None
        ):
            # The date index makes the planner sort every matching row before it
            # can answer ORDER BY rowid DESC LIMIT; scanning in rowid order stops
            # as soon as the page is full (0.7 ms against 24 ms at 50k papers).
            # A topic or session filter keeps its own index instead: NOT INDEXED
            # would turn a hundred-row topic into a full table scan.
            table += " NOT INDEXED"
        sql = f"SELECT {_COLUMNS} FROM {table} WHERE 1 = 1{filters}"
        with self._store.locked() as conn:
            if before_id is not None:
                cursor = conn.execute(
                    "SELECT rowid FROM corpus_entities WHERE id = ?", (before_id,)
                ).fetchone()
                if cursor is None:
                    raise ValueError(f"unknown before_id: {before_id}")
                sql += " AND e.rowid < ?"
                params.append(int(cursor["rowid"]))
            sql += " ORDER BY e.rowid DESC LIMIT ?"
            params.append(limit)
            if before_id is None:
                sql += " OFFSET ?"
                params.append(max(0, offset))
            rows = conn.execute(sql, params).fetchall()
        return [_as_entity(row) for row in rows]

    def count(
        self,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        session_id: str | None = None,
        published_before: str | None = None,
    ) -> int:
        """Count the entities in one scope without materialising them."""
        filters, params = self._scope(
            kind=kind, topic_id=topic_id, session_id=session_id, published_before=published_before
        )
        sql = f"SELECT COUNT(*) AS n FROM corpus_entities AS e WHERE 1 = 1{filters}"
        with self._store.locked() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["n"]) if row is not None else 0

    def overview(self) -> dict[str, Any]:
        """Orientation counts from claim_index, read in one locked pass.

        SQL NULL group keys stay NULL: the wire renders them as JSON null,
        never as an invented empty string or an "unknown" group.
        """
        with self._store.locked() as conn:
            totals = conn.execute(
                "SELECT (SELECT COUNT(*) FROM corpus_entities WHERE kind = 'paper') AS papers,"
                " (SELECT COUNT(*) FROM claim_index) AS claims,"
                " (SELECT COUNT(*) FROM corpus_topics) AS topics"
            ).fetchone()
            rows = conn.execute(
                "SELECT domain, outcome_class, study_type, COUNT(*) AS claims"
                " FROM claim_index GROUP BY domain, outcome_class, study_type"
                " ORDER BY domain, outcome_class, study_type"
            ).fetchall()
        groups = [
            {
                "domain": row["domain"],
                "outcome_class": row["outcome_class"],
                "study_type": row["study_type"],
                "claims": int(row["claims"]),
            }
            for row in rows
        ]
        return {
            "papers": int(totals["papers"]),
            "claims": int(totals["claims"]),
            "topics": int(totals["topics"]),
            "groups": groups,
        }

    # -- identity ---------------------------------------------------------

    def index_identifiers(self, paper_id: str, identifiers: Mapping[str, str]) -> None:
        """Record a paper under each of its canonical identifiers."""
        if not identifiers:
            return
        with self._store.write_transaction() as conn:
            for scheme, value in identifiers.items():
                conn.execute(
                    "INSERT OR IGNORE INTO paper_identifiers"
                    " (scheme, value, paper_id, created_at) VALUES (?, ?, ?, ?)",
                    (scheme, value, paper_id, _now()),
                )

    def identifiers_of(self, paper_id: str) -> dict[str, str]:
        """Return the canonical identifiers recorded for one paper."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT scheme, value FROM paper_identifiers WHERE paper_id = ?",
                (paper_id,),
            ).fetchall()
        return {row["scheme"]: row["value"] for row in rows}

    def resolve_paper(self, identifiers: Mapping[str, str]) -> str | None:
        """Return the paper already known under any of these identifiers."""
        if not identifiers:
            return None
        schemes = list(identifiers)
        clauses = " OR ".join("(scheme = ? AND value = ?)" for _ in schemes)
        params: list[Any] = []
        for scheme in schemes:
            params.extend((scheme, identifiers[scheme]))
        with self._store.locked() as conn:
            row = conn.execute(
                f"SELECT paper_id FROM paper_identifiers WHERE {clauses} ORDER BY rowid LIMIT 1",
                params,
            ).fetchone()
            if row is not None:
                return str(row["paper_id"])
            for scheme in schemes:
                key = f"paper:{scheme}:{identifiers[scheme]}"
                found = conn.execute(
                    "SELECT id FROM corpus_entities WHERE dedupe_key = ?", (key,)
                ).fetchone()
                if found is not None:
                    return str(found["id"])
        return None

    # -- links ------------------------------------------------------------

    def link(
        self,
        src_id: str,
        dst_id: str,
        rel: str,
        *,
        justification: str,
        source: str,
        confidence: float = 1.0,
        reviewer_id: str = "agent",
        run_id: str | None = None,
        resolve_method: str | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        certainty: str = "high",
        certainty_reasons: str = "[]",
    ) -> None:
        """Append a version of one link when its state changes.

        Re-asserting the same state is a no-op, so idempotent service calls stay
        idempotent; a changed justification, source, resolve method or temporal
        bound is a new fact about the same edge and gets the next version.
        Missing endpoints raise IntegrityError.
        """
        valid_from = _day(valid_from, "valid_from")
        valid_to = _day(valid_to, "valid_to")
        if valid_from is not None and valid_to is not None and valid_to < valid_from:
            raise ValidationError(
                f"valid_to {valid_to!r} must not precede valid_from {valid_from!r}"
            )
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValidationError(f"confidence {confidence!r} is outside 0.0..1.0")
        reason = justification.strip()
        if not reason or len(reason) > 2000:
            raise ValidationError(f"justification {justification!r} must be 1..2000 characters")
        origin = source.strip()
        if not origin or len(origin) > 200:
            raise ValidationError(f"source {source!r} must be 1..200 characters")
        with self._store.write_transaction() as conn:
            current = conn.execute(
                "SELECT version, confidence, reviewer_id, run_id,"
                " justification, source, resolve_method, valid_from, valid_to,"
                " certainty, certainty_reasons FROM corpus_links"
                " WHERE src_id = ? AND dst_id = ? AND rel = ?"
                " ORDER BY version DESC LIMIT 1",
                (src_id, dst_id, rel),
            ).fetchone()
            if (
                current is not None
                and current["confidence"] == confidence
                and current["reviewer_id"] == reviewer_id
                and current["run_id"] == run_id
                and current["justification"] == reason
                and current["source"] == origin
                and current["resolve_method"] == resolve_method
                and current["valid_from"] == valid_from
                and current["valid_to"] == valid_to
                and current["certainty"] == certainty
                and current["certainty_reasons"] == certainty_reasons
            ):
                return
            version = int(current["version"]) + 1 if current is not None else 1
            conn.execute(
                "INSERT INTO corpus_links"
                " (src_id, dst_id, rel, version, confidence, reviewer_id, run_id, created_at,"
                " justification, source, resolve_method, valid_from, valid_to,"
                " certainty, certainty_reasons)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    src_id,
                    dst_id,
                    rel,
                    version,
                    confidence,
                    reviewer_id,
                    run_id,
                    _now(),
                    reason,
                    origin,
                    resolve_method,
                    valid_from,
                    valid_to,
                    certainty,
                    certainty_reasons,
                ),
            )

    def links_to(
        self, entity_id: str, *, rel: str | None = None, as_of: str | None = None
    ) -> list[Link]:
        """Return the incoming links of an entity, latest version of each.

        The retraction cascade, the evidence matrix and the evaluation sampler
        all walk from a paper to the hypotheses that rest on it, so the reverse
        direction is part of the store, not a scan in the caller.

        With as_of, only edges known to hold on that day are returned:
        valid_from <= as_of < valid_to. An edge without valid_from is not part
        of any historical slice; links_to() without as_of still returns it.
        """
        as_of = _day(as_of, "as_of")
        sql = (
            f"SELECT l.src_id, l.dst_id, l.rel, l.confidence, l.reviewer_id,"
            f" l.created_at, l.version, l.run_id, l.justification, l.source,"
            f" l.resolve_method, l.valid_from, l.valid_to, l.certainty,"
            f" l.certainty_reasons FROM corpus_links AS l"
            f" WHERE l.dst_id = ? AND {_LATEST_VERSION}"
        )
        params: list[Any] = [entity_id]
        if rel is not None:
            sql += " AND l.rel = ?"
            params.append(rel)
        if as_of is not None:
            sql += " AND l.valid_from IS NOT NULL AND l.valid_from <= ?"
            sql += " AND (l.valid_to IS NULL OR l.valid_to > ?)"
            params.extend((as_of, as_of))
        sql += " ORDER BY l.created_at, l.src_id"
        with self._store.locked() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_as_link(row) for row in rows]

    def links_of(
        self, entity_id: str, *, rel: str | None = None, as_of: str | None = None
    ) -> list[Link]:
        """Return the outgoing links of an entity, latest version of each.

        With as_of, only edges known to hold on that day are returned:
        valid_from <= as_of < valid_to. An edge without valid_from is not part
        of any historical slice; links_of() without as_of still returns it.
        """
        as_of = _day(as_of, "as_of")
        sql = (
            f"SELECT l.src_id, l.dst_id, l.rel, l.confidence, l.reviewer_id,"
            f" l.created_at, l.version, l.run_id, l.justification, l.source,"
            f" l.resolve_method, l.valid_from, l.valid_to, l.certainty,"
            f" l.certainty_reasons FROM corpus_links AS l"
            f" WHERE l.src_id = ? AND {_LATEST_VERSION}"
        )
        params: list[Any] = [entity_id]
        if rel is not None:
            sql += " AND l.rel = ?"
            params.append(rel)
        if as_of is not None:
            sql += " AND l.valid_from IS NOT NULL AND l.valid_from <= ?"
            sql += " AND (l.valid_to IS NULL OR l.valid_to > ?)"
            params.extend((as_of, as_of))
        sql += " ORDER BY l.created_at, l.dst_id"
        with self._store.locked() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_as_link(row) for row in rows]

    def links_of_many(
        self,
        entity_ids: Sequence[str],
        *,
        rel: str | None = None,
        as_of: str | None = None,
    ) -> dict[str, list[Link]]:
        """Batch links_of: one query per chunk, empty lists for unknown ids."""
        ids = list(dict.fromkeys(entity_ids))
        result: dict[str, list[Link]] = {entity_id: [] for entity_id in ids}
        if not ids:
            return result
        as_of = _day(as_of, "as_of")
        for start in range(0, len(ids), _GET_MANY_CHUNK):
            chunk = ids[start : start + _GET_MANY_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            sql = (
                "SELECT l.src_id, l.dst_id, l.rel, l.confidence, l.reviewer_id,"
                " l.created_at, l.version, l.run_id, l.justification, l.source,"
                " l.resolve_method, l.valid_from, l.valid_to, l.certainty,"
                " l.certainty_reasons FROM corpus_links AS l"
                f" WHERE l.src_id IN ({placeholders}) AND {_LATEST_VERSION}"
            )
            params: list[Any] = list(chunk)
            if rel is not None:
                sql += " AND l.rel = ?"
                params.append(rel)
            if as_of is not None:
                sql += " AND l.valid_from IS NOT NULL AND l.valid_from <= ?"
                sql += " AND (l.valid_to IS NULL OR l.valid_to > ?)"
                params.extend((as_of, as_of))
            sql += " ORDER BY l.src_id, l.created_at, l.dst_id"
            with self._store.locked() as conn:
                rows = conn.execute(sql, params).fetchall()
            for row in rows:
                result.setdefault(row["src_id"], []).append(_as_link(row))
        return result

    def record_coverage(self, entry: CoverageRecord) -> None:
        """Upsert one reading pass; the ledger is replaceable, never historical."""
        created = entry.created_at or _now()
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO paper_coverage"
                " (paper_id, artifact_sha256, pass_kind, scope_key, domain,"
                "  schema_sha256, prompt_version, model, claims_written, truncated,"
                "  omitted_locators, run_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(paper_id, artifact_sha256, pass_kind, scope_key, domain)"
                " DO UPDATE SET schema_sha256 = excluded.schema_sha256,"
                " prompt_version = excluded.prompt_version, model = excluded.model,"
                " claims_written = excluded.claims_written,"
                " truncated = excluded.truncated,"
                " omitted_locators = excluded.omitted_locators,"
                " run_id = excluded.run_id, created_at = excluded.created_at",
                (
                    entry.paper_id,
                    entry.artifact_sha256,
                    entry.pass_kind,
                    entry.scope_key,
                    entry.domain,
                    entry.schema_sha256,
                    entry.prompt_version,
                    entry.model,
                    entry.claims_written,
                    int(entry.truncated),
                    json.dumps(list(entry.omitted_locators), ensure_ascii=False),
                    entry.run_id,
                    created,
                ),
            )

    def coverage_of_many(
        self, paper_ids: Sequence[str], *, domain: str | None = None
    ) -> dict[str, list[CoverageRecord]]:
        """Return the coverage rows of many papers in one query per chunk."""
        ids = list(dict.fromkeys(paper_ids))
        result: dict[str, list[CoverageRecord]] = {paper_id: [] for paper_id in ids}
        if not ids:
            return result
        for start in range(0, len(ids), _GET_MANY_CHUNK):
            chunk = ids[start : start + _GET_MANY_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            sql = (
                "SELECT paper_id, artifact_sha256, pass_kind, scope_key, domain,"
                " schema_sha256, prompt_version, model, claims_written, truncated,"
                " omitted_locators, run_id, created_at FROM paper_coverage"
                f" WHERE paper_id IN ({placeholders})"
            )
            params: list[Any] = list(chunk)
            if domain is not None:
                sql += " AND domain = ?"
                params.append(domain)
            sql += " ORDER BY paper_id, pass_kind, scope_key"
            with self._store.locked() as conn:
                rows = conn.execute(sql, params).fetchall()
            for row in rows:
                result.setdefault(row["paper_id"], []).append(_as_coverage(row))
        return result

    def index_paper_blocks(
        self, paper_id: str, blocks: Sequence[tuple[str, str, int, int, str]]
    ) -> int:
        """Insert or replace the addressable blocks of one paper artifact."""
        rows = [block for block in blocks if block[3] > block[2]]
        if not rows:
            return 0
        with self._store.write_transaction() as conn:
            # REPLACE does not fire delete triggers unless recursive_triggers is
            # on, which would leave ghost rows in the FTS index. Delete first so
            # the triggers keep the index in sync, then insert the new blocks.
            conn.execute("DELETE FROM paper_blocks WHERE paper_id = ?", (paper_id,))
            conn.executemany(
                "INSERT INTO paper_blocks"
                " (paper_id, locator, kind, start, end, body) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (paper_id, locator, kind, start, end, body)
                    for locator, kind, start, end, body in rows
                ],
            )
        return len(rows)

    def search_paper_blocks(
        self,
        query: str,
        *,
        paper_ids: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        limit: int = 50,
    ) -> list[BlockHit]:
        """Find blocks by their text; the result keeps the locator and the span."""
        tokens = _TOKEN.findall(query)
        if not tokens:
            raise ValidationError("block search needs at least one word")
        if limit <= 0:
            raise ValidationError("search limit must be positive")
        match = '"' + " ".join(tokens) + '"'
        sql = (
            "SELECT b.paper_id, b.locator, b.kind, b.start, b.end,"
            " snippet(paper_blocks_fts, 0, '[', ']', '...', 12) AS snippet,"
            " bm25(paper_blocks_fts) AS rank"
            " FROM paper_blocks_fts JOIN paper_blocks AS b"
            " ON b.rowid = paper_blocks_fts.rowid"
            " WHERE paper_blocks_fts MATCH ?"
        )
        params: list[Any] = [match]
        if paper_ids is not None:
            ids = list(dict.fromkeys(paper_ids))
            if not ids:
                return []
            placeholders = ", ".join("?" for _ in ids)
            sql += f" AND b.paper_id IN ({placeholders})"
            params.extend(ids)
        if kinds is not None:
            family = list(dict.fromkeys(kinds))
            if not family:
                return []
            placeholders = ", ".join("?" for _ in family)
            sql += f" AND b.kind IN ({placeholders})"
            params.extend(family)
        sql += " ORDER BY rank, b.paper_id, b.start LIMIT ?"
        params.append(limit)
        with self._store.locked() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            BlockHit(
                paper_id=row["paper_id"],
                locator=row["locator"],
                kind=row["kind"],
                start=row["start"],
                end=row["end"],
                snippet=row["snippet"],
                rank=float(row["rank"]),
            )
            for row in rows
        ]

    def claim_ids_for_cluster(
        self,
        *,
        domain: str = "biomed",
        outcome_class: str | None = None,
        study_type: str | None = None,
        published_before: str | None = None,
        topic_id: str | None = None,
        limit: int | None = None,
    ) -> list[str]:
        """Read one indexed cluster instead of paging the whole corpus."""
        _check_published_before(published_before)
        sql = (
            "SELECT ci.claim_id AS claim_id FROM claim_index AS ci"
            " JOIN corpus_entities AS e ON e.id = ci.claim_id"
            " WHERE ci.domain = ?"
        )
        params: list[Any] = [domain]
        if topic_id is not None:
            sql += f" AND {_TOPIC_SCOPE}"
            params.extend((topic_id, topic_id))
        if outcome_class is not None:
            sql += " AND ci.outcome_class = ?"
            params.append(outcome_class)
        if study_type is not None:
            sql += " AND ci.study_type = ?"
            params.append(study_type)
        if published_before is not None:
            sql += " AND ci.published_day IS NOT NULL AND ci.published_day < ?"
            params.append(published_before)
        sql += " ORDER BY e.rowid DESC"
        if limit is not None:
            if limit < 0:
                raise ValidationError("limit must not be negative")
            sql += " LIMIT ?"
            params.append(limit)
        with self._store.locked() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [row["claim_id"] for row in rows]

    def entity_names_epoch(self) -> int:
        """Monotone counter: bumping it invalidates a cached NameIndex."""
        with self._store.locked() as conn:
            row = conn.execute(
                "SELECT value FROM corpus_meta WHERE key = 'entity_names_epoch'"
            ).fetchone()
        return int(row["value"]) if row is not None else 0

    def link_versions(self, src_id: str, dst_id: str, rel: str) -> list[Link]:
        """Return every version of one link, oldest first."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT src_id, dst_id, rel, confidence, reviewer_id, created_at,"
                " version, run_id, justification, source, resolve_method, valid_from,"
                " valid_to, certainty, certainty_reasons FROM corpus_links"
                " WHERE src_id = ? AND dst_id = ? AND rel = ? ORDER BY version",
                (src_id, dst_id, rel),
            ).fetchall()
        return [_as_link(row) for row in rows]

    # -- hypothesis versions ---------------------------------------------

    def add_hypothesis_version(
        self,
        hypothesis_id: str,
        *,
        version: int,
        status: str,
        note: str | None,
        evidence_count: int,
        actor: str,
        run_id: str | None = None,
    ) -> None:
        """Append one immutable version row of a hypothesis."""
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO corpus_hypothesis_versions"
                " (hypothesis_id, version, status, note, evidence_count, actor, run_id,"
                "  created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (hypothesis_id, version, status, note, evidence_count, actor, run_id, _now()),
            )

    def hypothesis_versions(self, hypothesis_id: str) -> list[dict[str, Any]]:
        """Return the append-only version history, oldest first."""
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT version, status, note, evidence_count, actor, run_id, created_at"
                " FROM corpus_hypothesis_versions WHERE hypothesis_id = ? ORDER BY version",
                (hypothesis_id,),
            ).fetchall()
        return [
            {
                "version": int(row["version"]),
                "status": row["status"],
                "note": row["note"],
                "evidence_count": int(row["evidence_count"]),
                "actor": row["actor"],
                "run_id": row["run_id"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # -- feedback ---------------------------------------------------------
    #
    # A verdict is an audit of a claim, never a field on the claim: a second
    # opinion appends a row. The table is protected by update/delete triggers
    # in the kernel, so no caller can quietly rewrite history.

    def add_feedback(
        self,
        claim_id: str,
        verdict: str,
        *,
        note: str | None = None,
        run_id: str | None = None,
    ) -> Feedback:
        """Append one verdict and return the stored row."""
        row = Feedback(
            id=uuid4().hex,
            claim_id=claim_id,
            verdict=verdict,
            note=note,
            run_id=run_id,
            created_at=_now(),
        )
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO claim_feedback"
                " (id, claim_id, verdict, note, run_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (row.id, row.claim_id, row.verdict, row.note, row.run_id, row.created_at),
            )
        return row

    def feedback(
        self,
        *,
        run_id: str | None = None,
        claim_id: str | None = None,
        claim_ids: Sequence[str] | None = None,
    ) -> list[Feedback]:
        """Read verdicts in canonical (created_at, id) order."""
        sql = (
            "SELECT id, claim_id, verdict, note, run_id, created_at FROM claim_feedback WHERE 1 = 1"
        )
        params: list[Any] = []
        if run_id is not None:
            sql += " AND run_id = ?"
            params.append(run_id)
        if claim_id is not None:
            sql += " AND claim_id = ?"
            params.append(claim_id)
        if claim_ids is not None:
            ids = list(dict.fromkeys(claim_ids))
            if not ids:
                return []
            rows: list[Any] = []
            for start in range(0, len(ids), _GET_MANY_CHUNK):
                chunk = ids[start : start + _GET_MANY_CHUNK]
                placeholders = ", ".join("?" for _ in chunk)
                with self._store.locked() as conn:
                    rows.extend(
                        conn.execute(
                            sql + f" AND claim_id IN ({placeholders}) ORDER BY created_at, id",
                            (*params, *chunk),
                        ).fetchall()
                    )
            rows.sort(key=lambda row: (row["created_at"], row["id"]))
        else:
            with self._store.locked() as conn:
                rows = conn.execute(sql + " ORDER BY created_at, id", params).fetchall()
        return [_as_feedback(row) for row in rows]

    # -- topics -----------------------------------------------------------

    def add_topic(
        self,
        topic_id: str,
        *,
        title: str,
        question: str,
        created_at: str,
        domain: str = "biomed",
    ) -> None:
        """Insert one research topic with its disciplinary profile."""
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO corpus_topics (id, title, question, created_at, domain)"
                " VALUES (?, ?, ?, ?, ?)",
                (topic_id, title, question, created_at, domain),
            )

    def get_topic(self, topic_id: str) -> dict[str, Any] | None:
        """Return one topic as a plain row, or None."""
        with self._store.locked() as conn:
            row = conn.execute(
                "SELECT id, title, question, created_at, domain FROM corpus_topics WHERE id = ?",
                (topic_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "question": row["question"],
            "created_at": row["created_at"],
            "domain": row["domain"],
        }

    def topic_summaries(self) -> list[dict[str, Any]]:
        """Return every topic with its per-kind entity counts in one query."""
        with self._store.locked() as conn:
            rows = conn.execute(_TOPIC_SUMMARIES).fetchall()
        topics: dict[str, dict[str, Any]] = {}
        for row in rows:
            topic = topics.get(row["id"])
            if topic is None:
                topic = {
                    "id": row["id"],
                    "title": row["title"],
                    "question": row["question"],
                    "created_at": row["created_at"],
                    "counts": {},
                }
                topics[row["id"]] = topic
            kind = row["kind"]
            if kind is not None:
                topic["counts"][kind] = int(row["n"])
        return list(topics.values())

    # -- reads ------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        limit: int = 20,
        published_before: str | None = None,
    ) -> list[CorpusEntity]:
        """Match words with FTS5 (AND, then OR), falling back to substrings."""
        _check_published_before(published_before)
        filters = ""
        filter_params: list[Any] = []
        if kind is not None:
            filters += " AND e.kind = ?"
            filter_params.append(kind)
        if topic_id is not None:
            filters += f" AND {_TOPIC_SCOPE}"
            filter_params.extend((topic_id, topic_id))
        if published_before is not None:
            filters += " AND e.published_at IS NOT NULL AND e.published_at < ?"
            filter_params.append(published_before)

        if not query.strip():
            sql = (
                f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE 1 = 1{filters}"
                " ORDER BY e.rowid DESC LIMIT ?"
            )
            with self._store.locked() as conn:
                rows = conn.execute(sql, (*filter_params, limit)).fetchall()
            return [_as_entity(row) for row in rows]

        tokens = _TOKEN.findall(query.lower())
        if not tokens:
            return []
        quoted = ['"' + token.replace('"', '""') + '"' for token in tokens]

        with self._store.locked() as conn:
            try:
                rows = self._match(conn, " AND ".join(quoted), filters, tuple(filter_params), limit)
                if not rows and len(tokens) > 1:
                    rows = self._match(
                        conn, " OR ".join(quoted), filters, tuple(filter_params), limit
                    )
            except sqlite3.OperationalError:
                rows = self._substring(conn, query, filters, tuple(filter_params), limit)
        return [_as_entity(row) for row in rows]

    def _match(
        self,
        conn: sqlite3.Connection,
        expression: str,
        filters: str,
        filter_params: tuple[Any, ...],
        limit: int,
    ) -> list[sqlite3.Row]:
        """Rank FTS5 matches by bm25, newest row first on a tie."""
        sql = (
            f"SELECT {_COLUMNS} FROM corpus_entities_fts"
            " JOIN corpus_entities AS e ON e.rowid = corpus_entities_fts.rowid"
            " WHERE corpus_entities_fts MATCH ?"
            f"{filters} ORDER BY bm25(corpus_entities_fts) ASC, e.rowid DESC LIMIT ?"
        )
        return conn.execute(sql, (expression, *filter_params, limit)).fetchall()

    def _substring(
        self,
        conn: sqlite3.Connection,
        query: str,
        filters: str,
        filter_params: tuple[Any, ...],
        limit: int,
    ) -> list[sqlite3.Row]:
        """Plain substring search for databases without the FTS5 index."""
        sql = (
            f"SELECT {_COLUMNS} FROM corpus_entities AS e"
            " WHERE instr(lower(e.payload), lower(?)) > 0"
            f"{filters} ORDER BY e.rowid DESC LIMIT ?"
        )
        return conn.execute(sql, (query, *filter_params, limit)).fetchall()

    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]:
        """Return a topic's entities in insertion order, with the shared scope."""
        sql = f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE {_TOPIC_SCOPE}"
        params: list[Any] = [topic_id, topic_id]
        if kind is not None:
            sql += " AND e.kind = ?"
            params.append(kind)
        sql += " ORDER BY e.rowid"
        with self._store.locked() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_as_entity(row) for row in rows]

    def by_session(self, session_id: str) -> list[CorpusEntity]:
        """Return a session's entities in insertion order."""
        with self._store.locked() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE e.session_id = ?"
                " ORDER BY e.rowid",
                (session_id,),
            ).fetchall()
        return [_as_entity(row) for row in rows]

    def claims_of(self, paper_id: str, *, limit: int = 200) -> list[CorpusEntity]:
        """Return a paper's claims in insertion order.

        The selection step reads one paper at a time, so the scan stays on the
        paper's own claims instead of paging the whole corpus.
        """
        if limit <= 0:
            return []
        with self._store.locked() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM corpus_entities AS e"
                " WHERE e.kind = 'claim' AND json_extract(e.payload, '$.paper_id') = ?"
                " ORDER BY e.rowid LIMIT ?",
                (paper_id, int(limit)),
            ).fetchall()
        return [_as_entity(row) for row in rows]

    def find_claims(
        self, query: str, *, paper_id: str | None = None, limit: int = 10
    ) -> list[CorpusEntity]:
        """Rank claims by how well their text and quote answer a query.

        The claim text is a paraphrase and the quote is the verified sentence,
        so both are searched: a question may match either. A paper filter keeps
        a selection step on one article instead of the whole corpus.
        """
        filters = ""
        params: list[Any] = []
        if paper_id is not None:
            filters = " AND json_extract(e.payload, '$.paper_id') = ?"
            params.append(paper_id)
        return self._find(
            "corpus_claims_fts",
            "bm25(corpus_claims_fts)",
            query,
            filters,
            tuple(params),
            limit,
        )

    def find_papers(self, query: str, *, limit: int = 10) -> list[CorpusEntity]:
        """Rank papers by title and abstract; a title hit weighs four abstract hits."""
        return self._find(
            "corpus_papers_fts",
            "bm25(corpus_papers_fts, 4.0, 1.0)",
            query,
            "",
            (),
            limit,
        )

    def _find(
        self,
        table: str,
        ranking: str,
        query: str,
        filters: str,
        filter_params: tuple[Any, ...],
        limit: int,
    ) -> list[CorpusEntity]:
        """Match all query words, then any of them, and rank by bm25."""
        if limit <= 0:
            return []
        tokens = _TOKEN.findall(query.lower())
        if not tokens:
            return []
        quoted = ['"' + token.replace('"', '""') + '"' for token in tokens]
        sql = (
            f"SELECT {_COLUMNS} FROM {table}"
            f" JOIN corpus_entities AS e ON e.rowid = {table}.rowid"
            f" WHERE {table} MATCH ?{filters}"
            f" ORDER BY {ranking} LIMIT ?"
        )
        # Synonyms come from the corpus name index and the Greek/Latin map; the
        # strict tier stays exactly the words that were asked.
        expanded = quoted + query_extras(query, self.names_snapshot().synonyms)
        expressions = [" AND ".join(quoted)]
        if len(expanded) > 1:
            expressions.append(" OR ".join(expanded))
        with self._store.locked() as conn:
            for expression in expressions:
                rows = conn.execute(sql, (expression, *filter_params, limit)).fetchall()
                if rows:
                    return [_as_entity(row) for row in rows]
        return []

    def search_page(
        self,
        query: str,
        *,
        kind: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> SearchPage:
        """The single ranked page served by the UI and the relevance eval.

        Tier 0 is the strict AND of the asked words; tier 1 is the OR of
        those words plus corpus synonyms, tried when tier 0 has no row. A
        cursor pins its tier, so later pages cannot drift into the other
        ranker. bm25 and the id tie-break make the order deterministic.
        """
        if isinstance(kind, bool) or not isinstance(kind, str) or kind not in _SEARCH_KINDS:
            raise ValidationError(f"kind must be claim or paper, got {kind!r}")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValidationError("limit must be an integer in 1..200")
        # One lock scope keeps the epoch used for decoding the same one used
        # for encoding the next page and for the query itself.
        with self._store.locked() as conn:
            epoch = _read_write_epoch(conn)
            if cursor is not None:
                tier, score, last_id = _decode_cursor(cursor, query, kind, epoch)
            else:
                tier, score, last_id = 0, None, None

            # Decode first: a malformed cursor is an error even for a query
            # with no word tokens, never a silently ignored first page.
            tokens = _TOKEN.findall(query.lower())
            if not tokens:
                return SearchPage((), None)
            quoted = ['"' + token.replace('"', '""') + '"' for token in tokens]
            expressions = [" AND ".join(quoted)]
            expanded = quoted + query_extras(query, self.names_snapshot().synonyms)
            if len(expanded) > 1:
                expressions.append(" OR ".join(expanded))

            if cursor is not None:
                # A self-consistent cursor can still name a tier this query
                # never built (one token, no synonyms): refuse it instead of
                # indexing past the expression list and returning a 500.
                if tier >= len(expressions):
                    raise ValidationError("invalid search cursor")
                candidates = range(tier, tier + 1)
            else:
                candidates = range(len(expressions))

            table, ranking = _SEARCH_KINDS[kind]
            title_field = "$.text" if kind == "claim" else "$.title"
            snippet_field = "$.quote" if kind == "claim" else "$.abstract"
            sql = (
                f"SELECT e.id AS id, json_extract(e.payload, '{title_field}') AS title,"
                f" json_extract(e.payload, '{snippet_field}') AS snippet, {ranking} AS score"
                f" FROM {table} JOIN corpus_entities AS e ON e.rowid = {table}.rowid"
                f" WHERE {table} MATCH ?"
            )
            params: list[Any] = []
            if cursor is not None:
                sql += f" AND ({ranking} > ? OR ({ranking} = ? AND e.id > ?))"
                params.extend((score, score, last_id))
            sql += f" ORDER BY {ranking} ASC, e.id ASC LIMIT ?"

            try:
                rows: list[sqlite3.Row] = []
                for candidate in candidates:
                    rows = conn.execute(
                        sql, (expressions[candidate], *params, limit + 1)
                    ).fetchall()
                    if rows:
                        tier = candidate
                        break
            except sqlite3.OperationalError:
                rows = []

            hits = tuple(
                SearchHit(
                    id=str(row["id"]),
                    kind=kind,
                    title=str(row["title"] or ""),
                    snippet=str(row["snippet"] or ""),
                    score=float(row["score"]),
                )
                for row in rows[:limit]
            )
            next_cursor: str | None = None
            if len(rows) > limit and hits:
                last = hits[-1]
                next_cursor = _encode_cursor(query, kind, tier, last.score, last.id, epoch)
        return SearchPage(hits, next_cursor)
