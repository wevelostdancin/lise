"""Tests for the curated condition vocabulary and how it reaches the corpus."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise.cli import main
from lise.kernel import SqliteKernel
from lise.models import Claim, EntityNode, Paper, ValidationError
from lise.resolve import corpus_conflicts
from lise.service import attach_claim, attach_entity, attach_paper, resolve_entity
from lise.vocabulary import condition_vocabulary, seed_conditions

_FACETS: dict[str, str] = {
    "system": "CD-1 nude mice with tumour xenografts",
    "outcome": "tumour volume",
    "outcome_class": "tumor_burden",
    "study_type": "in_vivo",
    "sample_size": "n = 8 per group",
}


def _paper(kernel: SqliteKernel, tag: str) -> str:
    return attach_paper(
        kernel,
        Paper(
            title=f"paper {tag}",
            authors=("Doe J",),
            year=2024,
            pmid=f"pmid-vocab-{tag}",
            published_at="2024-01-01",
        ),
        session_id="vocab",
    )


def _claim(
    kernel: SqliteKernel,
    paper_id: str,
    *,
    intervention: str,
    direction: str,
    quote: str,
) -> str:
    return attach_claim(
        kernel,
        Claim(
            text=f"{intervention}: {direction}",
            paper_id=paper_id,
            locator="Results 1",
            quote=quote,
            quote_offsets=(100, 100 + len(quote)),
            facets={
                **_FACETS,
                "intervention": intervention,
                "direction": direction,
            },
        ),
        session_id="vocab",
        require_artifact=False,
    )


def test_the_artifact_carries_the_comparators_and_the_diet_forms() -> None:
    entries = {entry.label: entry for entry in condition_vocabulary()}
    assert set(entries) == {"standard diet", "vehicle", "placebo", "ketogenic diet"}
    standard = entries["standard diet"]
    assert "SD-UR" in standard.aliases
    assert "normal diet" in standard.aliases
    assert "standard rodent chow" in standard.aliases
    ketogenic = entries["ketogenic diet"]
    assert {"ketogenic diets", "KetoCal", "HFKD", "VLCKD"} <= set(ketogenic.aliases)
    assert all(entry.note for entry in entries.values())


def test_seeding_creates_the_comparators_and_enriches_an_existing_diet_node(
    kernel: SqliteKernel,
) -> None:
    diet_id, _ = attach_entity(
        kernel,
        EntityNode(type="chemical", label="ketogenic diet", aliases=("KD",)),
        session_id="vocab",
    )
    report = seed_conditions(kernel, session_id="vocab")
    assert report["conditions"] == 4
    assert report["new_entities"] == 3
    corpus = kernel.corpus()
    names = set(corpus.names_of_entity(diet_id))
    assert {"ketocal", "hfkd", "vlckd", "ketogenic diets"} <= names
    assert corpus.get(diet_id).payload["label"] == "ketogenic diet"
    resolution = resolve_entity(kernel, entity_type="concept", label="normal diet")
    assert resolution.entity_id is not None
    assert resolution.method == "alias"


def test_seeding_twice_writes_nothing_new(kernel: SqliteKernel) -> None:
    first = seed_conditions(kernel, session_id="vocab")
    before = kernel.corpus().count(kind="entity")
    aliases_before = {
        node.id: tuple(node.payload["aliases"])
        for node in kernel.corpus().page(kind="entity", limit=100)
    }
    second = seed_conditions(kernel, session_id="vocab")
    assert first["new_entities"] == 4
    assert second["new_entities"] == 0
    assert kernel.corpus().count(kind="entity") == before
    aliases_after = {
        node.id: tuple(node.payload["aliases"])
        for node in kernel.corpus().page(kind="entity", limit=100)
    }
    assert aliases_after == aliases_before


def test_seeding_needs_a_session(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError):
        seed_conditions(kernel, session_id="  ")


def test_standard_diet_spellings_compare_before_they_are_named(kernel: SqliteKernel) -> None:
    first = _paper(kernel, "a")
    second = _paper(kernel, "b")
    _claim(
        kernel,
        first,
        intervention="ketogenic diet versus standard diet",
        direction="decrease",
        quote="Tumour volume fell on the ketogenic diet against the standard diet.",
    )
    _claim(
        kernel,
        second,
        intervention="ketogenic diet versus normal diet",
        direction="increase",
        quote="Tumour volume rose on the ketogenic diet against the normal diet.",
    )
    assert corpus_conflicts(kernel)["pairs"] == []

    seed_conditions(kernel, session_id="vocab")

    pairs = corpus_conflicts(kernel)["pairs"]
    assert [pair["verdict"] for pair in pairs] == ["contradiction"]
    assert pairs[0]["basis"] == "outcome_class"


def test_plural_spelling_matches_the_singular_arm(kernel: SqliteKernel) -> None:
    first = _paper(kernel, "c")
    second = _paper(kernel, "d")
    _claim(
        kernel,
        first,
        intervention="ketogenic diets versus vehicle",
        direction="decrease",
        quote="Tumour volume fell on ketogenic diets against vehicle.",
    )
    _claim(
        kernel,
        second,
        intervention="ketogenic diet versus vehicle",
        direction="increase",
        quote="Tumour volume rose on the ketogenic diet against vehicle.",
    )
    seed_conditions(kernel, session_id="vocab")
    pairs = corpus_conflicts(kernel)["pairs"]
    assert [pair["verdict"] for pair in pairs] == ["contradiction"]


def test_cli_seeds_the_vocabulary_and_is_idempotent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "vocab.db"
    with SqliteKernel(db) as kernel:
        assert kernel.corpus().count(kind="entity") == 0
    assert main(["seed-conditions", "--db", str(db), "--session", "vocab"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["conditions"] == 4
    assert first["new_entities"] == 4
    assert main(["seed-conditions", "--db", str(db), "--session", "vocab"]) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["new_entities"] == 0
    assert second["entities"] == first["entities"]
