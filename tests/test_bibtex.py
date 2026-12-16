"""Tests for BibTeX rendering and export of stored papers."""

from __future__ import annotations

import re
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lise.bibtex import export_bibtex, render_bibtex
from lise.kernel import SqliteKernel
from lise.store import SqliteCorpusStore


def _paper(**overrides: Any) -> dict[str, Any]:
    """A valid paper payload with overridable fields."""
    payload: dict[str, Any] = {
        "title": "A Study",
        "authors": ["Ada Lovelace", "Grace Hopper"],
        "year": 2024,
        "pmid": "123",
        "doi": "10.1/example",
    }
    payload.update(overrides)
    return payload


def test_render_three_papers() -> None:
    papers = [
        _paper(title="First", authors=["A"], year=2001, pmid="1", doi="10.1/a"),
        _paper(title="Second", authors=["B", "C"], year=2002, pmid="2", doi="10.1/b"),
        _paper(title="Third", authors=["D"], year=2003, pmid="3", doi="10.1/c"),
    ]
    text = render_bibtex(papers)
    assert text.count("@article{") == 3
    assert "@article{pmid1," in text
    assert "@article{pmid2," in text
    assert "@article{pmid3," in text
    assert "  title = {First}," in text
    assert "  author = {A}," in text
    assert "  author = {B and C}," in text
    assert "  year = {2001}," in text
    assert "  pmid = {1}," in text
    assert "  doi = {10.1/a}," in text


def test_render_key_uses_pmid() -> None:
    text = render_bibtex([_paper(pmid="42")])
    assert "@article{pmid42," in text
    assert "paper1" not in text


def test_render_key_without_pmid_uses_index() -> None:
    text = render_bibtex([_paper(pmid=None, doi="10.1/x"), _paper(pmid=None, doi="10.1/y")])
    assert "@article{paper1," in text
    assert "@article{paper2," in text
    assert "pmid" not in text


def test_render_collision_adds_suffix() -> None:
    text = render_bibtex([_paper(pmid="7"), _paper(pmid="7"), _paper(pmid="7")])
    assert "@article{pmid7," in text
    assert "@article{pmid7_2," in text
    assert "@article{pmid7_3," in text


def test_render_escapes_braces_and_newlines() -> None:
    text = render_bibtex([_paper(title="A {Braced}\nTitle\r\nMore")])
    assert "  title = {A (Braced) Title More}," in text
    assert "{Braced}" not in text


@given(
    st.lists(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789", max_size=4), min_size=1, max_size=6
    )
)
def test_render_bibtex_keys_are_unique(pmids: list[str]) -> None:
    papers = [_paper(pmid=pmid or None, title="T") for pmid in pmids]
    text = render_bibtex(papers)
    keys = re.findall(r"^@article\{([^,]+),$", text, re.MULTILINE)
    assert len(keys) == len(papers)
    assert len(keys) == len(set(keys))


def test_render_empty_returns_empty_string() -> None:
    assert render_bibtex([]) == ""


def test_export_by_topic(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    corpus.add_entity("paper", _paper(pmid="77"), topic_id="topic-1", session_id="session-1")
    text = export_bibtex(corpus, topic_id="topic-1")
    assert "@article{pmid77," in text
    assert "  title = {A Study}," in text


def test_export_respects_limit(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    corpus.add_entity("paper", _paper(title="First", pmid="1"), topic_id="topic-1")
    corpus.add_entity("paper", _paper(title="Second", pmid="2"), topic_id="topic-1")
    text = export_bibtex(corpus, topic_id="topic-1", limit=1)
    assert text.count("@article{") == 1
    assert "@article{pmid1," in text
    assert "@article{pmid2," not in text
    with pytest.raises(ValueError, match="no papers in topic"):
        export_bibtex(corpus, topic_id="topic-1", limit=0)


def test_export_by_session_filters_out_other_kinds(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    paper_id = corpus.add_entity(
        "paper", _paper(pmid="88"), topic_id="topic-1", session_id="session-1"
    )
    quote = "The result is clear."
    corpus.add_entity(
        "claim",
        {
            "text": "The result is clear.",
            "paper_id": paper_id,
            "locator": "p. 1",
            "quote": quote,
            "quote_offsets": [0, len(quote)],
        },
        session_id="session-1",
    )
    text = export_bibtex(corpus, session_id="session-1")
    assert text.count("@article{") == 1
    assert "@article{pmid88," in text


def test_export_without_scope_raises(kernel: SqliteKernel) -> None:
    with pytest.raises(ValueError, match="needs a topic_id, a session_id or a paper pool"):
        export_bibtex(SqliteCorpusStore(kernel))


def test_export_empty_topic_raises(kernel: SqliteKernel) -> None:
    with pytest.raises(ValueError, match="no papers in topic"):
        export_bibtex(SqliteCorpusStore(kernel), topic_id="missing")


def test_export_empty_session_raises(kernel: SqliteKernel) -> None:
    with pytest.raises(ValueError, match="no papers in session"):
        export_bibtex(SqliteCorpusStore(kernel), session_id="missing")


def test_export_includes_session_bound_papers(kernel: SqliteKernel) -> None:
    from lise.models import Paper
    from lise.service import attach_paper
    from lise.topics import create_topic, set_session_topic

    topic = create_topic(kernel, "Bound")
    set_session_topic(kernel, "s1", topic.id)
    attach_paper(kernel, Paper("Bound", ("A",), 2024, pmid="500"), session_id="s1")
    text = export_bibtex(kernel.corpus(), topic_id=topic.id)
    assert "@article{pmid500," in text
