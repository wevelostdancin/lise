"""Follow-up zoom: a narrow question over a finished run's own pool."""

from __future__ import annotations

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.services import WebServices


def test_zoom_adds_a_table_fact_to_a_finished_run(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    response = demo_client.post(
        f"/api/runs/{run_id}/zoom",
        json={"focus_query": "increased cell viability", "max_blocks": 5},
    )
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "running"

    body: dict = {}
    for _ in range(300):
        body = demo_client.get(f"/api/runs/{run_id}/matrix").json()
        if body["tiers"]["table"] >= 1:
            break
    assert body["tiers"]["table"] >= 1, "the follow-up zoom must reach the matrix"
    table_sides = [
        pair[side]
        for pair in body["pairs"]
        for side in ("a", "b")
        if pair[side]["evidence_tier"] == "table"
    ]
    assert table_sides
    side = table_sides[0]
    start, end = side["quote_offsets"]
    span = demo_client.get(
        f"/api/papers/{side['paper']['paper_id']}/excerpt",
        params={"start": start, "end": end, "pad": 0},
    )
    assert span.status_code == 200, span.text
    assert span.json()["quote"] == side["quote"]
    assert any(ref["evidence_tier"] == "table" for ref in span.json()["claims"])


def test_zoom_unknown_run_is_404(demo_client: TestClient) -> None:
    response = demo_client.post("/api/runs/missing/zoom", json={"focus_query": "dose"})
    assert response.status_code == 404


def test_zoom_body_is_validated(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    assert demo_client.post(f"/api/runs/{run_id}/zoom", json={}).status_code == 422
    assert (
        demo_client.post(f"/api/runs/{run_id}/zoom", json={"focus_query": "  "}).status_code == 422
    )
    assert (
        demo_client.post(
            f"/api/runs/{run_id}/zoom", json={"focus_query": "dose", "max_blocks": 99}
        ).status_code
        == 422
    )
