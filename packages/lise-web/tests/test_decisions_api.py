"""The decision journal is readable over HTTP, scoped to one real run."""

from __future__ import annotations

from typing import Any

from lise.decisions import record_decision
from lise_web.services import WebServices


def test_decisions_endpoint_filters_and_refuses_an_unknown_run(
    client: Any, services: WebServices
) -> None:
    services.store.add_run("web-decisions")
    record_decision(
        services.store,
        "web-decisions",
        stage="screen",
        subject_kind="paper",
        action="rejected",
        reason="published before the cutoff",
        reason_code="year_cutoff",
    )
    body = client.get("/api/runs/web-decisions/decisions").json()
    assert body[0]["reason_code"] == "year_cutoff"
    assert body[0]["reason"] == "published before the cutoff"
    assert client.get("/api/runs/web-decisions/decisions?stage=extract").json() == []
    assert client.get("/api/runs/unknown/decisions").status_code == 404
