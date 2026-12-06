"""Error taxonomy: the wire carries a code and a human hint, never a traceback."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lise.ingest.errors import TransportError
from lise_swarm.engine import EmptyPoolError
from lise_web.app import create_app
from lise_web.services import WebServices


def _client_raising(services: WebServices, exc: BaseException) -> TestClient:
    class _Swarm:
        def run(self, *_args: Any, **_kwargs: Any) -> Any:
            raise exc

    return TestClient(create_app(replace(services, demo=False, swarm_factory=lambda: _Swarm())))


def _summary_after(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/runs", json={"question": "fail please", "paper_ids": []})
    assert response.status_code == 201
    run_id = str(response.json()["run_id"])
    body: dict[str, Any] = {}
    for _ in range(400):
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] != "running":
            return body
    raise AssertionError(f"run {run_id} never finished")


@pytest.mark.parametrize(
    ("exc", "code", "secret"),
    [
        (
            TransportError("https://x/v1/chat", attempts=3, reason="HTTP 401: bad key"),
            "missing_key",
            "bad key",
        ),
        (
            TransportError("https://x/v1/chat", attempts=3, reason="HTTP 403: forbidden"),
            "missing_key",
            "forbidden",
        ),
        (
            TransportError("https://x/v1/chat", attempts=3, reason="HTTP 429: slow down"),
            "rate_limited",
            "slow down",
        ),
        (
            TransportError("https://x/v1/chat", attempts=3, reason="network failure: timed out"),
            "upstream_timeout",
            "network failure",
        ),
        (EmptyPoolError("no paper matched the question"), "empty_pool", "x/v1/chat"),
    ],
)
def test_error_codes_are_specific(
    demo_services: WebServices, exc: BaseException, code: str, secret: str
) -> None:
    with _client_raising(demo_services, exc) as client:
        body = _summary_after(client)
        assert body["status"] == "failed"
        assert body["error"] == code
        assert body["error_message"]
        assert secret not in str(body), "the wire must not carry the raw reason"


def test_error_frame_carries_the_same_code(demo_services: WebServices) -> None:
    exc = TransportError("https://x/v1/chat", attempts=3, reason="HTTP 429: slow down")
    with _client_raising(demo_services, exc) as client:
        body = _summary_after(client)
        run_id = str(body["run_id"])
        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            text = b"".join(stream.iter_bytes()).decode("utf-8")
    assert '"code":"rate_limited"' in text
    assert "slow down" not in text


def test_a_missing_key_never_leaks_the_reason(demo_services: WebServices) -> None:
    exc = TransportError("https://x/v1/chat", attempts=1, reason="HTTP 401: key sk-secret")
    with _client_raising(demo_services, exc) as client:
        body = _summary_after(client)
    assert body["error"] == "missing_key"
    assert "sk-secret" not in str(body)
