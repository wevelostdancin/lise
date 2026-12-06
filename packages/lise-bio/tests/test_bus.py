"""The bus: licence gate, cache re-verification, artifact-backed facts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from lise.artifacts import ArtifactStore, InMemoryArtifactStore
from lise.models import ValidationError
from lise_bio.adapters.structure import StructureAdapter
from lise_bio.adapters.uniprot import UniProtAdapter
from lise_bio.bus import BioDbBus, BioSource
from lise_bio.models import LicenseError, RecordIntegrityError
from lise_bio.transport import DirectoryTransport, MappingTransport, fixture_root

CURIES = (
    "UniProt:P23804",
    "UniProt:Q00987",
    "AlphaFold:AF-Q00987-F1",
    "PDB:1YCR",
    "Ensembl:ENSMUSG00000020184",
    "ChEMBL:CHEMBL191334",
)


def envelope(path: Path) -> bytes:
    return path.read_bytes()


def test_default_bus_preserves_upstream_uri_and_artifact_digest() -> None:
    artifacts = InMemoryArtifactStore()
    facts = BioDbBus(artifact_store=artifacts).enrich_entities(CURIES)
    assert len(facts) == 6
    manifest = json.loads((fixture_root() / "SOURCES.json").read_text(encoding="utf-8"))
    by_curie = {entry["curie"]: entry for entry in manifest["fixtures"].values()}
    for fact in facts:
        upstream = by_curie[fact.subject_curie]
        assert fact.record_uri == upstream["upstream_url"]
        assert hashlib.sha256(artifacts.get_bytes(fact.record_sha256)).hexdigest() == (
            fact.record_sha256
        )


def test_fact_order_is_adapter_then_input_curie_then_facet_kind() -> None:
    facts = BioDbBus().enrich_entities(CURIES)
    assert [f.source_db for f in facts] == [
        "uniprot",
        "uniprot",
        "pdb_alphafold",
        "pdb_alphafold",
        "ensembl_orthologs",
        "chembl",
    ]
    assert [f.subject_curie for f in facts] == list(CURIES)
    reversed_facts = BioDbBus().enrich_entities(tuple(reversed(CURIES)))
    assert [f.subject_curie for f in reversed_facts] == [
        "UniProt:Q00987",
        "UniProt:P23804",
        "PDB:1YCR",
        "AlphaFold:AF-Q00987-F1",
        "Ensembl:ENSMUSG00000020184",
        "ChEMBL:CHEMBL191334",
    ]


def test_foreign_curies_are_skipped_without_error() -> None:
    facts = BioDbBus().enrich_entities(["NCBITaxon:9606", "UniProt:Q00987", "CHEBI:17066"])
    assert [f.subject_curie for f in facts] == ["UniProt:Q00987"]


def test_curies_are_deduplicated_preserving_order() -> None:
    facts = BioDbBus().enrich_entities(["UniProt:Q00987", "UniProt:Q00987"])
    assert len(facts) == 1


def test_cache_is_written_and_reused_deterministically(tmp_path: Path) -> None:
    first = BioDbBus(cache_dir=tmp_path).enrich_entities(CURIES)
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.json"))
    assert len(files) == 6
    second = BioDbBus(cache_dir=tmp_path).enrich_entities(CURIES)
    assert first == second


def test_tampered_cache_is_refused_not_refetched(tmp_path: Path) -> None:
    bus = BioDbBus(cache_dir=tmp_path)
    bus.enrich_entities(["UniProt:Q00987"])
    path = tmp_path / "uniprot" / "UniProt_Q00987.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body["envelope_bytes"] = body["envelope_bytes"].replace("Q00987", "Q00000")
    path.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
    with pytest.raises(RecordIntegrityError):
        BioDbBus(cache_dir=tmp_path).enrich_entities(["UniProt:Q00987"])


def test_tampered_cache_digest_is_refused(tmp_path: Path) -> None:
    BioDbBus(cache_dir=tmp_path).enrich_entities(["UniProt:Q00987"])
    path = tmp_path / "uniprot" / "UniProt_Q00987.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    body["cache_sha256"] = "0" * 64
    path.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
    with pytest.raises(RecordIntegrityError):
        BioDbBus(cache_dir=tmp_path).enrich_entities(["UniProt:Q00987"])


def _source(raw: bytes, curie: str, *, source_db: str = "uniprot") -> BioSource:
    adapter = UniProtAdapter(
        MappingTransport({(source_db, curie): raw}),
    )
    return BioSource(source_db=source_db, curie_prefixes=("UniProt",), adapter=adapter)


def test_closed_licence_through_bus_is_refused() -> None:
    raw = json.loads(envelope(fixture_root() / "uniprot" / "UniProt_Q00987.json"))
    raw["license"] = "proprietary"
    with pytest.raises(LicenseError):
        BioDbBus(sources=[_source(json.dumps(raw).encode(), "UniProt:Q00987")]).enrich_entities(
            ["UniProt:Q00987"]
        )


def test_non_commercial_licence_through_bus_is_refused() -> None:
    raw = json.loads(envelope(fixture_root() / "uniprot" / "UniProt_Q00987.json"))
    raw["license"] = "CC-BY-NC-4.0"
    with pytest.raises(LicenseError):
        BioDbBus(sources=[_source(json.dumps(raw).encode(), "UniProt:Q00987")]).enrich_entities(
            ["UniProt:Q00987"]
        )


def test_broken_digest_through_bus_is_refused() -> None:
    raw = json.loads(envelope(fixture_root() / "uniprot" / "UniProt_Q00987.json"))
    raw["record_sha256"] = "f" * 64
    with pytest.raises(RecordIntegrityError):
        BioDbBus(sources=[_source(json.dumps(raw).encode(), "UniProt:Q00987")]).enrich_entities(
            ["UniProt:Q00987"]
        )


def test_missing_release_through_bus_is_refused() -> None:
    raw = json.loads(envelope(fixture_root() / "uniprot" / "UniProt_Q00987.json"))
    del raw["source_release"]
    with pytest.raises(ValidationError):
        BioDbBus(sources=[_source(json.dumps(raw).encode(), "UniProt:Q00987")]).enrich_entities(
            ["UniProt:Q00987"]
        )


def test_custom_sources_define_adapter_order() -> None:
    struct = StructureAdapter(DirectoryTransport(fixture_root()))
    sources = [
        BioSource("pdb_alphafold", ("PDB",), struct),
        BioSource("uniprot", ("UniProt",), UniProtAdapter(DirectoryTransport(fixture_root()))),
    ]
    facts = BioDbBus(sources=sources).enrich_entities(["UniProt:Q00987", "PDB:1YCR"])
    assert [f.source_db for f in facts] == ["pdb_alphafold", "uniprot"]


def test_artifact_store_accepts_the_exact_envelope_bytes(tmp_path: Path) -> None:
    store: ArtifactStore = InMemoryArtifactStore()
    expected = envelope(fixture_root() / "uniprot" / "UniProt_Q00987.json")
    fact = BioDbBus(artifact_store=store).enrich_entities(["UniProt:Q00987"])[0]
    assert store.get_bytes(fact.record_sha256) == expected


def test_enrich_entities_of_empty_sequence_returns_empty_tuple() -> None:
    assert BioDbBus().enrich_entities([]) == ()


def test_cache_inner_digest_is_reverified_after_outer_digest_is_recomputed(tmp_path: Path) -> None:
    from lise_bio.models import canonical_json

    BioDbBus(cache_dir=tmp_path).enrich_entities(["UniProt:Q00987"])
    path = tmp_path / "uniprot" / "UniProt_Q00987.json"
    wrapper_body = json.loads(path.read_text(encoding="utf-8"))
    inner = json.loads(wrapper_body["envelope_bytes"])
    inner["payload"]["sequence"]["length"] = 1
    wrapper_body["envelope_bytes"] = json.dumps(inner, sort_keys=True)
    checked = {k: v for k, v in wrapper_body.items() if k != "cache_sha256"}
    wrapper_body["cache_sha256"] = hashlib.sha256(
        canonical_json(checked)  # type: ignore[arg-type]
    ).hexdigest()
    path.write_text(json.dumps(wrapper_body, sort_keys=True), encoding="utf-8")
    with pytest.raises(RecordIntegrityError):
        BioDbBus(cache_dir=tmp_path).enrich_entities(["UniProt:Q00987"])


def test_raw_bytes_are_stored_before_the_cache_is_written(tmp_path: Path) -> None:
    class OrderedStore(InMemoryArtifactStore):
        def put_bytes(self, data: bytes) -> object:
            assert not list(tmp_path.rglob("*.json")), "cache was written before artifact store"
            return super().put_bytes(data)

    BioDbBus(cache_dir=tmp_path, artifact_store=OrderedStore()).enrich_entities(["UniProt:Q00987"])
    assert (tmp_path / "uniprot" / "UniProt_Q00987.json").exists()


def test_an_uppercase_corpus_curie_is_claimed(tmp_path) -> None:
    """The core stores "UNIPROT:Q00987"; the bus must still route it."""
    import json

    from lise_bio.bus import BioDbBus

    class _Transport:
        def fetch(self, source_db: str, curie: str) -> bytes:
            return json.dumps(
                {
                    "source_db": source_db,
                    "source_release": "UniProt 2026_01",
                    "license": "CC-BY-4.0",
                    "record_uri": f"https://example.test/{curie}",
                    "fetched_at": "2026-01-02T00:00:00Z",
                    "upstream_sha256": "0" * 64,
                    "payload": {
                        "primaryAccession": "Q00987",
                        "entryVersion": 1,
                        "features": [],
                        "organism": {"taxonId": 9606},
                        "sequence": {"length": 491},
                        "uniProtKBCrossReferences": [],
                    },
                }
            ).encode("utf-8")

    facts = BioDbBus(transport=_Transport()).enrich_entities(["UNIPROT:Q00987"])
    assert facts
    assert facts[0].subject_curie == "UniProt:Q00987"
