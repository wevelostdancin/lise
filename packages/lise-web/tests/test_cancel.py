"""DELETE cancels a run: no new model calls, status cancelled, spend kept."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise_swarm.models import ResearchQuery, SwarmEvent
from lise_web.app import create_app
from lise_web.demo import seed_demo_data
from lise_web.runs import RunRegistry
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


class _SlowZoomAgain:
    def __init__(self, real: object) -> None:
        self._real = real

    def run(self, *args: object, **kwargs: object) -> object:
        return self._real.run(*args, **kwargs)  # type: ignore[attr-defined]

    async def zoom(self, *args: object, **kwargs: object) -> object:
        await asyncio.sleep(0.5)
        return await self._real.zoom(*args, **kwargs)  # type: ignore[attr-defined]


def test_cancel_keeps_the_lineage_a_cancelled_run_already_wrote(tmp_path: Path) -> None:
    """A cancelled run has no manifest; its claims must still export."""
    import io
    import json
    import tarfile

    from lise.packs import verify_pack

    services = seed_demo_data(tmp_path / "work", pace_seconds=0.12)
    with TestClient(create_app(services)) as client:
        run_id = client.post(
            "/api/runs",
            json={"question": services.demo_question, "paper_ids": list(services.demo_paper_ids)},
        ).json()["run_id"]
        body: dict = {}
        for _ in range(600):
            body = client.get(f"/api/runs/{run_id}").json()
            if int(body["counters"].get("claims", 0)) >= 1:
                break
            time.sleep(0.01)
        assert int(body["counters"].get("claims", 0)) >= 1, body
        assert client.delete(f"/api/runs/{run_id}").status_code == 202
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "cancelled"

        pack = client.get(f"/api/runs/{run_id}/pack")
        assert pack.status_code == 200, pack.text
        archive = tmp_path / "cancelled.lise-pack.tar.gz"
        archive.write_bytes(pack.content)
        assert verify_pack(archive).valid
        with tarfile.open(fileobj=io.BytesIO(pack.content), mode="r:gz") as tar:
            rows = [
                json.loads(line)
                for line in tar.extractfile("entities.jsonl").read().decode("utf-8").splitlines()  # type: ignore[union-attr]
                if line.strip()
            ]
        claims = [row for row in rows if row["kind"] == "claim"]
        assert claims, "a cancelled run must export the claims it already wrote"
        lineages = {str(row["payload"].get("lineage", {}).get("run_id")) for row in claims}
        assert len(lineages) == 1 and lineages != {""}


def test_delete_during_a_finished_runs_zoom_stops_only_the_zoom(
    demo_services: WebServices,
) -> None:
    services = replace(demo_services, demo=False, frontend_dist=None)
    real_factory = services.swarm_factory
    services = replace(services, swarm_factory=lambda: _SlowZoomAgain(real_factory()))  # type: ignore[arg-type,return-value]
    with TestClient(create_app(services)) as client:
        run_id, _ = complete_run(client, services)
        zoom = client.post(f"/api/runs/{run_id}/zoom", json={"focus_query": "viability"})
        assert zoom.status_code == 202
        assert client.get(f"/api/runs/{run_id}").json()["zoom_status"] == "running"
        response = client.delete(f"/api/runs/{run_id}")
        assert response.status_code == 202, response.text
        assert response.json() == {"run_id": run_id, "status": "completed", "stopped": "zoom"}
        body = client.get(f"/api/runs/{run_id}").json()
        assert body["status"] == "completed"
        assert body["zoom_status"] == "cancelled"
        assert body["zoom_error"] == "zoom_cancelled"
        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            text = b"".join(stream.iter_bytes()).decode("utf-8")
        assert "follow-up zoom cancelled" in text


def test_a_late_finish_does_not_resurrect_a_cancelled_run(tmp_path: Path) -> None:
    registry_services = seed_demo_data(tmp_path / "registry")

    async def scenario() -> None:
        registry = RunRegistry(registry_services)
        query = ResearchQuery(question="never finishes")
        record = await registry.create(query, {})
        record.task = asyncio.create_task(asyncio.sleep(60))
        await asyncio.sleep(0)
        outcome, stopped = await registry.cancel(record)
        assert (outcome, stopped) == ("cancelling", "run")
        assert record.status == "cancelled"
        await registry.finish(record, object())  # type: ignore[arg-type]
        assert record.status == "cancelled"
        assert record.result is None
        await registry.shutdown()

    asyncio.run(scenario())
