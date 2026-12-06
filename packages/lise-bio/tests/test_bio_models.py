"""Model validation: a DbFact never loses its provenance, and licences gate."""

from __future__ import annotations

import pytest

from lise.models import ValidationError
from lise_bio.models import (
    CURIE_PATTERN,
    FACET_KINDS,
    LICENSE_ALLOWLIST,
    SOURCE_DBS,
    DbFact,
    LicenseError,
    RecordIntegrityError,
    WetLabRiskFlag,
)


def fact(**overrides: object) -> DbFact:
    body: dict[str, object] = {
        "subject_curie": "UniProt:Q00987",
        "source_db": "uniprot",
        "source_release": "2026_05",
        "record_uri": "https://rest.uniprot.org/uniprotkb/Q00987.json",
        "record_sha256": "a" * 64,
        "license": "CC-BY-4.0",
        "facet_kind": "protein_domains",
        "summary": "SWIB/MDM2 domain 26-109",
        "structured_data": {"domains": [{"start": 26, "end": 109}]},
    }
    body.update(overrides)
    return DbFact(**body)  # type: ignore[arg-type]


def test_constants_are_closed_vocabularies() -> None:
    assert frozenset({"uniprot", "pdb_alphafold", "ensembl_orthologs", "chembl"}) == SOURCE_DBS
    assert (
        frozenset(
            {
                "protein_domains",
                "structure_confidence",
                "ortholog_conservation",
                "bioactivity_panel",
            }
        )
        == FACET_KINDS
    )
    assert {"CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "Public Domain"} <= LICENSE_ALLOWLIST
    assert {"CC-BY-SA-3.0", "Ensembl-No-Restriction"} <= LICENSE_ALLOWLIST
    assert "CC-BY-NC-4.0" not in LICENSE_ALLOWLIST
    assert "proprietary" not in LICENSE_ALLOWLIST
    assert "unknown" not in LICENSE_ALLOWLIST


def test_curie_pattern_accepts_normal_curies_and_refuses_junk() -> None:
    assert CURIE_PATTERN.fullmatch("UniProt:P23804")
    assert CURIE_PATTERN.fullmatch("NCBITaxon:9606")
    assert not CURIE_PATTERN.fullmatch("no-prefix")
    assert not CURIE_PATTERN.fullmatch("UniProt:")


def test_fact_round_trip_and_fact_key() -> None:
    f = fact()
    body = f.as_dict()
    assert body["subject_curie"] == "UniProt:Q00987"
    assert body["structured_data"] == {"domains": [{"start": 26, "end": 109}]}
    assert f.fact_key == f"uniprot:{'a' * 64}:protein_domains"
    assert fact() == f


@pytest.mark.parametrize("field", ["subject_curie", "source_release", "record_uri", "summary"])
def test_empty_required_text_is_refused(field: str) -> None:
    with pytest.raises(ValidationError):
        fact(**{field: ""})


def test_malformed_curie_is_refused() -> None:
    with pytest.raises(ValidationError):
        fact(subject_curie="UniProt:")


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "a" * 65, "z" * 64, ""])
def test_bad_digest_is_refused(digest: str) -> None:
    with pytest.raises(RecordIntegrityError):
        fact(record_sha256=digest)


def test_unknown_source_db_is_refused() -> None:
    with pytest.raises(ValidationError):
        fact(source_db="genbank")


def test_unknown_facet_kind_is_refused() -> None:
    with pytest.raises(ValidationError):
        fact(facet_kind="gene_expression")


@pytest.mark.parametrize("licence", ["unknown", "proprietary", "CC-BY-NC-4.0", "CC-BY-NC-SA-4.0"])
def test_closed_licence_is_refused(licence: str) -> None:
    with pytest.raises(LicenseError):
        fact(license=licence)


@pytest.mark.parametrize("licence", ["CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "Public Domain"])
def test_open_licence_is_accepted(licence: str) -> None:
    assert fact(license=licence).license == licence


def test_non_serializable_structured_data_is_refused() -> None:
    with pytest.raises(ValidationError):
        fact(structured_data={"bad": object()})


def test_bulk_structured_data_is_refused() -> None:
    with pytest.raises(ValidationError):
        fact(structured_data={"blob": "x" * 5000})


def test_error_types_are_provenance_errors() -> None:
    assert issubclass(LicenseError, ValidationError)
    assert issubclass(RecordIntegrityError, ValidationError)


def test_risk_flag_round_trip() -> None:
    flag = WetLabRiskFlag(
        severity="high",
        kind="off_target_activity",
        summary="MDM4 IC50 1390 nM",
        supporting_claims=("c1",),
        supporting_db_facts=("chembl:abc:bioactivity_panel",),
    )
    assert flag.as_dict() == {
        "severity": "high",
        "kind": "off_target_activity",
        "summary": "MDM4 IC50 1390 nM",
        "supporting_claims": ("c1",),
        "supporting_db_facts": ("chembl:abc:bioactivity_panel",),
    }


def test_risk_flag_severity_is_closed() -> None:
    with pytest.raises(ValidationError):
        WetLabRiskFlag(severity="critical", kind="x", summary="y")


def test_risk_flag_summary_cannot_be_empty() -> None:
    with pytest.raises(ValidationError):
        WetLabRiskFlag(severity="info", kind="x", summary="")


@pytest.mark.parametrize("field", ["record_uri", "fetched_at"])
def test_empty_envelope_identity_fields_are_refused(field: str) -> None:
    import json

    from lise_bio.records import parse_envelope
    from lise_bio.transport import fixture_root

    raw = json.loads(
        (fixture_root() / "uniprot" / "UniProt_Q00987.json").read_bytes().decode("utf-8")
    )
    raw[field] = ""
    with pytest.raises(ValidationError):
        parse_envelope(
            json.dumps(raw).encode("utf-8"), expected_db="uniprot", curie="UniProt:Q00987"
        )


def test_empty_risk_flag_kind_is_refused() -> None:
    with pytest.raises(ValidationError):
        WetLabRiskFlag(severity="info", kind="", summary="x")
