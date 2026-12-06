"""Feedback endpoints: append verdicts and read them back per run."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from lise.artifacts import InMemoryArtifactStore
from lise.models import Claim, Paper
from lise.service import attach_claim, attach_paper
from lise_web.app import create_app
from lise_web.services import WebServices

TEXT = "Nutlin-3a reduced cell viability in wild-type cells.\n"
QUOTE = "Nutlin-3a reduced cell viability"


def _claim(services: WebServices, run_id: str) -> str:
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        services.store,
        Paper(
            title=f"Feedback web paper {run_id}",
            authors=("A",),
            year=2024,
            local_id=f"web-feedback-{run_id}",
            source="manual",
            license="cc-by",
            allowed_use="open",
        ),
        session_id="feedback-web",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    start = TEXT.index(QUOTE)
    return attach_claim(
        services.store,
        Claim(
            text="Viability fell.",
            paper_id=paper_id,
            locator="Results",
            quote=QUOTE,
            quote_offsets=(start, start + len(QUOTE)),
            facets={"direction": "decrease", "outcome_class": "cell_growth"},
        ),
        session_id="feedback-web",
        artifact_store=artifacts,
        run_id=run_id,
    )


def test_post_feedback_returns_the_stored_row(client: Any, services: WebServices) -> None:
    claim_id = _claim(services, "run-1")
    response = client.post(
        f"/api/claims/{claim_id}/feedback",
        json={"verdict": "quote_mismatch", "note": "offsets point elsewhere"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"id", "claim_id", "verdict", "note", "run_id", "created_at"}
    assert body["claim_id"] == claim_id
    assert body["verdict"] == "quote_mismatch"
    assert body["note"] == "offsets point elsewhere"
    assert body["run_id"] == "run-1"
    assert body["id"] and body["created_at"]


def test_post_feedback_without_note(client: Any, services: WebServices) -> None:
    claim_id = _claim(services, "run-1")
    response = client.post(f"/api/claims/{claim_id}/feedback", json={"verdict": "ok"})
    assert response.status_code == 200, response.text
    assert response.json()["note"] is None


def test_unknown_claim_is_404(client: Any) -> None:
    response = client.post("/api/claims/missing/feedback", json={"verdict": "wrong"})
    assert response.status_code == 404, response.text


def test_bad_verdict_is_422(client: Any, services: WebServices) -> None:
    claim_id = _claim(services, "run-1")
    for verdict in ("maybe", "WRONG", 1, None):
        response = client.post(f"/api/claims/{claim_id}/feedback", json={"verdict": verdict})
        assert response.status_code == 422, response.text
    response = client.post(f"/api/claims/{claim_id}/feedback", json={"note": "x"})
    assert response.status_code == 422, response.text


def test_long_note_is_422(client: Any, services: WebServices) -> None:
    claim_id = _claim(services, "run-1")
    response = client.post(
        f"/api/claims/{claim_id}/feedback",
        json={"verdict": "wrong", "note": "x" * 2001},
    )
    assert response.status_code == 422, response.text
    assert client.get("/api/runs/run-1/feedback").json() == {"feedback": []}


def test_get_run_feedback_is_scoped_to_that_runs_claims(client: Any, services: WebServices) -> None:
    first = _claim(services, "run-a")
    second = _claim(services, "run-b")
    a = client.post(f"/api/claims/{first}/feedback", json={"verdict": "wrong"})
    b = client.post(f"/api/claims/{second}/feedback", json={"verdict": "ok"})
    assert a.status_code == b.status_code == 200

    body = client.get("/api/runs/run-a/feedback").json()
    assert body == {"feedback": [a.json()]}
    assert client.get("/api/runs/run-b/feedback").json() == {"feedback": [b.json()]}
    assert client.get("/api/runs/unknown/feedback").json() == {"feedback": []}


def test_feedback_survives_app_restart(client: Any, services: WebServices) -> None:
    claim_id = _claim(services, "run-1")
    written = client.post(
        f"/api/claims/{claim_id}/feedback", json={"verdict": "wrong", "note": "kept"}
    ).json()
    with TestClient(create_app(services)) as restarted:
        assert restarted.get("/api/runs/run-1/feedback").json() == {"feedback": [written]}
