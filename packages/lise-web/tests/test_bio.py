"""Bio read model: real lise-bio integration plus fake-provider unit paths."""

from __future__ import annotations

import re
from dataclasses import replace

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.app import create_app
from lise_web.bio import RealBioProvider
from lise_web.services import FakeBioProvider, WebServices

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def test_bio_endpoint_uses_real_provider(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/bio").json()
    assert body["enabled"] is True
    assert body["target_organism"] == "NCBITaxon:9606"
    assert body["curies"] == list(demo_services.demo_bio_curies)
    assert len(body["facts"]) >= 6
    assert body["flags"]


def test_demo_bio_facts_and_flags_are_real(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    """Full offline run against the merged Заход 5 bus and auditor."""
    run_id, summary = complete_run(demo_client, demo_services)
    assert summary["status"] == "completed"
    body = demo_client.get(f"/api/runs/{run_id}/bio").json()
    assert body["enabled"] is True

    facts = body["facts"]
    assert len(facts) >= 6
    for fact in facts:
        assert _SHA256.fullmatch(fact["record_sha256"]), fact
        assert fact["record_uri"].startswith("https://"), fact
        assert fact["source_release"]
        assert fact["license"]
        assert fact["facet_kind"]
        # The bus stores exactly the fixture bytes under this digest.
        assert demo_services.artifacts.has(fact["record_sha256"]), fact
        assert demo_services.artifacts.get_bytes(fact["record_sha256"])

    kinds = {(flag["severity"], flag["kind"]) for flag in body["flags"]}
    assert ("high", "off_target_activity") in kinds
    assert ("medium", "ortholog_domain_divergence") in kinds
    high = next(flag for flag in body["flags"] if flag["kind"] == "off_target_activity")
    assert "Mdm4" in high["summary"]
    assert "1599 nM" in high["summary"] and "4300 nM" in high["summary"]


def test_real_bio_provider_enriches_demo_curies(demo_services: WebServices) -> None:
    provider = RealBioProvider(
        demo_services.store,
        demo_services.artifacts,
        demo_services.demo_bio_curies,
        topic_id=demo_services.demo_topic_id,
    )
    snapshot = provider.snapshot()
    assert snapshot.enabled is True
    assert snapshot.curies == demo_services.demo_bio_curies
    assert len(snapshot.facts) == 6
    assert {fact["facet_kind"] for fact in snapshot.facts} == {
        "protein_domains",
        "structure_confidence",
        "ortholog_conservation",
        "bioactivity_panel",
    }


def test_bio_fake_provider_reports_facts_and_flags(demo_services: WebServices) -> None:
    fact = {
        "subject_curie": "UniProt:Q00987",
        "source_db": "uniprot",
        "facet_kind": "protein_domains",
    }
    flag = {"severity": "high", "kind": "ortholog_site_mismatch", "summary": "site differs"}
    services = replace(
        demo_services,
        bio=FakeBioProvider(enabled=True, curies=("UniProt:Q00987",), facts=(fact,), flags=(flag,)),
    )
    with TestClient(create_app(services)) as client:
        run_id, _ = complete_run(client, services)
        body = client.get(f"/api/runs/{run_id}/bio").json()
    assert body["enabled"] is True
    assert body["facts"] == [fact]
    assert body["flags"] == [flag]
    assert body["curies"] == ["UniProt:Q00987"]


def test_bio_disabled_provider_has_no_invented_fields(demo_services: WebServices) -> None:
    services = replace(demo_services, bio=FakeBioProvider(enabled=False))
    with TestClient(create_app(services)) as client:
        run_id, _ = complete_run(client, services)
        body = client.get(f"/api/runs/{run_id}/bio").json()
    assert body["enabled"] is False
    assert body["facts"] == [] and body["flags"] == []
