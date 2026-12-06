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


def sse_text(response: Any) -> str:
    """Read one streaming response body to the end."""
    return b"".join(response.iter_bytes()).decode("utf-8")


def sse_frames(text: str) -> list[tuple[str, str, str]]:
    """Parse SSE frames into (id, event, data), comments left out."""
    frames: list[tuple[str, str, str]] = []
    for block in text.split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        ident = event = data = ""
        for line in block.splitlines():
            if line.startswith("id: "):
                ident = line[4:]
            elif line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
        if event:
            frames.append((ident, event, data))
    return frames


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
