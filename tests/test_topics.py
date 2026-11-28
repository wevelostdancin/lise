"""Tests for durable topics and their corpus views."""

from __future__ import annotations

from lise.kernel import SqliteKernel
from lise.models import Claim, Method, Paper
from lise.service import attach_claim, attach_method, attach_paper
from lise.store import SqliteCorpusStore
from lise.topics import create_topic, get_topic, list_topics, set_session_topic, topic_corpus

_QUOTE = "quoted span"


def _paper(title: str = "Paper") -> Paper:
    return Paper(title=title, authors=("Doe J",), year=2026, pmid=f"pmid-{title}")


def _claim(paper_id: str) -> Claim:
    return Claim(
        text="A claim",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(100, 100 + len(_QUOTE)),
    )


def test_create_and_get_topic(kernel: SqliteKernel) -> None:
    topic = create_topic(kernel, "Topic", "Does it work?")
    assert topic.title == "Topic"
    assert topic.question == "Does it work?"
    assert topic.id and topic.created_at

    loaded = get_topic(kernel, topic.id)
    assert loaded == topic
    assert get_topic(kernel, "missing") is None


def test_create_topic_empty_title_raises(kernel: SqliteKernel) -> None:
    try:
        create_topic(kernel, "   ")
    except ValueError:
        pass
    else:
        raise AssertionError("an empty topic title must be rejected")


def test_set_session_topic_unknown_topic_raises(kernel: SqliteKernel) -> None:
    try:
        set_session_topic(kernel, "s1", "missing")
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown topic must be rejected")


def test_topic_corpus_merges_session_and_topic_without_duplicates(
    kernel: SqliteKernel,
) -> None:
    topic = create_topic(kernel, "Topic")
    set_session_topic(kernel, "s1", topic.id)

    shared = attach_paper(kernel, _paper("Shared"), session_id="s1", topic_id=topic.id)
    session_only = attach_claim(kernel, _claim(shared), session_id="s1", require_artifact=False)
    topic_only = attach_paper(kernel, _paper("Topic only"), session_id="s2", topic_id=topic.id)
    attach_paper(kernel, _paper("Other"), session_id="s3", topic_id="other")

    entities = topic_corpus(SqliteCorpusStore(kernel), kernel, topic.id)
    assert len(entities) == 3
    assert {entity.id for entity in entities} == {shared, session_only, topic_only}
    assert [entity.created_at for entity in entities] == sorted(
        entity.created_at for entity in entities
    )


def test_list_topics_counts_topic_and_session_entities(kernel: SqliteKernel) -> None:
    first = create_topic(kernel, "First", "q1")
    second = create_topic(kernel, "Second")
    set_session_topic(kernel, "s1", first.id)

    paper = attach_paper(kernel, _paper("P1"), session_id="s1", topic_id=first.id)
    attach_claim(kernel, _claim(paper), session_id="s1", require_artifact=False)
    attach_method(kernel, Method("A protocol", paper, "p.2"), session_id="s2", topic_id=first.id)
    attach_paper(kernel, _paper("P2"), session_id="s2", topic_id=second.id)

    rows = {row["id"]: row for row in list_topics(kernel)}
    assert set(rows) == {first.id, second.id}
    assert {key: rows[first.id][key] for key in ("papers", "claims", "methods", "hypotheses")} == {
        "papers": 1,
        "claims": 1,
        "methods": 1,
        "hypotheses": 0,
    }
    assert rows[second.id]["papers"] == 1
    assert rows[first.id]["title"] == "First"
    assert rows[first.id]["question"] == "q1"
    assert rows[first.id]["created_at"] == first.created_at


def test_latest_session_fact_decides_topic_membership(kernel: SqliteKernel) -> None:
    first = create_topic(kernel, "First")
    second = create_topic(kernel, "Second")
    set_session_topic(kernel, "s1", first.id)
    paper = attach_paper(kernel, _paper(), session_id="s1")
    attach_claim(kernel, _claim(paper), session_id="s1", require_artifact=False)

    before = {row["id"]: row for row in list_topics(kernel)}
    assert before[first.id]["claims"] == 1

    set_session_topic(kernel, "s1", second.id)
    after = {row["id"]: row for row in list_topics(kernel)}
    assert after[first.id]["claims"] == 0
    assert after[second.id]["claims"] == 1


def test_topic_counts_handle_tagged_and_bound_entities_once(kernel: SqliteKernel) -> None:
    first = create_topic(kernel, "First")
    second = create_topic(kernel, "Second")
    set_session_topic(kernel, "bound", first.id)
    set_session_topic(kernel, "other", second.id)

    # session-bound only: counted through the binding
    for index in range(3):
        attach_paper(kernel, _paper(f"bound {index}"), session_id="bound")
    # tagged only: counted through the tag
    for index in range(2):
        attach_paper(kernel, _paper(f"tagged {index}"), session_id="loose", topic_id=first.id)
    # tagged and bound to the same topic: must be counted once
    attach_paper(kernel, _paper("both"), session_id="bound", topic_id=first.id)
    # tagged with the first topic, session bound to the second: counted in both
    attach_paper(kernel, _paper("cross"), session_id="other", topic_id=first.id)

    rows = {row["id"]: row for row in list_topics(kernel)}
    assert rows[first.id]["papers"] == 7
    assert rows[second.id]["papers"] == 1
