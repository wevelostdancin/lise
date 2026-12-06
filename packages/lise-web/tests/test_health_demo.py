"""Health, demo discovery, CORS and the static SPA fallback."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from lise_web.app import _safe_filename, create_app
from lise_web.services import WebServices


def test_health_is_ok(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "pid": os.getpid(),
        "version": "0.1.0",
        "demo": False,
        "model": "",
    }


def test_health_reports_demo_mode(demo_client: TestClient) -> None:
    assert demo_client.get("/api/health").json()["demo"] is True


def test_demo_endpoint_returns_prefill_data(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    body = demo_client.get("/api/demo").json()
    assert body["question"] == demo_services.demo_question
    assert body["topic_id"] == demo_services.demo_topic_id
    assert len(body["paper_ids"]) == 8
    assert body["bio_curies"] == list(demo_services.demo_bio_curies)
    assert body["target_organism"] == "NCBITaxon:9606"


def test_demo_endpoint_404_outside_demo_mode(client: TestClient) -> None:
    response = client.get("/api/demo")
    assert response.status_code == 404
    assert "detail" in response.json()


def test_cors_preflight_for_allowed_origin(client: TestClient) -> None:
    response = client.options(
        "/api/runs",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_cors_preflight_rejects_other_origin(client: TestClient) -> None:
    response = client.options(
        "/api/runs",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 400


def test_cors_allows_second_loopback_origin(client: TestClient) -> None:
    response = client.options(
        "/api/health",
        headers={
            "Origin": "http://127.0.0.1:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"


def test_root_hint_without_a_build(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "hint" in response.json()


def test_unknown_non_api_path_404_without_a_build(client: TestClient) -> None:
    assert client.get("/some/deep/link").status_code == 404


def test_static_spa_fallback_with_a_build(services: WebServices, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html><body>lise</body></html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    built = replace(services, frontend_dist=dist)
    built_client = TestClient(create_app(built))
    assert "lise" in built_client.get("/").text
    assert built_client.get("/assets/app.js").text == "console.log(1)"
    assert "lise" in built_client.get("/runs/abc/deep").text
    (tmp_path / "secret.txt").write_text("TOP SECRET", encoding="utf-8")
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        response = built_client.get(path)
        assert "TOP SECRET" not in response.text, path
        assert "lise" in response.text, path


def test_content_disposition_filename_is_header_safe() -> None:
    assert _safe_filename('a"b\r\nSet-Cookie: x') == "a_b__Set-Cookie__x"
    assert _safe_filename("") == "topic"


def test_unknown_api_path_is_json_404(client: TestClient) -> None:
    response = client.get("/api/does-not-exist")
    assert response.status_code == 404
    assert "detail" in response.json()
