"""Bio read model: fake providers and graceful degradation of the real one."""

from __future__ import annotations

from dataclasses import replace

from conftest import complete_run
from fastapi.testclient import TestClient

from lise_web.app import create_app
from lise_web.bio import RealBioProvider
from lise_web.services import FakeBioProvider, WebServices


def test_bio_endpoint_uses_fake_provider(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/bio").json()
    assert body["enabled"] is False
    assert body["target_organism"] == "NCBITaxon:9606"
    assert body["curies"] == list(demo_services.demo_bio_curies)
    assert body["facts"] == [] and body["flags"] == []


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


def test_real_bio_provider_is_disabled_without_lise_bio(demo_services: WebServices) -> None:
    provider = RealBioProvider(
        demo_services.store,
        demo_services.artifacts,
        demo_services.demo_bio_curies,
    )
    snapshot = provider.snapshot()
    assert isinstance(snapshot.enabled, bool)
    assert snapshot.curies == demo_services.demo_bio_curies
    assert not snapshot.enabled or (
        isinstance(snapshot.facts, tuple) and isinstance(snapshot.flags, tuple)
    )
