"""The live token counter: usage frames accumulate and match the manifest."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from web_helpers import complete_run, sse_frames, sse_text

from lise_web.services import WebServices


def test_usage_frames_accumulate_and_match_the_manifest(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, summary = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        frames = sse_frames(sse_text(response))

    usage = [json.loads(data) for _ident, name, data in frames if name == "usage"]
    assert usage, "a run that calls the model must report its tokens while it runs"
    prompts = [int(item["prompt_tokens"]) for item in usage]
    completions = [int(item["completion_tokens"]) for item in usage]
    calls = [int(item["extractor_calls"]) for item in usage]
    assert prompts == sorted(prompts), "the prompt-token total must only grow"
    assert completions == sorted(completions)
    assert calls == sorted(calls)
    assert prompts[-1] > 0 and completions[-1] > 0

    spend = summary["spend"]
    # The last frame is the same number the finished run reports from its
    # manifest: the counter the user watched is not a different quantity.
    assert prompts[-1] == spend["prompt_tokens"]
    assert completions[-1] == spend["completion_tokens"]
    assert calls[-1] == spend["extractor_calls"]

    live = summary["spend_live"]
    assert live["prompt_tokens"] == spend["prompt_tokens"]
    assert live["completion_tokens"] == spend["completion_tokens"]
    assert live["extractor_calls"] == spend["extractor_calls"]


def test_usage_is_replayed_to_a_late_subscriber(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _summary = complete_run(demo_client, demo_services)
    with demo_client.stream("GET", f"/api/runs/{run_id}/events") as response:
        frames = sse_frames(sse_text(response))
    usage = [data for _ident, name, data in frames if name == "usage"]
    assert usage
    # A client that opens the stream after the run ended still sees the
    # counter states, not just silence.
    with demo_client.stream(
        "GET", f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(len(frames) - 1)}
    ) as tail:
        tail_frames = sse_frames(sse_text(tail))
    assert [name for _ident, name, _data in tail_frames] == ["done"]
