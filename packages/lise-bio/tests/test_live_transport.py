"""The live bio transport: envelope, disk cache, refusals, adapter fit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise.ingest.errors import HostNotAllowed
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise_bio.adapters.uniprot import UniProtAdapter
from lise_bio.bus import BioDbBus
from lise_bio.live import LIVE_HOSTS, CachedHttpBioTransport
from lise_bio.models import RecordIntegrityError, ValidationError
from lise_bio.records import parse_cache, parse_envelope

UNIPROT = {
    "primaryAccession": "P04637",
    "entryVersion": 7,
    "features": [
        {
            "type": "Domain",
            "description": "Transactivation",
            "location": {"start": {"value": 1}, "end": {"value": 42}},
        }
    ],
    "organism": {"taxonId": 9606},
    "sequence": {"length": 393},
    "uniProtKBCrossReferences": [],
}
CHEMBL_MOLECULE = {"molecule_chembl_id": "CHEMBL1", "pref_name": "TESTINIB"}
CHEMBL_ACTIVITY = {
    "activities": [
        {
            "activity_id": 1,
            "standard_type": "IC50",
            "standard_value": "12",
            "standard_units": "nM",
            "standard_relation": "=",
            "assay_type": "B",
            "target_chembl_id": "CHEMBL_T1",
        }
    ]
}
CHEMBL_TARGET = {
    "pref_name": "MDM2",
    "organism": "Homo sapiens",
    "target_components": [{"accession": "Q00987"}],
}


def _client(routes: dict[str, object], calls: list[str]) -> HttpClient:
    def transport(request):
        calls.append(request.url)
        for prefix, payload in routes.items():
            if request.url.startswith(prefix):
                return RawResponse(200, {}, json.dumps(payload).encode("utf-8"), request.url)
        return RawResponse(404, {}, b"", request.url)

    return HttpClient(
        policies=[HostPolicy(host, min_interval=0.0, retries=0) for host in LIVE_HOSTS],
        transport=transport,
        cache_size=0,
    )


def test_the_first_call_builds_a_verifiable_envelope(tmp_path: Path) -> None:
    calls: list[str] = []
    transport = CachedHttpBioTransport(
        tmp_path / "cache",
        http_client=_client({"https://rest.uniprot.org/uniprotkb/P04637.json": UNIPROT}, calls),
    )
    raw = transport.fetch("uniprot", "UniProt:P04637")
    record = parse_envelope(raw, expected_db="uniprot", curie="UniProt:P04637")

    assert record.source_db == "uniprot"
    assert record.license == "CC-BY-4.0"
    assert record.record_uri == "https://rest.uniprot.org/uniprotkb/P04637"
    assert "version 7" in record.source_release
    assert len(record.sha256) == 64
    assert calls == ["https://rest.uniprot.org/uniprotkb/P04637.json"]
    cached = tmp_path / "cache" / "uniprot" / "UniProt_P04637.json"
    assert cached.is_file()
    assert parse_cache(cached.read_bytes(), expected_db="uniprot").sha256 == record.sha256


def test_a_second_call_is_served_from_disk_with_zero_requests(tmp_path: Path) -> None:
    calls: list[str] = []
    cache = tmp_path / "cache"
    CachedHttpBioTransport(
        cache,
        http_client=_client({"https://rest.uniprot.org/uniprotkb/P04637.json": UNIPROT}, calls),
    ).fetch("uniprot", "UniProt:P04637")
    assert calls

    class _NoNetwork:
        def __call__(self, request):  # pragma: no cover - must not be called
            raise AssertionError("the cache must answer without a request")

    offline = HttpClient(
        policies=[HostPolicy(host, min_interval=0.0) for host in LIVE_HOSTS],
        transport=_NoNetwork(),
    )
    record = parse_envelope(
        CachedHttpBioTransport(cache, http_client=offline).fetch("uniprot", "UniProt:P04637"),
        expected_db="uniprot",
        curie="UniProt:P04637",
    )
    assert record.payload["primaryAccession"] == "P04637"


def test_a_curie_of_another_database_is_refused_before_the_request(tmp_path: Path) -> None:
    calls: list[str] = []
    transport = CachedHttpBioTransport(
        tmp_path / "cache",
        http_client=_client({"https://rest.uniprot.org/uniprotkb/P04637.json": UNIPROT}, calls),
    )
    with pytest.raises(ValidationError, match="does not belong"):
        transport.fetch("uniprot", "PDB:1ABC")
    assert calls == []


def test_a_source_the_adapter_cannot_read_is_refused(tmp_path: Path) -> None:
    transport = CachedHttpBioTransport(tmp_path / "cache", http_client=_client({}, []))
    with pytest.raises(ValidationError, match="not implemented"):
        transport.fetch("pdb_alphafold", "AlphaFold:AF-P04637-F1")
    with pytest.raises(ValidationError, match="not implemented"):
        transport.fetch("ensembl_orthologs", "Ensembl:ENSG00000141510")


def test_a_fallback_transport_answers_what_the_live_one_refuses(tmp_path: Path) -> None:
    calls: list[str] = []

    class _Fallback:
        def fetch(self, source_db: str, curie: str) -> bytes:
            return json.dumps(
                {
                    "source_db": source_db,
                    "source_release": "fixture",
                    "license": "Ensembl-No-Restriction",
                    "record_uri": f"https://example.test/{curie}",
                    "fetched_at": "2026-01-02T00:00:00Z",
                    "upstream_sha256": "0" * 64,
                    "payload": {"source": {"gene_id": "ENSG00000141510"}},
                }
            ).encode("utf-8")

    live = CachedHttpBioTransport(
        tmp_path / "cache", http_client=_client({}, calls), fallback=_Fallback()
    )
    raw = live.fetch("ensembl_orthologs", "Ensembl:ENSG00000141510")
    assert json.loads(raw)["source_release"] == "fixture"
    assert calls == []


def test_chembl_is_normalised_into_the_adapters_payload(tmp_path: Path) -> None:
    calls: list[str] = []
    routes = {
        "https://www.ebi.ac.uk/chembl/api/data/molecule/CHEMBL1.json": CHEMBL_MOLECULE,
        "https://www.ebi.ac.uk/chembl/api/data/activity.json": CHEMBL_ACTIVITY,
        "https://www.ebi.ac.uk/chembl/api/data/target/CHEMBL_T1.json": CHEMBL_TARGET,
    }
    record = parse_envelope(
        CachedHttpBioTransport(tmp_path / "cache", http_client=_client(routes, calls)).fetch(
            "chembl", "ChEMBL:CHEMBL1"
        ),
        expected_db="chembl",
        curie="ChEMBL:CHEMBL1",
    )
    assert record.payload["pref_name"] == "TESTINIB"
    assert record.payload["targets"]["CHEMBL_T1"]["uniprot_accession"] == "Q00987"
    assert len(calls) == 3


def test_the_bus_turns_a_live_uniprot_record_into_facts(tmp_path: Path) -> None:
    calls: list[str] = []
    bus = BioDbBus(
        transport=CachedHttpBioTransport(
            tmp_path / "cache",
            http_client=_client({"https://rest.uniprot.org/uniprotkb/P04637.json": UNIPROT}, calls),
        )
    )
    facts = bus.enrich_entities(["UniProt:P04637"])
    assert facts
    assert facts[0].subject_curie == "UniProt:P04637"
    assert facts[0].record_sha256
    assert facts[0].license == "CC-BY-4.0"


def test_supports_matches_the_implemented_sources(tmp_path: Path) -> None:
    transport = CachedHttpBioTransport(tmp_path / "cache", http_client=_client({}, []))
    assert transport.supports("UniProt:P04637")
    assert transport.supports("PDB:1ABC")
    assert transport.supports("ChEMBL:CHEMBL1")
    assert not transport.supports("AlphaFold:AF-P04637-F1")
    assert not transport.supports("Ensembl:ENSG00000141510")


def _envelope(**overrides: object) -> bytes:
    body: dict[str, object] = {
        "source_db": "uniprot",
        "source_release": "2026_01",
        "license": "CC-BY-4.0",
        "record_uri": "https://example.test/u",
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
    body.update(overrides)
    return json.dumps(body).encode("utf-8")


def test_a_record_for_another_curie_is_refused() -> None:
    with pytest.raises(RecordIntegrityError, match="cannot answer"):
        parse_envelope(_envelope(), expected_db="uniprot", curie="UniProt:P04637")


def test_the_adapter_sends_its_canonical_prefix() -> None:
    seen: list[str] = []

    class _Recorder:
        def fetch(self, source_db: str, curie: str) -> bytes:
            seen.append(curie)
            return _envelope()

    record = UniProtAdapter(_Recorder()).record("UNIPROT:Q00987")  # type: ignore[arg-type]
    assert seen == ["UniProt:Q00987"]
    assert record.payload["primaryAccession"] == "Q00987"


def test_a_fallback_never_hides_a_foreign_curie(tmp_path: Path) -> None:
    class _Fallback:
        def fetch(self, source_db: str, curie: str) -> bytes:  # pragma: no cover - must not run
            raise AssertionError("a foreign CURIE must not be answered by the fallback")

    live = CachedHttpBioTransport(
        tmp_path / "cache", http_client=_client({}, []), fallback=_Fallback()
    )
    with pytest.raises(ValidationError, match="does not belong"):
        live.fetch("uniprot", "PDB:1ABC")


def test_a_fallback_never_hides_an_unverified_record(tmp_path: Path) -> None:
    class _Mismatched:
        def fetch(self, source_db: str, curie: str) -> bytes:
            return _envelope(
                payload={
                    "primaryAccession": "P04637",
                    "entryVersion": 1,
                    "features": [],
                    "organism": {"taxonId": 9606},
                    "sequence": {"length": 393},
                    "uniProtKBCrossReferences": [],
                }
            )

    with pytest.raises(RecordIntegrityError, match="cannot answer"):
        parse_envelope(
            _Mismatched().fetch("uniprot", "UniProt:Q00987"),
            expected_db="uniprot",
            curie="UniProt:Q00987",
        )


def test_a_forbidden_host_is_refused_by_the_client(tmp_path: Path) -> None:
    calls: list[str] = []
    narrow = HttpClient(
        policies=[HostPolicy("rest.uniprot.org", min_interval=0.0, retries=0)],
        transport=_client({}, calls),
    )
    live = CachedHttpBioTransport(tmp_path / "cache", http_client=narrow)
    with pytest.raises(HostNotAllowed):
        live.fetch("chembl", "ChEMBL:CHEMBL1")
    assert calls == []
