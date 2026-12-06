"""Shared web-test helpers.

`complete_run` lives here rather than in conftest because several test packages
share the top-level module name "conftest": importing it puts whichever file was
loaded last on sys.path, so a combined `pytest a b` run resolved the wrong one.
A normal module import has no such ambiguity.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from lise_web.services import WebServices


def complete_run(
    client: TestClient,
    services: WebServices,
    *,
    question: str | None = None,
    paper_ids: list[str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """POST a run and drive the event loop with requests until it is terminal.

    No sleeps: each HTTP round trip yields to the app's event loop, which is
    where the swarm task runs.
    """
    payload = {
        "question": question or services.demo_question,
        "year_from": 2010,
        "year_to": 2026,
        "paper_ids": list(paper_ids or services.demo_paper_ids),
    }
    response = client.post("/api/runs", json=payload)
    assert response.status_code == 201, response.text
    run_id = str(response.json()["run_id"])
    for _ in range(500):
        summary = client.get(f"/api/runs/{run_id}")
        assert summary.status_code == 200
        body = summary.json()
        if body["status"] != "running":
            assert body["status"] == "completed", body
            return run_id, body
    raise AssertionError(f"run {run_id} did not reach a terminal state")
