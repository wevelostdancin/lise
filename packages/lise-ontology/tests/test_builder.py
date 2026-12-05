"""The ontology builder: local dumps in, one compact index out."""

from __future__ import annotations

from pathlib import Path

import pytest
from lise_ontology.builder import build_ontology
from lise_ontology.schema import SCHEMA_VERSION, open_ontology

from lise.models import ValidationError

FIXTURES = Path(__file__).parent / "fixtures"


def _count(path: Path) -> tuple[int, int]:
    with open_ontology(path) as conn:
        terms = conn.execute("SELECT COUNT(*) FROM ontology_terms").fetchone()[0]
        curies = conn.execute("SELECT COUNT(DISTINCT curie) FROM ontology_terms").fetchone()[0]
    return int(terms), int(curies)


def test_build_indexes_json_tsv_and_obo_sources(ontology_db: Path) -> None:
    terms, curies = _count(ontology_db)
    assert terms >= 14
    assert curies == 13
    with open_ontology(ontology_db) as conn:
        version = conn.execute(
            "SELECT value FROM ontology_meta WHERE key = 'schema_version'"
        ).fetchone()[0]
        labels = {row[0] for row in conn.execute("SELECT label FROM ontology_terms").fetchall()}
    assert int(version) == SCHEMA_VERSION
    assert {"Hep-G2", "ketogenic diet", "3-hydroxybutyric acid"} <= labels


def test_rebuild_is_idempotent(tmp_path: Path) -> None:
    again = tmp_path / "again.db"
    first = build_ontology([FIXTURES / "biomed_terms.json"], again)
    second = build_ontology([FIXTURES / "biomed_terms.json"], again)
    assert second.terms == first.terms
    assert _count(again)[0] == first.terms


def test_obsolete_terms_are_skipped(ontology_db: Path) -> None:
    with open_ontology(ontology_db) as conn:
        curies = {row[0] for row in conn.execute("SELECT curie FROM ontology_terms")}
    assert "TST:0002" not in curies


def test_unknown_source_extension_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "terms.yaml"
    source.write_text("curie: X:1\n")
    with pytest.raises(ValidationError, match="unsupported"):
        build_ontology([source], tmp_path / "out.db")


def test_empty_source_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "empty.json"
    source.write_text('{"ontology": "X", "terms": []}')
    with pytest.raises(ValidationError, match="no terms"):
        build_ontology([source], tmp_path / "out.db")
