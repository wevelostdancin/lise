"""Research topics as a durable thread across sessions.

A topic owns entities of its own and also gathers the corpus of every session
whose latest topic fact points at it. The binding is append-only: rebinding a
session writes a new fact revision rather than editing the old one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from lise.kernel import LiseStore
from lise.models import CorpusEntity
from lise.store import CorpusStore

__all__ = [
    "COUNTER_KINDS",
    "FACT_TOPIC",
    "Topic",
    "create_topic",
    "get_topic",
    "list_topics",
    "set_session_topic",
    "topic_corpus",
]

FACT_TOPIC = "topic_id"
COUNTER_KINDS = {
    "paper": "papers",
    "claim": "claims",
    "method": "methods",
    "hypothesis": "hypotheses",
}

_LATEST_FACTS = (
    "SELECT session_id, payload FROM session_facts AS f"
    " WHERE f.kind = ? AND f.revision = ("
    " SELECT MAX(g.revision) FROM session_facts AS g"
    " WHERE g.session_id = f.session_id AND g.kind = f.kind"
    " )"
)


@dataclass(frozen=True)
class Topic:
    """One durable research thread."""

    id: str
    title: str
    question: str
    created_at: str


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def _topic_sessions(store: LiseStore) -> dict[str, list[str]]:
    """Group sessions by the topic named in their latest topic fact."""
    with store.locked() as conn:
        rows = conn.execute(_LATEST_FACTS, (FACT_TOPIC,)).fetchall()
    sessions: dict[str, list[str]] = {}
    for row in rows:
        payload = json.loads(row["payload"])
        topic_id = payload.get("topic_id")
        if isinstance(topic_id, str):
            sessions.setdefault(topic_id, []).append(str(row["session_id"]))
    return sessions


def create_topic(store: LiseStore, title: str, question: str = "") -> Topic:
    """Create one topic with a non-empty title."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("topic title must not be empty")
    topic = Topic(
        id=uuid4().hex,
        title=clean_title,
        question=question,
        created_at=_now(),
    )
    with store.write_transaction() as conn:
        conn.execute(
            "INSERT INTO corpus_topics (id, title, question, created_at) VALUES (?, ?, ?, ?)",
            (topic.id, topic.title, topic.question, topic.created_at),
        )
        store.add_audit("agent", "create_topic", None, f"topic {topic.id}")
    return topic


def get_topic(store: LiseStore, topic_id: str) -> Topic | None:
    """Return one topic by id, or None when it is absent."""
    with store.locked() as conn:
        row = conn.execute(
            "SELECT id, title, question, created_at FROM corpus_topics WHERE id = ?",
            (topic_id,),
        ).fetchone()
    if row is None:
        return None
    return Topic(
        id=row["id"],
        title=row["title"],
        question=row["question"],
        created_at=row["created_at"],
    )


def set_session_topic(store: LiseStore, session_id: str, topic_id: str) -> None:
    """Bind a session to a known topic with a new fact revision."""
    with store.write_transaction() as conn:
        row = conn.execute("SELECT 1 FROM corpus_topics WHERE id = ?", (topic_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown topic {topic_id!r}")
        store.set_fact(session_id, FACT_TOPIC, {"topic_id": topic_id})


def topic_corpus(corpus: CorpusStore, store: LiseStore, topic_id: str) -> list[CorpusEntity]:
    """Merge the topic's entities with those of its sessions, without duplicates."""
    found: dict[str, CorpusEntity] = {}
    for session_id in _topic_sessions(store).get(topic_id, []):
        for entity in corpus.by_session(session_id):
            found[entity.id] = entity
    for entity in corpus.by_topic(topic_id):
        found[entity.id] = entity
    return sorted(found.values(), key=lambda entity: (entity.created_at, entity.id))


def list_topics(store: LiseStore) -> list[dict[str, Any]]:
    """List every topic with its per-kind entity counts."""
    sessions = _topic_sessions(store)
    with store.locked() as conn:
        rows = conn.execute(
            "SELECT id, title, question, created_at FROM corpus_topics ORDER BY created_at, id"
        ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            entry: dict[str, Any] = {
                "id": row["id"],
                "title": row["title"],
                "question": row["question"],
                "created_at": row["created_at"],
            }
            entry.update({name: 0 for name in COUNTER_KINDS.values()})
            params: list[Any] = [row["id"]]
            sql = "SELECT kind, COUNT(*) AS n FROM corpus_entities WHERE topic_id = ?"
            bound = sessions.get(row["id"], [])
            if bound:
                sql += f" OR session_id IN ({', '.join('?' for _ in bound)})"
                params.extend(bound)
            sql += " GROUP BY kind"
            for count in conn.execute(sql, params).fetchall():
                name = COUNTER_KINDS.get(count["kind"])
                if name is not None:
                    entry[name] = int(count["n"])
            result.append(entry)
    return result
