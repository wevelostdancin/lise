"""Strict artifact excerpts: invalid spans, tampered digests, padding."""

from __future__ import annotations

import gzip
from pathlib import Path

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.services import WebServices


def test_excerpt_returns_exact_span_and_context(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    response = demo_client.get(
        f"/api/papers/{paper_id}/excerpt",
        params={"start": 10, "end": 40, "pad": 20},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["start"] == 10 and body["end"] == 40
    assert body["context_start"] == 0
    assert body["context_end"] == 60
    assert (
        body["quote"]
        == body["context_text"][10 - body["context_start"] : 40 - body["context_start"]]
    )
    assert (
        body["artifact_chars"] == len(body["context_text"]) + 0
        or body["artifact_chars"] > body["context_end"]
    )
    assert body["paper"]["paper_id"] == paper_id
    assert "is_retracted" in body["paper"]
    assert "artifact_sha256" in body["paper"]


def test_excerpt_unknown_paper_is_404(demo_client: TestClient) -> None:
    response = demo_client.get("/api/papers/nope/excerpt", params={"start": 0, "end": 1})
    assert response.status_code == 404
    assert "detail" in response.json()


def test_excerpt_zero_width_span_is_400(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    response = demo_client.get(f"/api/papers/{paper_id}/excerpt", params={"start": 5, "end": 5})
    assert response.status_code == 400


def test_excerpt_reversed_span_is_400(demo_client: TestClient, demo_services: WebServices) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    assert (
        demo_client.get(
            f"/api/papers/{paper_id}/excerpt", params={"start": 20, "end": 10}
        ).status_code
        == 400
    )


def test_excerpt_span_past_end_is_400(demo_client: TestClient, demo_services: WebServices) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    first = demo_client.get(f"/api/papers/{paper_id}/excerpt", params={"start": 0, "end": 1}).json()
    response = demo_client.get(
        f"/api/papers/{paper_id}/excerpt",
        params={"start": first["artifact_chars"] - 1, "end": first["artifact_chars"] + 1},
    )
    assert response.status_code == 400


def test_excerpt_non_integer_span_is_422(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    response = demo_client.get(f"/api/papers/{paper_id}/excerpt", params={"start": "x", "end": 4})
    assert response.status_code == 422


def test_excerpt_pad_is_clamped(demo_client: TestClient, demo_services: WebServices) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    huge = demo_client.get(
        f"/api/papers/{paper_id}/excerpt", params={"start": 5, "end": 9, "pad": 99999}
    ).json()
    assert huge["context_start"] == 0
    assert huge["context_end"] == min(huge["artifact_chars"], 9 + 2000)
    negative = demo_client.get(
        f"/api/papers/{paper_id}/excerpt", params={"start": 5, "end": 9, "pad": -10}
    ).json()
    assert negative["context_start"] == 5
    assert negative["context_end"] == 9


def test_tampered_artifact_is_409(demo_client: TestClient, demo_services: WebServices) -> None:
    paper_id = demo_services.demo_paper_ids[0]
    paper = demo_services.store.corpus().get(paper_id)
    digest = str(paper.payload["artifact_sha256"])
    path = Path(demo_services.artifacts.root) / digest[:2] / (digest + ".txt.gz")
    assert path.is_file()
    path.write_bytes(gzip.compress(b"tampered body that no longer hashes"))
    response = demo_client.get(f"/api/papers/{paper_id}/excerpt", params={"start": 0, "end": 4})
    assert response.status_code == 409
    assert "detail" in response.json()


def test_excerpt_claims_overlap_the_span(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    paper_id = demo_services.demo_paper_ids[0]
    claim = next(
        item
        for pair in demo_client.get(f"/api/runs/{run_id}/matrix").json()["pairs"]
        for side in ("a", "b")
        for item in [pair[side]]
        if item["paper"]["paper_id"] == paper_id
    )
    start, end = claim["quote_offsets"]
    body = demo_client.get(
        f"/api/papers/{paper_id}/excerpt",
        params={"start": start, "end": end, "pad": 0},
    ).json()
    assert body["claims"]
    for item in body["claims"]:
        a, b = item["quote_offsets"]
        assert a < end and b > start
        assert (
            item["quote"]
            == body["context_text"][a - body["context_start"] : b - body["context_start"]]
        )
    assert body["quote"] == claim["quote"]
