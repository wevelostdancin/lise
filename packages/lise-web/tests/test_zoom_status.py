"""Zoom has an observable status; a failed zoom never fakes a new matrix."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_web.app import create_app
from lise_web.services import WebServices


class _ZoomFails:
    """The run works; only the follow-up zoom is broken."""

    def __init__(self, real: object) -> None:
        self._real = real

    def run(self, *args: object, **kwargs: object) -> object:
        return self._real.run(*args, **kwargs)  # type: ignore[attr-defined]

    async def zoom(self, *_args: object, **_kwargs: object) -> object:
        raise RuntimeError("zoom upstream failure with a path /private/secret")


def _poll(client: TestClient, run_id: str, predicate: object, tries: int = 400) -> dict:
    body: dict = {}
    for _ in range(tries):
        body = client.get(f"/api/runs/{run_id}").json()
        if predicate(body):  # type: ignore[operator]
            return body
        time.sleep(0.01)
    raise AssertionError(f"zoom never reached the expected state: {body}")


def test_zoom_status_starts_idle_and_returns_to_idle(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, summary = complete_run(demo_client, demo_services)
    assert summary["zoom_status"] == "idle"
    assert summary["zoom_error"] is None

    response = demo_client.post(
        f"/api/runs/{run_id}/zoom", json={"focus_query": "increased cell viability"}
    )
    assert response.status_code == 202
    final = _poll(demo_client, run_id, lambda body: body["zoom_status"] == "idle")
    assert int(final["counters"].get("zoom_claims", 0)) >= 1
    assert final["zoom_error"] is None


def test_failed_zoom_is_visible_and_keeps_the_old_matrix(demo_services: WebServices) -> None:
    services = replace(demo_services, demo=False, frontend_dist=None)
    real_factory = services.swarm_factory
    services = replace(services, swarm_factory=lambda: _ZoomFails(real_factory()))  # type: ignore[arg-type,return-value]
    with TestClient(create_app(services)) as client:
        run_id, _summary = complete_run(client, services)
        before = client.get(f"/api/runs/{run_id}/matrix").json()
        response = client.post(f"/api/runs/{run_id}/zoom", json={"focus_query": "dose"})
        assert response.status_code == 202

        body = _poll(client, run_id, lambda state: state["zoom_status"] != "running")
        assert body["zoom_status"] == "failed"
        assert body["zoom_error"] == "zoom_failed"
        assert "/private/secret" not in str(body)

        after = client.get(f"/api/runs/{run_id}/matrix").json()
        assert after["pairs"] == before["pairs"]
        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            text = b"".join(stream.iter_bytes()).decode("utf-8")
        assert "zoom_failed" in text
        assert "/private/secret" not in text


class _SlowZoom:
    """A real run, but the follow-up zoom takes long enough to overlap."""

    def __init__(self, real: object) -> None:
        self._real = real

    def run(self, *args: object, **kwargs: object) -> object:
        return self._real.run(*args, **kwargs)  # type: ignore[attr-defined]

    async def zoom(self, *args: object, **kwargs: object) -> object:
        await asyncio.sleep(0.4)
        return await self._real.zoom(*args, **kwargs)  # type: ignore[attr-defined]


def test_a_second_zoom_while_running_is_refused(demo_services: WebServices) -> None:
    services = replace(demo_services, demo=False, frontend_dist=None)
    real_factory = services.swarm_factory
    services = replace(services, swarm_factory=lambda: _SlowZoom(real_factory()))  # type: ignore[arg-type,return-value]
    with TestClient(create_app(services)) as client:
        run_id, _ = complete_run(client, services)
        first = client.post(f"/api/runs/{run_id}/zoom", json={"focus_query": "viability"})
        assert first.status_code == 202
        assert client.get(f"/api/runs/{run_id}").json()["zoom_status"] == "running"
        second = client.post(f"/api/runs/{run_id}/zoom", json={"focus_query": "viability again"})
        assert second.status_code == 409
        final = _poll(client, run_id, lambda body: body["zoom_status"] == "idle")
        assert int(final["counters"].get("zoom_claims", 0)) >= 1
