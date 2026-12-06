"""Adapters parse frozen envelopes, verify digests and emit small DbFacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from lise.models import ValidationError
from lise_bio.adapters.chembl import ChEMBLAdapter
from lise_bio.adapters.orthologs import OrthologAdapter
from lise_bio.adapters.structure import StructureAdapter
from lise_bio.adapters.uniprot import RawRecord, UniProtAdapter
from lise_bio.models import LicenseError, RecordIntegrityError
from lise_bio.records import parse_envelope
from lise_bio.transport import DirectoryTransport, MappingTransport, fixture_root

FIXTURES = DirectoryTransport(fixture_root())


def envelope(path: Path) -> bytes:
    return path.read_bytes()


def wrapper(db: str) -> Path:
    return fixture_root() / db


def test_envelope_is_parsed_and_digest_is_computed() -> None:
    raw = envelope(wrapper("uniprot") / "UniProt_Q00987.json")
    rec = parse_envelope(raw, expected_db="uniprot", curie="UniProt:Q00987")
    assert rec.source_db == "uniprot"
    assert rec.source_release == "UniProt 2026_04"
    assert rec.license == "CC-BY-4.0"
    assert rec.sha256 == hashlib.sha256(raw).hexdigest()
    assert rec.payload["primaryAccession"] == "Q00987"


@pytest.mark.parametrize("raw", [b"not json", b"[]", b'{"source_db":"uniprot"}'])
def test_broken_envelope_is_refused(raw: bytes) -> None:
    with pytest.raises((ValidationError, RecordIntegrityError)):
        parse_envelope(raw, expected_db="uniprot", curie="UniProt:Q00987")


def test_envelope_from_wrong_source_is_refused() -> None:
    raw = envelope(wrapper("uniprot") / "UniProt_Q00987.json")
    with pytest.raises(ValidationError):
        parse_envelope(raw, expected_db="chembl", curie="UniProt:Q00987")


def test_missing_release_is_refused() -> None:
    raw = json.loads(envelope(wrapper("uniprot") / "UniProt_Q00987.json"))
    del raw["source_release"]
    with pytest.raises(ValidationError):
        parse_envelope(json.dumps(raw).encode(), expected_db="uniprot", curie="UniProt:Q00987")


def test_closed_licence_in_envelope_is_refused() -> None:
    raw = json.loads(envelope(wrapper("uniprot") / "UniProt_Q00987.json"))
    raw["license"] = "CC-BY-NC-4.0"
    with pytest.raises(LicenseError):
        parse_envelope(json.dumps(raw).encode(), expected_db="uniprot", curie="UniProt:Q00987")


def test_declared_record_digest_must_match_bytes() -> None:
    raw = json.loads(envelope(wrapper("uniprot") / "UniProt_Q00987.json"))
    raw["record_sha256"] = "0" * 64
    with pytest.raises(RecordIntegrityError):
        parse_envelope(json.dumps(raw).encode(), expected_db="uniprot", curie="UniProt:Q00987")


def test_upstream_digest_must_be_lowercase_hex() -> None:
    raw = json.loads(envelope(wrapper("uniprot") / "UniProt_Q00987.json"))
    raw["upstream_sha256"] = "NOPE"
    with pytest.raises(RecordIntegrityError):
        parse_envelope(json.dumps(raw).encode(), expected_db="uniprot", curie="UniProt:Q00987")


def test_uniprot_facts_carry_real_domains_sites_and_localization() -> None:
    a = UniProtAdapter(FIXTURES)
    assert a.source_db == "uniprot"
    assert a.facet_kind == "protein_domains"
    assert a.curie_prefixes == ("UniProt",)
    facts = a.facts("UniProt:Q00987")
    assert len(facts) == 1
    f = facts[0]
    assert f.subject_curie == "UniProt:Q00987"
    assert f.facet_kind == "protein_domains"
    assert f.source_release == "UniProt 2026_04"
    data = f.structured_data
    assert any(
        d["description"] == "SWIB/MDM2" and (d["start"], d["end"]) == (26, 109)
        for d in data["domains"]
    )
    assert data["binding_site_positions"] == [305, 308, 319, 322]
    assert data["taxon_id"] == 9606
    assert any("Nucleus" in loc for loc in data["localizations"])
    assert data["ptm_count"] == 13


def test_uniprot_mouse_facts_use_mouse_coordinates() -> None:
    f = UniProtAdapter(FIXTURES).facts("UniProt:P23804")[0]
    assert f.structured_data["taxon_id"] == 10090
    assert f.structured_data["binding_site_positions"] == [303, 306, 317, 320]


def test_uniprot_record_is_a_raw_record() -> None:
    rec = UniProtAdapter(FIXTURES).record("UniProt:P23804")
    assert isinstance(rec, RawRecord)
    assert rec.payload["primaryAccession"] == "P23804"


def test_structure_adapter_reports_real_resolution_and_high_confidence_pocket() -> None:
    a = StructureAdapter(FIXTURES)
    assert a.source_db == "pdb_alphafold"
    assert a.facet_kind == "structure_confidence"
    assert a.curie_prefixes == ("AlphaFold", "PDB")
    af = a.facts("AlphaFold:AF-Q00987-F1")[0]
    assert af.structured_data["site_window"] == [26, 109]
    assert af.structured_data["min_site_plddt"] > 70
    assert af.structured_data["plddt"]["45"] > 70
    pdb = a.facts("PDB:1YCR")[0]
    assert pdb.structured_data["resolution_A"] == 2.6
    assert "X-RAY DIFFRACTION" in pdb.structured_data["experimental_method"]


def test_ortholog_alignment_finds_the_real_swib_divergences() -> None:
    a = OrthologAdapter(FIXTURES)
    assert a.source_db == "ensembl_orthologs"
    assert a.facet_kind == "ortholog_conservation"
    data = a.facts("Ensembl:ENSMUSG00000020184")[0].structured_data
    assert data["source_taxon_id"] == 10090
    assert data["target_taxon_id"] == 9606
    assert data["homology_type"] == "ortholog_one2one"
    assert data["ensembl_perc_id_source"] == pytest.approx(81.7996)
    assert data["site_mismatches"] == ()
    assert {
        (m["source_pos"], m["source_residue"], m["target_residue"])
        for m in data["domain_mismatches"]
    } == {
        (45, "N", "K"),
        (53, "I", "V"),
        (54, "I", "L"),
        (57, "I", "L"),
        (85, "V", "L"),
        (101, "A", "T"),
        (109, "A", "V"),
    }
    assert data["domain_window_source"] == [26, 109]


def test_ortholog_alignment_is_deterministic() -> None:
    a = OrthologAdapter(FIXTURES)
    first = a.facts("Ensembl:ENSMUSG00000020184")[0]
    second = a.facts("Ensembl:ENSMUSG00000020184")[0]
    assert first == second


def test_chembl_panel_has_direct_mdm2_and_mdm4_measurements() -> None:
    a = ChEMBLAdapter(FIXTURES)
    assert a.source_db == "chembl"
    assert a.facet_kind == "bioactivity_panel"
    data = a.facts("ChEMBL:CHEMBL191334")[0].structured_data
    assert data["pref_name"] == "NUTLIN-3"
    assert "CHEMBL4096" not in data["targets"]
    mdm2 = data["targets"]["CHEMBL5023"]
    mdm4 = data["targets"]["CHEMBL1255126"]
    assert mdm2["uniprot_accession"] == "Q00987"
    assert mdm4["uniprot_accession"] == "O15151"
    assert mdm2["best"]["value_nM"] == 6.4
    assert mdm2["best"]["type"] == "Ki"
    assert 36.0 in [m["value_nM"] for m in mdm2["measurements"]]
    assert 4300.0 in [m["value_nM"] for m in mdm4["measurements"]]
    assert 6000.0 in [m["value_nM"] for m in mdm4["measurements"]]


def test_all_facts_stay_under_the_payload_budget() -> None:
    cases = [
        (UniProtAdapter(FIXTURES), "UniProt:Q00987"),
        (StructureAdapter(FIXTURES), "AlphaFold:AF-Q00987-F1"),
        (StructureAdapter(FIXTURES), "PDB:1YCR"),
        (OrthologAdapter(FIXTURES), "Ensembl:ENSMUSG00000020184"),
        (ChEMBLAdapter(FIXTURES), "ChEMBL:CHEMBL191334"),
    ]
    for adapter, curie in cases:
        for fact in adapter.facts(curie):
            assert len(json.dumps(fact.structured_data, sort_keys=True).encode()) <= 4096


@pytest.mark.parametrize(
    ("adapter", "curie"),
    [
        (UniProtAdapter(FIXTURES), "ChEMBL:CHEMBL191334"),
        (StructureAdapter(FIXTURES), "UniProt:Q00987"),
        (OrthologAdapter(FIXTURES), "UniProt:Q00987"),
        (ChEMBLAdapter(FIXTURES), "UniProt:Q00987"),
    ],
)
def test_foreign_curie_is_not_claimed(adapter: object, curie: str) -> None:
    with pytest.raises((LookupError, ValueError)):
        adapter.record(curie)  # type: ignore[attr-defined]


def test_release_mismatch_is_refused() -> None:
    a = UniProtAdapter(FIXTURES, release="1999_01")
    with pytest.raises(ValidationError):
        a.facts("UniProt:Q00987")


def test_tampered_fixture_bytes_break_the_digest() -> None:
    original = envelope(wrapper("uniprot") / "UniProt_Q00987.json")
    raw = json.loads(original)
    raw["record_sha256"] = hashlib.sha256(original).hexdigest()
    raw["payload"]["sequence"]["value"] = "M" * 10
    transport = MappingTransport({("uniprot", "UniProt:Q00987"): json.dumps(raw).encode()})
    with pytest.raises(RecordIntegrityError):
        UniProtAdapter(transport).record("UniProt:Q00987")


def test_identity_binding_refuses_mouse_record_for_human_curie() -> None:
    from lise_bio.bus import BioDbBus, BioSource

    raw = envelope(wrapper("uniprot") / "UniProt_P23804.json")
    transport = MappingTransport({("uniprot", "UniProt:Q00987"): raw})
    adapter = UniProtAdapter(transport)
    with pytest.raises(RecordIntegrityError):
        adapter.record("UniProt:Q00987")
    source = BioSource("uniprot", ("UniProt",), adapter)
    with pytest.raises(RecordIntegrityError):
        BioDbBus(sources=[source]).enrich_entities(["UniProt:Q00987"])


def test_identity_binding_refuses_wrong_structure_and_molecule_ids() -> None:
    af_raw = envelope(wrapper("pdb_alphafold") / "AlphaFold_AF-Q00987-F1.json")
    af_transport = MappingTransport({("pdb_alphafold", "AlphaFold:AF-Q00988-F1"): af_raw})
    with pytest.raises(RecordIntegrityError):
        StructureAdapter(af_transport).record("AlphaFold:AF-Q00988-F1")

    chem = json.loads(envelope(wrapper("chembl") / "ChEMBL_CHEMBL191334.json"))
    chem["payload"]["molecule_chembl_id"] = "CHEMBL999999"
    chem_transport = MappingTransport(
        {("chembl", "ChEMBL:CHEMBL191334"): json.dumps(chem).encode()}
    )
    with pytest.raises(RecordIntegrityError):
        ChEMBLAdapter(chem_transport).record("ChEMBL:CHEMBL191334")
