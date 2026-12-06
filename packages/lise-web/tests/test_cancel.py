"""DELETE cancels a run: no new model calls, status cancelled, spend kept."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi.testclient import TestClient

from lise_swarm.models import SwarmEvent
from lise_web.app import create_app
from lise_web.demo import seed_demo_data
from lise_web.services import WebServices


class _SlowSwarm:
    """One model call every 50 ms until cancelled; counts what it was asked to do."""

    def __init__(self) -> None:
        self.calls = 0

    async def run(
        self, _query: object, *, on_event: object = None, paper_ids: object = None
    ) -> None:
        del paper_ids
        while True:
            self.calls += 1
            if callable(on_event):
                on_event(SwarmEvent("wave_1_abstract_map", "step", "", {"papers": 1}))
                on_event(
                    SwarmEvent(
                        "usage",
                        "tokens",
                        "",
                        {"prompt_tokens": 10, "completion_tokens": 5, "extractor_calls": 1},
                    )
                )
            await asyncio.sleep(0.05)


class _BrokenSwarm:
    def run(self, *_args: object, **_kwargs: object) -> object:
        raise RuntimeError("boom")


def _wait(client: TestClient, run_id: str, predicate: object) -> dict:
    for _ in range(400):
        body = client.get(f"/api/runs/{run_id}").json()
        if predicate(body):  # type: ignore[operator]
            return body
        time.sleep(0.01)
    raise AssertionError(f"run {run_id} never reached the expected state: {body}")


def _slow_services(tmp_path: Path) -> tuple[WebServices, _SlowSwarm]:
    swarm = _SlowSwarm()
    services = seed_demo_data(tmp_path / "work")
    return (
        WebServices(
            store=services.store,
            artifacts=services.artifacts,
            swarm_factory=lambda: swarm,  # type: ignore[arg-type,return-value]
            demo=False,
            frontend_dist=None,
        ),
        swarm,
    )


def test_delete_cancels_a_running_run(tmp_path: Path) -> None:
    services, swarm = _slow_services(tmp_path)
    with TestClient(create_app(services)) as client:
        response = client.post("/api/runs", json={"question": "slow question", "paper_ids": []})
        assert response.status_code == 201
        run_id = response.json()["run_id"]
        _wait(client, run_id, lambda body: int(body["spend_live"]["extractor_calls"]) >= 1)

        started = time.monotonic()
        deleted = client.delete(f"/api/runs/{run_id}")
        elapsed = time.monotonic() - started
        assert deleted.status_code == 202, deleted.text
        assert elapsed <= 2.5, f"cancellation took {elapsed:.2f}s"

        body = _wait(client, run_id, lambda state: state["status"] != "running")
        assert body["status"] == "cancelled"
        assert body["error"] == "cancelled"
        # The tokens already spent are kept: a cancelled run is not free.
        assert int(body["spend_live"]["prompt_tokens"]) >= 10
        assert int(body["spend_live"]["completion_tokens"]) >= 5

        calls_after_cancel = swarm.calls
        time.sleep(0.2)
        assert swarm.calls == calls_after_cancel, "a cancelled run must issue no new calls"

        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            text = b"".join(stream.iter_bytes()).decode("utf-8")
        assert "event: done" in text
        assert '"status":"cancelled"' in text


def test_delete_finished_run_is_204(tmp_path: Path) -> None:
    swarm = _BrokenSwarm()
    services = seed_demo_data(tmp_path / "work")
    services = WebServices(
        store=services.store,
        artifacts=services.artifacts,
        swarm_factory=lambda: swarm,  # type: ignore[arg-type,return-value]
        demo=False,
        frontend_dist=None,
    )
    with TestClient(create_app(services)) as client:
        run_id = client.post("/api/runs", json={"question": "q", "paper_ids": []}).json()["run_id"]
        _wait(client, run_id, lambda body: body["status"] != "running")
        assert client.delete(f"/api/runs/{run_id}").status_code == 204


def test_delete_unknown_run_is_404(demo_client: TestClient) -> None:
    assert demo_client.delete("/api/runs/nope").status_code == 404
