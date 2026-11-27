"""Tests for deterministic mention extraction over claim quotes."""

from __future__ import annotations

from dataclasses import asdict, replace

import pytest

from lise.extract import MIN_MENTION_NAME_CHARS, MentionScope, extract_mentions
from lise.kernel import SqliteKernel
from lise.models import Claim, EntityNode, Paper, ValidationError, canonical_payload
from lise.service import attach_claim, attach_entity, attach_paper
from lise.store import SqliteCorpusStore

_QUOTE = "ROCK inhibition raised phagocytosis in TP53-mutant cells"


def _paper(pmid: str = "pmid-1") -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid=pmid)


def _claim(paper_id: str, quote: str = _QUOTE) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(0, len(quote)),
    )


def _mention_targets(kernel: SqliteKernel, claim_id: str) -> set[str]:
    return {link.dst_id for link in kernel.corpus().links_of(claim_id, rel="mentions")}


def test_extract_mentions_matches_labels_and_aliases(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    tp53, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
    )
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-1")

    assert _mention_targets(kernel, claim_id) == {tp53, rock}
    assert (report.claims_scanned, report.mentions_written, report.mentions_existing) == (1, 2, 0)
    links = kernel.corpus().links_of(claim_id, rel="mentions")
    assert {link.justification for link in links} == {_QUOTE}
    assert {link.source for link in links} == {paper_id}
    assert {link.resolve_method for link in links} == {"alias"}
    assert {link.run_id for link in links} == {"run-1"}


def test_extract_mentions_refuses_substrings_and_short_aliases(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, quote="IL6R signaling and IL-6 in TP53A cells"), session_id="s1"
    )
    attach_entity(kernel, EntityNode(type="gene", label="IL6"), session_id="s1")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    short, _ = attach_entity(
        kernel, EntityNode(type="protein", label="interleukin", aliases=("IL",)), session_id="s1"
    )

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.mentions_written == 0
    assert report.skipped == ()
    assert short not in _mention_targets(kernel, claim_id)
    assert MIN_MENTION_NAME_CHARS == 3


def test_extract_mentions_prefers_the_longest_bounded_name(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, quote="IL-6R binds IL-6 but TP53 stays TP53"), session_id="s1"
    )
    il6, _ = attach_entity(kernel, EntityNode(type="protein", label="IL-6"), session_id="s1")
    il6r, _ = attach_entity(kernel, EntityNode(type="protein", label="IL-6R"), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    p53, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")

    extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == {il6, il6r, tp53}
    assert p53 not in _mention_targets(kernel, claim_id)


def test_a_name_shared_by_two_types_is_a_human_gate(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id, quote="TP53 is discussed"), session_id="s1")
    gene, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    disease, _ = attach_entity(kernel, EntityNode(type="disease", label="TP53"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.mentions_written == 0
    assert report.ambiguous == (
        {
            "claim_id": claim_id,
            "name": "tp53",
            "candidates": list(sorted((gene, disease))),
        },
    )


def test_extract_mentions_is_idempotent_across_runs(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    first = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-1")
    second = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-2")

    assert (first.mentions_written, first.mentions_existing) == (1, 0)
    assert (second.mentions_written, second.mentions_existing) == (0, 1)
    versions = kernel.corpus().link_versions(claim_id, tp53, "mentions")
    assert [link.version for link in versions] == [1]
    assert versions[0].run_id == "run-1"
    actions = [row["action"] for row in kernel.audit_page(20)]
    assert actions.count("extract_mentions") == 2


def test_extract_mentions_skips_a_retracted_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    retracted = canonical_payload(
        "paper",
        asdict(replace(_paper(), is_retracted=True, retraction_checked_at="2026-02-01T00:00:00Z")),
    )
    SqliteCorpusStore(kernel).update_payload(paper_id, retracted)

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.claims_scanned == 1
    assert report.skipped == ({"claim_id": claim_id, "reason": "retracted paper"},)


def test_extract_mentions_does_not_leak_across_scopes(kernel: SqliteKernel) -> None:
    first_paper = attach_paper(kernel, _paper("pmid-1"), session_id="s1")
    first_claim = attach_claim(kernel, _claim(first_paper), session_id="s1")
    second_paper = attach_paper(kernel, _paper("pmid-2"), session_id="s2")
    second_claim = attach_claim(kernel, _claim(second_paper), session_id="s2")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, first_claim) != set()
    assert _mention_targets(kernel, second_claim) == set()
    assert report.claims_scanned == 1


def test_extract_mentions_covers_a_synthetic_corpus(kernel: SqliteKernel) -> None:
    paper = attach_paper(kernel, _paper(), session_id="s1")
    first = attach_claim(kernel, _claim(paper, quote="TP53 and ROCK"), session_id="s1")
    second = attach_claim(kernel, _claim(paper, quote="ROCK only"), session_id="s1")
    third = attach_claim(kernel, _claim(paper, quote="nothing here"), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert report.claims_scanned == 3
    assert report.mentions_written == 3
    assert _mention_targets(kernel, first) == {tp53, rock}
    assert _mention_targets(kernel, second) == {rock}
    assert _mention_targets(kernel, third) == set()


def test_mention_scope_refuses_two_scopes(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="one scope"):
        MentionScope(session_id="s1", topic_id="t1")
