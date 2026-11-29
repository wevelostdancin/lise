"""Tests for ontology grounding: artifact loading, proposal and identity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise import service
from lise.grounding import load_terms, propose
from lise.kernel import SqliteKernel
from lise.models import EntityNode, ValidationError


def _artifact(path: Path, rows: list[dict[str, str]]) -> Path:
    path.write_text(json.dumps({"version": 1, "terms": rows}), encoding="utf-8")
    return path


def _entity(kernel: SqliteKernel, label: str, aliases: tuple[str, ...] = ()) -> str:
    entity_id, _ = service.attach_entity(
        kernel, EntityNode(type="concept", label=label, aliases=aliases), session_id="s1"
    )
    return entity_id


def test_load_terms_folds_names(tmp_path: Path) -> None:
    path = _artifact(
        tmp_path / "terms.json",
        [
            {
                "name": "High-Density Lipoprotein",
                "curie": "CHEBI:39025",
                "label": "high-density lipoprotein",
                "ontology": "chebi",
            }
        ],
    )

    terms = load_terms(path)

    assert terms["high density lipoprotein"].curie == "CHEBI:39025"


def test_load_terms_drops_a_name_two_ontologies_dispute(tmp_path: Path) -> None:
    path = _artifact(
        tmp_path / "terms.json",
        [
            {"name": "KD", "curie": "CHEBI:1", "label": "ketogenic diet", "ontology": "chebi"},
            {"name": "KD", "curie": "MONDO:2", "label": "kidney disease", "ontology": "mondo"},
        ],
    )

    assert load_terms(path) == {}


def test_load_terms_rejects_a_broken_artifact(tmp_path: Path) -> None:
    path = tmp_path / "terms.json"
    path.write_text("{}", encoding="utf-8")

    with pytest.raises(ValidationError, match="terms"):
        load_terms(path)


def test_propose_needs_one_term(tmp_path: Path) -> None:
    path = _artifact(
        tmp_path / "terms.json",
        [
            {
                "name": "HDL-cholesterol",
                "curie": "CHEBI:39025",
                "label": "high-density lipoprotein",
                "ontology": "chebi",
            },
            {
                "name": "high density lipoprotein",
                "curie": "CHEBI:39025",
                "label": "high-density lipoprotein",
                "ontology": "chebi",
            },
            {
                "name": "ketogenic diet",
                "curie": "FOODON:1",
                "label": "ketogenic diet",
                "ontology": "foodon",
            },
        ],
    )
    terms = load_terms(path)

    term, status = propose(["HDL-cholesterol", "high density lipoprotein"], terms)
    assert (status, term.curie if term else None) == ("matched", "CHEBI:39025")
    assert propose(["nothing known"], terms) == (None, "unmatched")
    assert propose(["HDL-cholesterol", "ketogenic diet"], terms) == (None, "ambiguous")


def test_ground_entity_sets_the_curie_once(kernel: SqliteKernel) -> None:
    entity_id = _entity(kernel, "HDL-cholesterol")

    result = service.ground_entity(kernel, entity_id, "CHEBI:39025", session_id="s1")

    assert result["status"] == "grounded"
    stored = kernel.corpus().get(entity_id)
    assert stored.payload["curie"] == "CHEBI:39025"
    assert kernel.corpus().find_by_dedupe_key("entity:concept:CHEBI:39025").id == entity_id
    again = service.ground_entity(kernel, entity_id, "CHEBI:39025", session_id="s1")
    assert again["status"] == "already"
    with pytest.raises(ValidationError, match="not a rename"):
        service.ground_entity(kernel, entity_id, "CHEBI:1", session_id="s1")


def test_ground_entity_refuses_a_curie_owned_by_another_node(kernel: SqliteKernel) -> None:
    first = _entity(kernel, "ketogenic diet")
    second = _entity(kernel, "ketone bodies")
    service.ground_entity(kernel, first, "CHEBI:1", session_id="s1")

    with pytest.raises(service.EntityConflictError, match="already belongs"):
        service.ground_entity(kernel, second, "CHEBI:1", session_id="s1")


def test_ground_entity_refuses_a_non_entity(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="not an entity"):
        service.ground_entity(kernel, "missing", "CHEBI:1", session_id="s1")


def test_grounding_lets_a_new_spelling_merge(kernel: SqliteKernel) -> None:
    entity_id = _entity(kernel, "HDL-cholesterol")
    service.ground_entity(kernel, entity_id, "CHEBI:39025", session_id="s1")

    merged, method = service.attach_entity(
        kernel,
        EntityNode(type="concept", label="high density lipoprotein", curie="CHEBI:39025"),
        session_id="s1",
    )

    assert (merged, method) == (entity_id, "curie")
    assert "high density lipoprotein" in kernel.corpus().names_of_entity(entity_id)
