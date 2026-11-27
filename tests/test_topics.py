"""Research topics aggregating sessions and their corpus (spec §4.1).

A topic is the stable shell around a series of sessions on one question. Its
corpus is the union of the corpora of the sessions attached to it plus the
entities attached to the topic directly. The topic is optional: a one-off
session keeps working without one.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from atlas.kernel import SqliteKernel
from atlas.store import SqliteCorpusStore
from atlas.topics import (
    FACT_TOPIC,
    Topic,
    create_topic,
    get_topic,
    list_topics,
    set_session_topic,
    set_topic_summary,
    topic_corpus,
)


def _paper(title: str = "Single-cell RNA-seq of maize roots") -> dict[str, Any]:
    return {
        "title": title,
        "authors": ["Li, Q.", "Smith, J."],
        "year": 2024,
        "abstract": "We profile root cells across a drought time course.",
        "pmid": "12345678",
        "doi": "10.1000/xyz",
        "source": "pubmed",
    }


def _claim() -> dict[str, Any]:
    return {
        "text": "Maize roots induce suberin biosynthesis under drought",
        "paper_id": "paper-1",
        "locator": "section:Results#p3",
        "quote": "suberin biosynthesis genes were induced 4-fold",
    }


def _fact_versions(kernel: SqliteKernel, session_id: str, kind: str = FACT_TOPIC) -> list[Any]:
    """Every stored revision of one session fact, oldest first."""
    with kernel.locked() as conn:
        rows = conn.execute(
            "SELECT payload FROM session_facts"
            " WHERE session_id = ? AND kind = ? ORDER BY revision",
            (session_id, kind),
        ).fetchall()
    return [json.loads(str(row["payload"])) for row in rows]


def test_create_topic_and_attach_session(kernel: SqliteKernel) -> None:
    topic = create_topic(
        kernel,
        "Maize drought response",
        "Which maize root genes answer drought?",
    )

    assert len(topic.id) == 32
    assert topic.title == "Maize drought response"
    assert topic.question == "Which maize root genes answer drought?"
    assert topic.created_at
    assert get_topic(kernel, topic.id) == topic
    assert get_topic(kernel, "no-such-topic") is None

    set_session_topic(kernel, "s1", topic.id)

    assert _fact_versions(kernel, "s1") == [{"topic_id": topic.id}]

    listed = list_topics(kernel)
    assert [item["id"] for item in listed] == [topic.id]
    assert listed[0]["title"] == "Maize drought response"
    assert listed[0]["counts"] == {
        "papers": 0,
        "claims": 0,
        "algorithms": 0,
        "hypotheses": 0,
    }

    # A nameless thread could not be listed, so it is refused up front.
    with pytest.raises(ValueError):
        create_topic(kernel, "   ")

    # An unknown topic is never silently attached.
    with pytest.raises(ValueError):
        set_session_topic(kernel, "s1", "no-such-topic")

    # The fact is append-only: re-attaching keeps the previous revision and the
    # latest one wins.
    other = create_topic(kernel, "Rice roots")
    set_session_topic(kernel, "s1", other.id)
    assert _fact_versions(kernel, "s1") == [
        {"topic_id": topic.id},
        {"topic_id": other.id},
    ]

    # A topic with no sessions counts zero, and a malformed (hand-edited) fact
    # never breaks the listing.
    kernel.set_fact("s2", FACT_TOPIC, "not-json")  # type: ignore[arg-type]
    assert [item["counts"] for item in list_topics(kernel)] == [
        {"papers": 0, "claims": 0, "algorithms": 0, "hypotheses": 0},
        {"papers": 0, "claims": 0, "algorithms": 0, "hypotheses": 0},
    ]


def test_topic_corpus_unions_session_attachments(
    kernel: SqliteKernel, store: SqliteCorpusStore
) -> None:
    topic = create_topic(kernel, "Maize drought response")
    set_session_topic(kernel, "s1", topic.id)
    set_session_topic(kernel, "s2", topic.id)

    paper = store.add_entity("paper", _paper(), session_id="s1")
    claim = store.add_entity("claim", _claim(), session_id="s2")
    direct = store.add_entity(
        "hypothesis",
        {"text": "Suberin biosynthesis protects roots from drought"},
        topic_id=topic.id,
    )
    # An entity attached by a session of the topic AND directly to the topic
    # belongs to the topic once.
    both = store.add_entity(
        "algorithm",
        {
            "name": "drought_score",
            "description": "Score cells by suberin gene expression",
            "session_id": "s1",
            "artifact_path": "runs/s1/drought_score.py",
            "sha256": "a" * 64,
        },
        topic_id=topic.id,
        session_id="s1",
    )
    foreign = store.add_entity("paper", _paper("Rice panicle development"), session_id="s3")

    found = topic_corpus(store, kernel, topic.id)

    assert [entity.id for entity in found] == [paper, claim, direct, both]
    assert foreign not in [entity.id for entity in found]
    assert topic_corpus(store, kernel, "no-such-topic") == []

    # An entity attached later by a session of the topic joins the same corpus.
    late = store.add_entity("paper", _paper("Late paper"), session_id="s2")
    assert late in [entity.id for entity in topic_corpus(store, kernel, topic.id)]


def test_topic_counters_and_summary(kernel: SqliteKernel, store: SqliteCorpusStore) -> None:
    topic = create_topic(kernel, "Maize drought", "Which genes?")
    set_session_topic(kernel, "s1", topic.id)
    set_session_topic(kernel, "s2", topic.id)

    store.add_entity("paper", _paper(), session_id="s1")
    store.add_entity("claim", _claim(), session_id="s2")
    store.add_entity(
        "algorithm",
        {
            "name": "drought_score",
            "description": "Score cells by suberin gene expression",
            "session_id": "s1",
            "artifact_path": "runs/s1/drought_score.py",
            "sha256": "a" * 64,
        },
        topic_id=topic.id,
    )
    store.add_entity(
        "hypothesis",
        {"text": "Suberin biosynthesis protects roots from drought"},
        topic_id=topic.id,
    )

    listed = list_topics(kernel)
    assert len(listed) == 1
    assert listed[0]["counts"] == {
        "papers": 1,
        "claims": 1,
        "algorithms": 1,
        "hypotheses": 1,
    }
    assert listed[0]["summary"] == ""

    set_topic_summary(kernel, topic.id, "Kept the verified drought-response claims")
    stored = get_topic(kernel, topic.id)
    assert stored is not None
    assert stored == Topic(
        id=topic.id,
        title=topic.title,
        question=topic.question,
        created_at=topic.created_at,
        summary="Kept the verified drought-response claims",
    )
    assert list_topics(kernel)[0]["summary"] == "Kept the verified drought-response claims"
