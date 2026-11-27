"""Typed corpus storage over the durable kernel connection.

Entities are small canonical JSON payloads; links record how evidence bears on
a hypothesis. Search uses the FTS5 index with a substring fallback for
databases built without it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from lise.kernel import LiseStore
from lise.models import CorpusEntity, EntityKind, ValidationError, canonical_payload

__all__ = ["CorpusStore", "Link", "SqliteCorpusStore"]

_COLUMNS = "e.id, e.kind, e.topic_id, e.session_id, e.created_at, e.payload"
_TOKEN = re.compile(r"\w+")


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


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


@dataclass(frozen=True)
class Link:
    """One directed relation between two corpus entities."""

    src_id: str
    dst_id: str
    rel: str
    confidence: float
    reviewer_id: str
    created_at: str


class CorpusStore(Protocol):
    """The corpus operations used by the rest of lise."""

    def add_entity(
        self,
        kind: EntityKind,
        payload: Mapping[str, Any],
        *,
        topic_id: str | None = None,
        session_id: str | None = None,
    ) -> str: ...

    def link(
        self,
        src_id: str,
        dst_id: str,
        rel: str,
        *,
        confidence: float = 1.0,
        reviewer_id: str = "agent",
    ) -> None: ...

    def get(self, entity_id: str) -> CorpusEntity | None: ...

    def update_payload(self, entity_id: str, payload: Mapping[str, Any]) -> None: ...

    def search(
        self,
        query: str,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        limit: int = 20,
    ) -> list[CorpusEntity]: ...

    def by_topic(self, topic_id: str, *, kind: str | None = None) -> list[CorpusEntity]: ...

    def by_session(self, session_id: str) -> list[CorpusEntity]: ...

    def links_of(self, entity_id: str, *, rel: str | None = None) -> list[Link]: ...


class SqliteCorpusStore:
    """Store corpus entities and their links through a LiseStore."""

    def __init__(self, store: LiseStore) -> None:
        self._store = store

    def add_entity(
        self,
        kind: EntityKind,
        payload: Mapping[str, Any],
        *,
        topic_id: str | None = None,
        session_id: str | None = None,
    ) -> str:
        """Validate and append one entity; return its generated uuid."""
        body = canonical_payload(kind, payload)
        entity_id = uuid4().hex
        text = json.dumps(body, ensure_ascii=False, sort_keys=True)
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO corpus_entities"
                " (id, kind, topic_id, session_id, created_at, payload) VALUES (?, ?, ?, ?, ?, ?)",
                (entity_id, kind, topic_id, session_id, _now(), text),
            )
        return entity_id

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
            body = canonical_payload(row["kind"], payload)
            conn.execute(
                "UPDATE corpus_entities SET payload = ? WHERE id = ?",
                (json.dumps(body, ensure_ascii=False, sort_keys=True), entity_id),
            )

    def link(
        self,
        src_id: str,
        dst_id: str,
        rel: str,
        *,
        confidence: float = 1.0,
        reviewer_id: str = "agent",
    ) -> None:
        """Insert or update one link. Missing endpoints raise IntegrityError."""
        with self._store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO corpus_links"
                " (src_id, dst_id, rel, confidence, reviewer_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(src_id, dst_id, rel) DO UPDATE SET"
                " confidence = excluded.confidence, reviewer_id = excluded.reviewer_id",
                (src_id, dst_id, rel, confidence, reviewer_id, _now()),
            )

    def links_of(self, entity_id: str, *, rel: str | None = None) -> list[Link]:
        """Return the outgoing links of an entity, optionally of one relation."""
        sql = (
            "SELECT src_id, dst_id, rel, confidence, reviewer_id, created_at"
            " FROM corpus_links WHERE src_id = ?"
        )
        params: list[Any] = [entity_id]
        if rel is not None:
            sql += " AND rel = ?"
            params.append(rel)
        sql += " ORDER BY created_at"
        with self._store.locked() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            Link(
                src_id=row["src_id"],
                dst_id=row["dst_id"],
                rel=row["rel"],
                confidence=row["confidence"],
                reviewer_id=row["reviewer_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def search(
        self,
        query: str,
        *,
        kind: str | None = None,
        topic_id: str | None = None,
        limit: int = 20,
    ) -> list[CorpusEntity]:
        """Match words with FTS5 (AND, then OR), falling back to substrings."""
        filters = ""
        filter_params: list[Any] = []
        if kind is not None:
            filters += " AND e.kind = ?"
            filter_params.append(kind)
        if topic_id is not None:
            filters += " AND e.topic_id = ?"
            filter_params.append(topic_id)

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
        """Return a topic's entities in insertion order."""
        sql = f"SELECT {_COLUMNS} FROM corpus_entities AS e WHERE e.topic_id = ?"
        params: list[Any] = [topic_id]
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
