"""Transports read frozen bytes only; no transport ever calls the network."""

from __future__ import annotations

from pathlib import Path

import pytest

from lise_bio.transport import (
    BioTransport,
    DirectoryTransport,
    MappingTransport,
    fixture_root,
)


def test_directory_transport_reads_one_fixture(tmp_path: Path) -> None:
    path = tmp_path / "uniprot" / "UniProt_P23804.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"source_db":"uniprot"}')
    assert DirectoryTransport(tmp_path).fetch("uniprot", "UniProt:P23804") == (
        b'{"source_db":"uniprot"}'
    )


def test_directory_transport_missing_file_raises_lookup(tmp_path: Path) -> None:
    with pytest.raises(LookupError):
        DirectoryTransport(tmp_path).fetch("uniprot", "UniProt:P23804")


@pytest.mark.parametrize("source_db", ["../etc", "uniprot/../x", ""])
def test_directory_transport_refuses_unsafe_source_db(tmp_path: Path, source_db: str) -> None:
    with pytest.raises(ValueError):
        DirectoryTransport(tmp_path).fetch(source_db, "UniProt:P23804")


def test_directory_transport_refuses_traversal_in_curie(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        DirectoryTransport(tmp_path).fetch("uniprot", "../../secret")


def test_mapping_transport_reads_and_misses() -> None:
    t = MappingTransport({("uniprot", "UniProt:P23804"): b"raw"})
    assert t.fetch("uniprot", "UniProt:P23804") == b"raw"
    with pytest.raises(LookupError):
        t.fetch("uniprot", "UniProt:Q00987")


def test_both_transports_satisfy_the_protocol(tmp_path: Path) -> None:
    assert isinstance(DirectoryTransport(tmp_path), BioTransport)
    assert isinstance(MappingTransport({}), BioTransport)


def test_fixture_root_points_inside_the_package() -> None:
    assert fixture_root().name == "fixtures"
