"""Tests for deterministic entity resolution and attachment."""

from __future__ import annotations

import pytest

from lise.kernel import SqliteKernel
from lise.models import EntityNode, ValidationError, canonical_payload
from lise.service import (
    EntityConflictError,
    EntityResolution,
    attach_entity,
    resolve_entity,
)
from lise.store import SqliteCorpusStore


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
