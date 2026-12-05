"""The ontology builder: local dumps in, one compact index out."""

from __future__ import annotations

import json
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


def test_json_string_synonyms_are_one_synonym(tmp_path: Path) -> None:
    source = tmp_path / "string-synonyms.json"
    source.write_text(
        json.dumps(
            {"ontology": "X", "terms": [{"curie": "X:1", "label": "alpha", "synonyms": "beta"}]}
        )
    )
    out = tmp_path / "out.db"
    report = build_ontology([source], out)
    assert report.terms == 2
    with open_ontology(out) as conn:
        forms = {row[0] for row in conn.execute("SELECT form FROM ontology_terms")}
    assert forms == {"alpha", "beta"}


def test_tsv_row_with_an_extra_field_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "extra.tsv"
    source.write_text("curie\tlabel\tsynonyms\nX:1\talpha\tbeta\textra-column\n")
    with pytest.raises(ValidationError, match="fields"):
        build_ontology([source], tmp_path / "out.db")


def test_obo_typedef_does_not_hijack_a_term(tmp_path: Path) -> None:
    source = tmp_path / "typed.obo"
    source.write_text(
        "ontology: tst\n\n[Term]\nid: TST:1\nname: first\n"
        "[Typedef]\nid: part_of\nname: part of\n\n[Term]\nid: TST:2\nname: second\n"
    )
    out = tmp_path / "out.db"
    build_ontology([source], out)
    with open_ontology(out) as conn:
        rows = {
            row[0]: row[1]
            for row in conn.execute("SELECT curie, label FROM ontology_terms").fetchall()
        }
    assert rows == {"TST:1": "first", "TST:2": "second"}


def test_failed_build_leaves_no_partial_file(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"ontology": "X", "terms": [{"curie": "X:1", "label": "alpha"}]}))
    bad = tmp_path / "bad.yaml"
    bad.write_text("not: supported")
    out = tmp_path / "out.db"
    with pytest.raises(ValidationError, match="unsupported"):
        build_ontology([good, bad], out)
    assert not out.exists()
    assert list(tmp_path.glob("*.partial")) == []


def test_failed_write_removes_the_partial_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import lise_ontology.builder as builder

    source = tmp_path / "terms.json"
    source.write_text(json.dumps({"ontology": "X", "terms": [{"curie": "X:1", "label": "a"}]}))
    out = tmp_path / "out.db"

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(builder, "_write_index", boom)
    with pytest.raises(RuntimeError):
        builder.build_ontology([source], out)
    assert not out.exists()
    assert list(tmp_path.glob("*.partial")) == []
