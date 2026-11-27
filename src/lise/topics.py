"""Research topics as a durable thread across sessions.

A topic owns entities of its own and also gathers the corpus of every session
whose latest topic fact points at it. The binding is append-only: rebinding a
session writes a new fact revision rather than editing the old one.

No SQL lives here: the store answers the questions, this module names them.
"""

from __future__ import annotations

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
    sessions: dict[str, list[str]] = {}
    for session_id, payload in store.corpus().latest_facts(FACT_TOPIC):
        topic_id = payload.get("topic_id")
        if isinstance(topic_id, str):
            sessions.setdefault(topic_id, []).append(session_id)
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
    with store.write_transaction():
        store.corpus().add_topic(
            topic.id,
            title=topic.title,
            question=topic.question,
            created_at=topic.created_at,
        )
        store.add_audit("agent", "create_topic", None, f"topic {topic.id}")
    return topic


def get_topic(store: LiseStore, topic_id: str) -> Topic | None:
    """Return one topic by id, or None when it is absent."""
    row = store.corpus().get_topic(topic_id)
    if row is None:
        return None
    return Topic(
        id=str(row["id"]),
        title=str(row["title"]),
        question=str(row["question"]),
        created_at=str(row["created_at"]),
    )


def set_session_topic(store: LiseStore, session_id: str, topic_id: str) -> None:
    """Bind a session to a known topic with a new fact revision."""
    with store.write_transaction():
        if store.corpus().get_topic(topic_id) is None:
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
    result: list[dict[str, Any]] = []
    for row in store.corpus().topic_summaries():
        entry: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "question": row["question"],
            "created_at": row["created_at"],
        }
        entry.update({name: 0 for name in COUNTER_KINDS.values()})
        for kind, count in row["counts"].items():
            name = COUNTER_KINDS.get(str(kind))
            if name is not None:
                entry[name] = int(count)
        result.append(entry)
    return result
