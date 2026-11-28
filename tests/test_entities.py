"""Tests for deterministic entity resolution and attachment."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, replace
from typing import Any

import pytest

from lise.kernel import DuplicateKeyError, SqliteKernel
from lise.models import Claim, EntityNode, Paper, ValidationError, canonical_payload
from lise.service import (
    EntityConflictError,
    EntityResolution,
    attach_claim,
    attach_entity,
    attach_paper,
    create_hypothesis,
    link_mention,
    resolve_entity,
)
from lise.store import SqliteCorpusStore
from lise.topics import create_topic, list_topics


def test_attach_entity_creates_then_reuses_by_label(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    first, method = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
    )
    assert method == "label"

    second, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    assert second == first
    assert method == "label"
    assert corpus.names_of_entity(first) == ["p53", "tp53"]


def test_resolve_entity_finds_the_curie_and_reports_the_method(kernel: SqliteKernel) -> None:
    node, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
    )
    assert resolve_entity(kernel, entity_type="gene", label="tp53") == EntityResolution(
        node, "label", ()
    )
    assert resolve_entity(
        kernel, entity_type="gene", label="whatever", curie="hgnc:11998"
    ) == EntityResolution(node, "curie", ())


def test_a_label_and_an_alias_that_point_at_two_nodes_are_a_human_gate(
    kernel: SqliteKernel,
) -> None:
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    p53, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")
    expected = tuple(sorted((tp53, p53)))

    result = resolve_entity(kernel, entity_type="gene", label="TP53", aliases=("p53",))
    assert result.entity_id is None
    assert result.method is None
    assert result.candidates == expected

    with pytest.raises(EntityConflictError) as caught:
        attach_entity(
            kernel,
            EntityNode(type="gene", label="TP53", aliases=("p53",)),
            session_id="s1",
        )
    assert caught.value.candidates == expected


def test_a_curie_that_matches_another_node_is_a_human_gate(kernel: SqliteKernel) -> None:
    tp53, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
    )
    p53, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")

    result = resolve_entity(kernel, entity_type="gene", label="P53", curie="HGNC:11998")
    assert result.entity_id is None
    assert result.method is None
    assert result.candidates == tuple(sorted((tp53, p53)))


def test_a_new_curie_never_merges_into_a_known_label(kernel: SqliteKernel) -> None:
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    with pytest.raises(EntityConflictError) as caught:
        attach_entity(
            kernel,
            EntityNode(type="gene", label="TP53", curie="HGNC:11998"),
            session_id="s1",
        )
    assert caught.value.candidates == (tp53,)


def test_attach_entity_enriches_aliases_without_overwriting_the_label(
    kernel: SqliteKernel,
) -> None:
    node, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
    )
    again, _ = attach_entity(
        kernel,
        EntityNode(type="gene", label="TP53", aliases=("TRP53", "P53")),
        session_id="s1",
    )
    assert again == node
    entity = SqliteCorpusStore(kernel).get(node)
    assert entity is not None
    assert entity.payload["label"] == "TP53"
    assert sorted(entity.payload["aliases"]) == ["TRP53", "p53"]


def test_attach_entity_rolls_back_on_a_name_conflict(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    before = corpus.count(kind="entity")

    with pytest.raises(EntityConflictError):
        attach_entity(
            kernel,
            EntityNode(type="gene", label="BRCA1", aliases=("tp53",)),
            session_id="s1",
        )
    assert corpus.count(kind="entity") == before
    assert corpus.find_entities_by_names("gene", ["brca1"]) == {}


def test_update_payload_can_assign_a_curie_after_the_human_gate(kernel: SqliteKernel) -> None:
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    SqliteCorpusStore(kernel).update_payload(
        node,
        canonical_payload("entity", {"type": "gene", "label": "TP53", "curie": "HGNC:11998"}),
    )
    assert resolve_entity(
        kernel, entity_type="gene", label="whatever", curie="HGNC:11998"
    ) == EntityResolution(node, "curie", ())


def test_attach_entity_is_idempotent_for_a_curie(kernel: SqliteKernel) -> None:
    first, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
    )
    second, method = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", curie="HGNC:11998"), session_id="s1"
    )
    assert second == first
    assert method == "curie"
    assert SqliteCorpusStore(kernel).count(kind="entity") == 1


def test_resolve_entity_refuses_an_unknown_type(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError):
        resolve_entity(kernel, entity_type="starship", label="X")


_QUOTE = "ROCK inhibition raised phagocytosis"


def _paper() -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid="pmid-Paper")


def _claim(paper_id: str) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(812, 812 + len(_QUOTE)),
    )


def _claim_and_hypothesis(kernel: SqliteKernel) -> tuple[str, str]:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    return hypothesis_id, claim_id


def test_link_mention_writes_a_provenanced_mentions_edge(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    node, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    link_mention(kernel, claim_id, node, resolve_method=method, session_id="s1")
    (link,) = kernel.corpus().links_of(claim_id, rel="mentions")
    paper_id = kernel.corpus().get(claim_id).payload["paper_id"]
    assert (link.dst_id, link.resolve_method) == (node, "label")
    assert link.justification == _QUOTE
    assert link.source == paper_id


def test_link_mention_refuses_an_unknown_resolve_method(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    with pytest.raises(ValidationError, match="resolve_method"):
        link_mention(kernel, claim_id, node, resolve_method="vibes", session_id="s1")


def test_link_mention_refuses_a_non_claim_and_a_non_entity(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    with pytest.raises(ValidationError, match="claim"):
        link_mention(kernel, node, node, resolve_method="label", session_id="s1")
    with pytest.raises(ValidationError, match="entity"):
        link_mention(kernel, claim_id, paper_id, resolve_method="label", session_id="s1")


def test_mention_edge_is_versioned(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    link_mention(kernel, claim_id, node, resolve_method="label", session_id="s1")
    link_mention(kernel, claim_id, node, resolve_method="label", session_id="s1")
    link_mention(
        kernel, claim_id, node, resolve_method="label", justification="explicit", session_id="s1"
    )
    versions = kernel.corpus().link_versions(claim_id, node, "mentions")
    assert [link.version for link in versions] == [1, 2]
    assert [link.justification for link in versions] == [_QUOTE, "explicit"]


def test_topic_summaries_count_entities(kernel: SqliteKernel) -> None:
    topic = create_topic(kernel, "Topic")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1", topic_id=topic.id)
    (row,) = [row for row in list_topics(kernel) if row["id"] == topic.id]
    assert row["entities"] == 1


def test_resolve_entity_casefolds_the_type_like_attach_entity(kernel: SqliteKernel) -> None:
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    assert resolve_entity(kernel, entity_type="GENE", label="TP53") == EntityResolution(
        node, "label", ()
    )


def test_link_mention_refuses_a_non_numeric_confidence(kernel: SqliteKernel) -> None:
    _, claim_id = _claim_and_hypothesis(kernel)
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    with pytest.raises(ValidationError, match="confidence"):
        link_mention(
            kernel, claim_id, node, resolve_method="label", confidence="1.0", session_id="s1"
        )


def test_link_mention_refuses_a_retracted_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    retracted = canonical_payload(
        "paper",
        asdict(replace(_paper(), is_retracted=True, retraction_checked_at="2026-02-01T00:00:00Z")),
    )
    SqliteCorpusStore(kernel).update_payload(paper_id, retracted)
    with pytest.raises(ValidationError, match="retracted"):
        link_mention(kernel, claim_id, node, resolve_method="label", session_id="s1")


def test_attach_entity_recovers_from_a_resolution_race(
    kernel: SqliteKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    corpus = kernel.corpus()
    original = corpus.add_entity
    calls = 0

    def racer(kind: str, payload: Mapping[str, Any], **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        # The competing writer stored the node without our alias; it is durable
        # before the error, so the recovery branch can re-resolve it for real.
        slim = {key: value for key, value in payload.items() if key != "aliases"}
        node = original(kind, slim, **kwargs)
        with kernel.locked() as conn:
            conn.commit()
        raise DuplicateKeyError(f"entity {node} already exists")

    monkeypatch.setattr(corpus, "add_entity", racer)
    node, method = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
    )
    monkeypatch.setattr(corpus, "add_entity", original)

    assert calls == 1
    assert method == "label"
    assert SqliteCorpusStore(kernel).names_of_entity(node) == ["p53", "tp53"]
    assert SqliteCorpusStore(kernel).count(kind="entity") == 1
