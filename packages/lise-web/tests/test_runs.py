"""Run lifecycle, POST validation and Server-Sent Events replay."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from web_helpers import complete_run, sse_frames, sse_text

from lise_swarm.models import ResearchQuery
from lise_web.app import create_app
from lise_web.demo import seed_demo_data
from lise_web.runs import RunRegistry
from lise_web.services import WebServices

_frames = sse_frames
_sse_text = sse_text


def test_post_validation_rejects_blank_question(demo_client: TestClient) -> None:
    response = demo_client.post("/api/runs", json={"question": "   "})
    assert response.status_code == 422


def test_post_validation_rejects_out_of_bounds(demo_client: TestClient) -> None:
    for payload in (
        {"question": "q", "max_abstracts": 0},
        {"question": "q", "max_fulltexts": 41},
        {"question": "q", "token_budget": 999},
        {"question": "q", "year_from": "2010"},
        {"question": "q", "paper_ids": "not-a-list"},
    ):
        assert demo_client.post("/api/runs", json=payload).status_code == 422


def test_post_validation_rejects_overlong_question(demo_client: TestClient) -> None:
    assert demo_client.post("/api/runs", json={"question": "x" * 2001}).status_code == 422


def test_post_validation_rejects_unknown_domain_and_bad_years(
    demo_client: TestClient,
) -> None:
    assert (
        demo_client.post("/api/runs", json={"question": "q", "domain": "not_a_domain"}).status_code
        == 422
    )
    assert (
        demo_client.post(
            "/api/runs", json={"question": "q", "year_from": 2026, "year_to": 2010}
        ).status_code
        == 422
    )


def test_post_validation_rejects_bad_paper_ids(demo_client: TestClient) -> None:
    assert (
        demo_client.post("/api/runs", json={"question": "q", "paper_ids": ["a"] * 501}).status_code
        == 422
    )
    for bad in ("../etc/passwd", "", "a" * 129, "with space"):
        assert (
            demo_client.post("/api/runs", json={"question": "q", "paper_ids": [bad]}).status_code
            == 422
        ), bad


def test_post_returns_201_with_running_plan(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    response = demo_client.post(
        "/api/runs",
        json={
            "question": demo_services.demo_question,
            "paper_ids": list(demo_services.demo_paper_ids),
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "running"
    assert body["run_id"].startswith("web-")
    assert body["plan"]["domain"] == "biomed"
    assert "terms" in body["plan"]


def test_list_runs_is_newest_first(demo_client: TestClient, demo_services: WebServices) -> None:
    for question in ("first question", "second question"):
        demo_client.post("/api/runs", json={"question": question, "paper_ids": []})
    runs = demo_client.get("/api/runs").json()["runs"]
    assert len(runs) == 2
    assert runs[0]["question"] == "second question"
    assert set(runs[0]) == {"run_id", "question", "status", "created_at"}


def test_history_never_evicts_a_running_record(demo_services: WebServices) -> None:
    """A bounded history may only drop finished runs, never a live task."""
    query = ResearchQuery(question="q", max_abstracts=1, max_fulltexts=1)

    async def scenario() -> None:
        registry = RunRegistry(demo_services, max_history=1)
        first = await registry.create(query, {})
        registry.start(first, query, ())
        await asyncio.sleep(0)
        second = await registry.create(query, {})
        registry.start(second, query, ())
        assert registry.peek(first.run_id) is not None
        await registry.shutdown()

    asyncio.run(scenario())


def test_identical_questions_get_distinct_run_ids(demo_client: TestClient) -> None:
    payload = {"question": "same question", "paper_ids": []}
    first = demo_client.post("/api/runs", json=payload).json()["run_id"]
    second = demo_client.post("/api/runs", json=payload).json()["run_id"]
    assert first != second


def test_run_summary_shape(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, body = complete_run(demo_client, demo_services)
    assert body["status"] == "completed"
    assert body["run_id"] == run_id
    assert body["finished_at"]
    assert body["manifest_sha256"]
    assert body["error"] is None
    assert set(body["spend"]) == {
        "prompt_tokens",
        "completion_tokens",
        "extractor_calls",
        "resumed_papers",
        "rejected_claims",
        "refused_arms",
    }
    funnel = body["prisma"]
    assert {"identified", "screened", "eligible", "included", "stages", "summary"} <= set(funnel)
    assert funnel["summary"] == funnel["stages"]
    assert funnel["identified"] == 8
    assert funnel["screened"] == 6
    assert funnel["included"] >= 1


def test_unknown_run_endpoints_are_404(demo_client: TestClient) -> None:
    for path in (
        "/api/runs/nope",
        "/api/runs/nope/matrix",
        "/api/runs/nope/contexts",
        "/api/runs/nope/falsification",
        "/api/runs/nope/prisma",
        "/api/runs/nope/bio",
        "/api/runs/nope/events",
    ):
        assert demo_client.get(path).status_code == 404, path


def test_sse_frames_and_replay(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        frames = _frames(_sse_text(response))
    # Usage frames interleave with the waves; the skeleton of the stream is
    # still three waves followed by exactly one terminal frame.
    waves = [frame for frame in frames if frame[1] != "usage"]
    assert [frame[1] for frame in waves] == ["wave", "wave", "wave", "done"]
    ids = [int(frame[0]) for frame in frames]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    assert any(frame[1] == "usage" for frame in frames)
    assert "stage" in waves[0][2] and "counters" in waves[0][2]
    assert '"status":"completed"' in waves[-1][2]

    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as replay:
        replayed = _frames(_sse_text(replay))
    assert replayed == frames


def test_sse_last_event_id_header(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream(
        "GET", f"/api/runs/{run_id}/events", headers={"Last-Event-ID": "2"}
    ) as response:
        frames = _frames(_sse_text(response))
    assert all(int(frame[0]) > 2 for frame in frames)
    assert frames[-1][1] == "done"


def test_sse_query_last_event_id(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events?last_event_id=3") as response:
        frames = _frames(_sse_text(response))
    assert frames and all(int(frame[0]) > 3 for frame in frames)
    assert frames[-1][1] == "done"


def test_sse_header_wins_over_query(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        full = _frames(_sse_text(response))
    last_id = full[-1][0]
    with demo_client.stream(
        "GET",
        f"/api/runs/{run_id}/events?last_event_id=0",
        headers={"Last-Event-ID": last_id},
    ) as response:
        frames = _frames(_sse_text(response))
    # The header suppresses the query; reconnecting exactly at the terminal
    # frame still has to learn that the run ended (idempotent done frame).
    assert [(frame[0], frame[1]) for frame in frames] == [(last_id, "done")]


def test_sse_reconnect_past_terminal_reports_done(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream(
        "GET", f"/api/runs/{run_id}/events", headers={"Last-Event-ID": "999"}
    ) as response:
        frames = _frames(_sse_text(response))
    assert [frame[1] for frame in frames] == ["done"]
    assert '"status":"completed"' in frames[0][2]


def test_sse_invalid_last_event_id_is_ignored(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events?last_event_id=abc") as response:
        frames = _frames(_sse_text(response))
    assert [frame[1] for frame in frames if frame[1] != "usage"] == [
        "wave",
        "wave",
        "wave",
        "done",
    ]


def test_shutdown_cancels_an_in_flight_run_without_hanging(tmp_path: Path) -> None:
    """The app lifespan must stop a running task while the loop is still alive."""
    services = seed_demo_data(tmp_path / "work", pace_seconds=0.2)
    started = time.monotonic()
    with TestClient(create_app(services)) as client:
        response = client.post(
            "/api/runs",
            json={"question": services.demo_question, "paper_ids": list(services.demo_paper_ids)},
        )
        assert response.status_code == 201
        time.sleep(0.1)
    assert time.monotonic() - started < 10.0


def test_only_one_completion_frame(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        frames = _frames(_sse_text(response))
    assert sum(1 for frame in frames if frame[1] == "done") == 1


class _BrokenSwarm:
    def run(self, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("SECRET upstream traceback /private/keys")


def test_error_frame_is_short_and_logged(demo_services: WebServices) -> None:
    broken = replace(demo_services, swarm_factory=_BrokenSwarm)
    with TestClient(create_app(broken)) as client:
        response = client.post("/api/runs", json={"question": "break it", "paper_ids": []})
        assert response.status_code == 201
        run_id = response.json()["run_id"]
        for _ in range(200):
            summary = client.get(f"/api/runs/{run_id}").json()
            if summary["status"] != "running":
                break
        assert summary["status"] == "failed"
        with client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            text = _sse_text(stream)
    assert "SECRET" not in text
    assert "/private/keys" not in text
    assert '"code":"internal_error"' in text
    assert summary["error"] == "internal_error"


def test_eviction_drops_the_swarm_id_alias(demo_services: WebServices) -> None:
    """An alias must die with its record, or a reused web id revives it."""
    from types import SimpleNamespace

    query = ResearchQuery(question="alias question")

    async def scenario() -> None:
        registry = RunRegistry(demo_services, max_history=1)
        first = await registry.create(query, {})
        await registry.finish(first, SimpleNamespace(run_id="swarm-alias-1"))  # type: ignore[arg-type]
        assert registry.peek("swarm-alias-1") is first
        second = await registry.create(query, {})
        assert registry.peek(second.run_id) is second
        # Creating the second run evicted the first one and its alias.
        assert registry.peek("swarm-alias-1") is None
        third = await registry.create(query, {})
        assert third.run_id == first.run_id, "the web id of an evicted run is reusable"
        assert registry.peek("swarm-alias-1") is None, "a reused web id must not revive the alias"
        await registry.shutdown()

    asyncio.run(scenario())
