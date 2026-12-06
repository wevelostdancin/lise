"""A run outlives a closed SSE tab; a late tab resumes without duplicates."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

from fastapi.testclient import TestClient
from web_helpers import complete_run, sse_frames, sse_text

from lise_web.app import create_app
from lise_web.demo import seed_demo_data
from lise_web.services import WebServices

Frame = tuple[str, str, str]


def _take_frames(lines: Iterator[str], count: int) -> list[Frame]:
    """Read a fixed number of SSE frames, then leave the stream mid-flight.

    Heartbeats are comments and are skipped by sse_frames. The iterator is
    deliberately not drained: leaving it mid-stream is the client disconnect
    under test.
    """
    frames: list[Frame] = []
    block: list[str] = []
    for line in lines:
        if line:
            block.append(line)
            continue
        if block:
            frames.extend(sse_frames("\n".join(block) + "\n\n"))
            block = []
            if len(frames) >= count:
                return frames[:count]
    return frames


def _wait_completed(client: TestClient, run_id: str) -> dict:
    for _ in range(600):
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] != "running":
            return body
        time.sleep(0.01)
    raise AssertionError(f"run {run_id} never finished: {body}")


def _start(client: TestClient, services: WebServices) -> str:
    response = client.post(
        "/api/runs",
        json={"question": services.demo_question, "paper_ids": list(services.demo_paper_ids)},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["run_id"])


def test_disconnect_does_not_cancel_and_the_manifest_is_written(tmp_path: Path) -> None:
    """Closing the tab mid-run only stops the stream, not the swarm task."""
    services = seed_demo_data(tmp_path / "work", pace_seconds=0.12)
    app = create_app(services)
    with TestClient(app) as client:
        run_id = _start(client, services)
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "running"

        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            first = _take_frames(stream.iter_lines(), 2)
        assert len(first) == 2
        assert all(frame[1] != "done" for frame in first), "the run finished before the disconnect"
        last_id = int(first[-1][0])

        summary = _wait_completed(client, run_id)
        assert summary["status"] == "completed", summary
        assert summary["manifest_sha256"]
        record = app.state.registry.peek(run_id)
        assert record is not None and record.swarm_run_id
        manifest = services.store.get_run(record.swarm_run_id)
        assert manifest is not None, "a completed run must leave a manifest in the database"
        assert manifest["payload"]

        with client.stream("GET", f"/api/runs/{run_id}/events?since={last_id}") as stream:
            resumed = sse_frames(sse_text(stream))
        ids = [int(frame[0]) for frame in resumed]
        assert ids, "the resumed stream must carry the frames the closed tab missed"
        assert all(value > last_id for value in ids), "resume replayed an already seen event"
        assert len(ids) == len(set(ids)), "resume duplicated an event"
        ordered = [int(frame[0]) for frame in first] + ids
        assert ordered == sorted(ordered)
        assert any(frame[1] == "wave" for frame in resumed)
        assert resumed[-1][1] == "done"
        assert '"status":"completed"' in resumed[-1][2]


def test_since_replays_only_events_after_the_given_id(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        full = sse_frames(sse_text(response))
    assert len(full) > 2

    middle = int(full[1][0])
    with demo_client.stream("GET", f"/api/runs/{run_id}/events?since={middle}") as response:
        resumed = sse_frames(sse_text(response))
    assert resumed == [frame for frame in full if int(frame[0]) > middle]
    assert len({frame[0] for frame in resumed}) == len(resumed)


def test_since_past_the_terminal_frame_still_reports_done(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events?since=999999") as response:
        frames = sse_frames(sse_text(response))
    assert [frame[1] for frame in frames] == ["done"]
    assert '"status":"completed"' in frames[0][2]


def test_last_event_id_header_wins_over_since(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        full = sse_frames(sse_text(response))
    terminal_id = full[-1][0]
    with demo_client.stream(
        "GET",
        f"/api/runs/{run_id}/events?since=0",
        headers={"Last-Event-ID": terminal_id},
    ) as response:
        frames = sse_frames(sse_text(response))
    assert [(frame[0], frame[1]) for frame in frames] == [(terminal_id, "done")]


def test_invalid_since_is_ignored(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events?since=abc") as response:
        frames = sse_frames(sse_text(response))
    assert [frame[1] for frame in frames if frame[1] != "usage"] == [
        "wave",
        "wave",
        "wave",
        "done",
    ]


def test_delete_still_cancels_after_a_tab_closed(tmp_path: Path) -> None:
    """A disconnect never removes the one cancellation lever: DELETE."""
    services = seed_demo_data(tmp_path / "work", pace_seconds=0.3)
    app = create_app(services)
    with TestClient(app) as client:
        run_id = _start(client, services)
        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            first = _take_frames(stream.iter_lines(), 1)
        assert first and first[0][1] != "done"

        response = client.delete(f"/api/runs/{run_id}")
        assert response.status_code == 202, response.text
        assert response.json() == {"run_id": run_id, "status": "cancelled", "stopped": "run"}
        assert client.get(f"/api/runs/{run_id}").json()["status"] == "cancelled"
        record = app.state.registry.peek(run_id)
        assert record is not None and record.swarm_run_id
        assert services.store.get_run(record.swarm_run_id) is None
