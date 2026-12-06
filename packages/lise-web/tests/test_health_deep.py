"""Deep health: the checks a scientist needs before a first run."""

from __future__ import annotations

from dataclasses import replace

from fastapi.testclient import TestClient

from lise_web.app import create_app
from lise_web.services import WebServices


def test_plain_health_stays_small(demo_client: TestClient) -> None:
    body = demo_client.get("/api/health").json()
    assert body["status"] == "ok"
    assert "checks" not in body


def test_deep_health_reports_every_dependency(demo_client: TestClient) -> None:
    response = demo_client.get("/api/health?deep=1")
    assert response.status_code == 200
    body = response.json()
    checks = body["checks"]
    assert set(checks) == {"database", "artifacts", "frontend", "model_key", "lake"}
    assert checks["database"] == "ok"
    assert checks["artifacts"] == "ok"
    assert checks["model_key"] == "demo"
    assert checks["lake"] == "missing"
    assert body["status"] == "ok"


def test_deep_health_flags_a_missing_model_key(client: TestClient) -> None:
    body = client.get("/api/health?deep=1").json()
    assert body["checks"]["model_key"] == "missing"
    assert body["status"] == "degraded"


def test_deep_health_reports_configured_model_and_lake(
    client: TestClient, services: WebServices
) -> None:
    configured = replace(
        services, model_name="deepseek", model_configured=True, lake_available=True
    )
    with TestClient(create_app(configured)) as app_client:
        body = app_client.get("/api/health?deep=1").json()
    assert body["checks"]["model_key"] == "ok"
    assert body["checks"]["lake"] == "ok"
    assert body["status"] == "ok"
