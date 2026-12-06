"""Study contexts and the falsifier payload."""

from __future__ import annotations

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.services import WebServices

_CONTEXT_KEYS = {
    "context_id",
    "paper",
    "name",
    "system",
    "study_type",
    "intervention",
    "comparator",
    "dosage_regime",
    "assay_method",
    "sample_size",
    "pitfalls",
    "locator",
    "quote",
    "quote_offsets",
}


def test_contexts_include_offsets_and_dosage(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/contexts").json()
    assert body["contexts"]
    assert set(body["contexts"][0]) >= _CONTEXT_KEYS
    context = next(item for item in body["contexts"] if item["name"] == "mouse_nutlin_arm")
    assert context["dosage_regime"] == "10 mg/kg twice daily"
    assert context["system"] == "Mus musculus"
    invitro = next(item for item in body["contexts"] if item["name"] == "mouse_invitro_nutlin_arm")
    assert invitro["dosage_regime"] == "Nutlin-3 10 µM"
    assert isinstance(context["quote_offsets"], list) and len(context["quote_offsets"]) == 2
    assert context["quote_offsets"][0] < context["quote_offsets"][1]
    assert isinstance(context["paper"]["is_retracted"], bool)
    assert "pitfalls" in context and isinstance(context["pitfalls"], list)


def test_context_quote_matches_the_artifact(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    context = demo_client.get(f"/api/runs/{run_id}/contexts").json()["contexts"][0]
    start, end = context["quote_offsets"]
    excerpt = demo_client.get(
        f"/api/papers/{context['paper']['paper_id']}/excerpt",
        params={"start": start, "end": end, "pad": 0},
    ).json()
    assert excerpt["quote"] == context["quote"]


def test_falsification_payload_shape(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/falsification").json()
    assert body["available"] is True
    for key in (
        "hypothesis_id",
        "hypothesis",
        "model",
        "prompt_version",
        "claims_seen",
        "counterexamples",
        "limitation",
        "test",
    ):
        assert key in body
    assert body["counterexamples"]
    assert set(body["counterexamples"][0]) == {
        "claim_id",
        "citation_token",
        "relation",
        "text",
        "justification",
    }
    assert body["test"]


def test_run_without_matching_claims_completes_with_unavailable_falsification(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, summary = complete_run(
        demo_client,
        demo_services,
        question="qzxv plmokn",
    )
    assert summary["status"] == "completed"
    body = demo_client.get(f"/api/runs/{run_id}/falsification").json()
    assert body["available"] is False
    assert body["reason"]
    assert demo_client.get(f"/api/runs/{run_id}/matrix").json()["pairs"]


def test_falsification_unavailable_has_no_invented_fields(demo_client: TestClient) -> None:
    response = demo_client.post("/api/runs", json={"question": "pending", "paper_ids": []})
    run_id = response.json()["run_id"]
    body = demo_client.get(f"/api/runs/{run_id}/falsification").json()
    assert body == {"available": False}
