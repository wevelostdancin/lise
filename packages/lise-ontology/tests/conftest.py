"""Shared fixtures for the ontology package tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def ontology_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One built database for the whole session; rebuilding costs a few ms."""
    out = tmp_path_factory.mktemp("ontology") / "ontology.db"
    build_ontology(
        [FIXTURES / "biomed_terms.json", FIXTURES / "cell_lines.tsv", FIXTURES / "small.obo"],
        out,
    )
    return out


@pytest.fixture
def grounder(ontology_db: Path) -> Iterator[OntologyGrounder]:
    with OntologyGrounder(ontology_db) as opened:
        yield opened
