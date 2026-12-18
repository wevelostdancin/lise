"""Transcript round-trip, replay and tamper detection (no model calls)."""

from __future__ import annotations

import hashlib
import json
from typing import Any, NamedTuple

import pytest

from lise.models import ValidationError
from lise.questions import list_versions
from lise_agents.author import Synthesis, record_synthesis
from lise_agents.transcript import (
    TRANSCRIPT_FORMAT,
    ReplayReport,
    canonical_json,
    load_transcript,
    replay_run,
    verify_run,
    write_transcript,
)

QUESTION = "Does compound X reduce tumor growth?"
RESULT_TEXT = "recorded by the tool"
ARGUMENTS = json.dumps({"text": "a synthesis"}, sort_keys=True)


class Saved(NamedTuple):
    transcript: dict[str, Any]
    manifest: dict[str, Any]
    kernel: Any
    artifacts: Any


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _payload(kernel: Any, run_id: str) -> dict[str, Any]:
    with kernel.locked() as conn:
        row = conn.execute("SELECT payload FROM corpus_runs WHERE id = ?", (run_id,)).fetchone()
    return json.loads(row["payload"])


def _set_payload(kernel: Any, run_id: str, payload: dict[str, Any]) -> None:
    with kernel.write_transaction() as conn:
        conn.execute(
            "UPDATE corpus_runs SET payload = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True), run_id),
        )


def _forge(kernel: Any, artifacts: Any, run_id: str, transcript: dict[str, Any]) -> None:
    """Rewrite artifact and manifest consistently, but leave the journal anchor."""
    ref = artifacts.put(canonical_json(transcript))
    kernel.put_artifact(ref.sha256, uri=ref.uri, chars=ref.chars, size=ref.bytes)
    payload = _payload(kernel, run_id)
    payload.update(
        {
            "transcript_sha256": ref.sha256,
            "transcript_uri": ref.uri,
            "transcript_chars": ref.chars,
            "messages_sha256": _sha(canonical_json(transcript["messages"])),
            "calls_sha256": _sha(canonical_json(transcript["calls"])),
            "tool_calls_sha256": _sha(canonical_json(transcript["tool_calls"])),
            "answer": transcript["synthesis"],
            "usage": transcript["usage"],
            "status": transcript["status"],
        }
    )
    _set_payload(kernel, run_id, payload)


def _transcript(corpus: Any, run_id: str) -> dict[str, Any]:
    synthesis = record_synthesis(
        corpus.kernel,
        question_id=None,
        question_text=QUESTION,
        domain="biomed",
        topic_id="topic-17",
        synthesis=Synthesis(
            text="Compound X reduced tumor growth in mice.",
            cited_claim_ids=(corpus.claim_id,),
            limitations=("one small study",),
            confidence="moderate",
        ),
        run_id=run_id,
        session_id="agent-test",
        config_state={
            "model": "test-model",
            "prompt_version": "pv-1",
            "seed": "",
            "temperature": 0.0,
        },
    )
    assistant = {
        "role": "assistant",
        "content": "Recording the synthesis now.",
        "tool_calls": [
            {
                "id": "call-1",
                "type": "function",
                "function": {"name": "record_synthesis", "arguments": ARGUMENTS},
            }
        ],
    }
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": QUESTION},
        assistant,
        {"role": "tool", "tool_call_id": "call-1", "content": RESULT_TEXT},
    ]
    usage = {
        "turns": 1,
        "calls": 1,
        "tool_calls": 1,
        "prompt_tokens": 20,
        "completion_tokens": 8,
        "cached_calls": 0,
        "elapsed_ms": 12,
    }
    return {
        "format": TRANSCRIPT_FORMAT,
        "run_id": run_id,
        "created_at": "2026-12-18T10:00:00Z",
        "completed_at": "2026-12-18T10:00:01Z",
        "brief": {"question": QUESTION, "domain": "biomed"},
        "model": "test-model",
        "prompt_version": "pv-1",
        "tool_schema_sha256": "schema-digest",
        "messages": messages,
        "calls": [
            {
                "seq": 1,
                "assistant_index": 2,
                "call_digest": "request-digest",
                "response_digest": _sha(canonical_json(assistant)),
                "model": "test-model",
                "system_fingerprint": "fp",
                "cached": False,
                "prompt_tokens": 20,
                "completion_tokens": 8,
                "finish_reason": "tool_calls",
            }
        ],
        "tool_calls": [
            {
                "seq": 1,
                "call_id": "call-1",
                "name": "record_synthesis",
                "assistant_index": 2,
                "arguments_sha256": _sha(ARGUMENTS),
                "result_sha256": _sha(RESULT_TEXT),
                "ok": True,
            }
        ],
        "synthesis": synthesis,
        "status": "completed",
        "usage": usage,
        "error": "",
    }


@pytest.fixture
def saved(corpus: Any) -> Saved:
    transcript = _transcript(corpus, corpus.run_id)
    manifest = write_transcript(corpus.kernel, corpus.artifacts, corpus.run_id, transcript)
    return Saved(transcript, manifest, corpus.kernel, corpus.artifacts)


def test_canonical_json_is_stable():
    value = {"b": 1, "a": "ü", "c": [2, 1]}
    assert canonical_json(value) == '{"a":"ü","b":1,"c":[2,1]}'
    assert canonical_json(value) == canonical_json({"c": [2, 1], "a": "ü", "b": 1})


def test_unknown_run_is_a_validation_error(corpus: Any):
    with pytest.raises(ValidationError):
        write_transcript(corpus.kernel, corpus.artifacts, "absent", _transcript(corpus, "absent"))
    with pytest.raises(ValidationError):
        load_transcript(corpus.kernel, corpus.artifacts, "absent")


def test_round_trip_hashes_and_replay(saved: Saved):
    transcript, manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    assert manifest["format"] == TRANSCRIPT_FORMAT
    assert manifest["run_id"] == run_id
    assert manifest["question"] == QUESTION
    assert manifest["answer"] == transcript["synthesis"]
    assert manifest["messages_sha256"] == _sha(canonical_json(transcript["messages"]))
    assert manifest["calls_sha256"] == _sha(canonical_json(transcript["calls"]))
    assert manifest["tool_calls_sha256"] == _sha(canonical_json(transcript["tool_calls"]))
    assert manifest["status"] == "completed"
    assert _payload(kernel, run_id)["transcript_sha256"] == manifest["transcript_sha256"]
    assert load_transcript(kernel, artifacts, run_id) == transcript

    report = verify_run(kernel, artifacts, run_id)
    assert isinstance(report, ReplayReport)
    assert report.ok and report.status == "completed" and report.errors == ()

    replay = replay_run(kernel, artifacts, run_id)
    assert replay["ok"] is True
    assert replay["status"] == "completed"
    assert replay["answer"]["version"] == transcript["synthesis"]["version"]
    assert replay["answer"]["answer_sha256"] == transcript["synthesis"]["answer_sha256"]
    assert replay["answer"]["cited_tokens"] == transcript["synthesis"]["cited_tokens"]
    assert len(replay["claims"]) == 1
    assert replay["claims"][0]["text"] == "Compound X reduced tumor growth"
    assert replay["hypotheses"] == []
    assert replay["usage"] == transcript["usage"]
    assert replay["transcript_sha256"] == manifest["transcript_sha256"]


def test_manifest_tamper_is_detected(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    payload = _payload(kernel, run_id)
    payload["messages_sha256"] = "0" * 64
    _set_payload(kernel, run_id, payload)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("messages_sha256" in error for error in report.errors)
    assert replay_run(kernel, artifacts, run_id)["ok"] is False


def test_removed_tool_message_is_detected(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    modified = json.loads(json.dumps(transcript))
    del modified["messages"][3]
    _forge(kernel, artifacts, run_id, modified)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("tool" in error for error in report.errors)
    assert any("anchor" in error for error in report.errors)


def test_tampered_transcript_artifact_is_detected(saved: Saved):
    transcript, manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    forged = json.loads(json.dumps(transcript))
    forged["messages"][2]["content"] = "changed after the fact"
    artifacts._texts[manifest["transcript_sha256"]] = json.dumps(forged)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("sha256" in error for error in report.errors)


@pytest.mark.parametrize("field,value", [("answer_sha256", "0" * 64), ("version", 99)])
def test_answer_version_tamper_is_detected(saved: Saved, field: str, value: Any):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    modified = json.loads(json.dumps(transcript))
    modified["synthesis"][field] = value
    _forge(kernel, artifacts, run_id, modified)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("version" in error or "sha256" in error for error in report.errors)
    assert any("anchor" in error for error in report.errors)


def test_a_consistent_rewrite_is_caught_by_the_journal_anchor(saved: Saved):
    """Even a fully re-hashed transcript/manifest pair cannot replace the anchor."""
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    modified = json.loads(json.dumps(transcript))
    modified["messages"][2]["content"] = "rewritten after the fact"
    modified["calls"][0]["response_digest"] = _sha(canonical_json(modified["messages"][2]))
    _forge(kernel, artifacts, run_id, modified)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("anchor" in error for error in report.errors)


def test_write_transcript_cannot_replace_a_finalized_run(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    modified = json.loads(json.dumps(transcript))
    modified["messages"][2]["content"] = "rewritten"
    with pytest.raises(ValidationError, match="already finalized"):
        write_transcript(kernel, artifacts, transcript["run_id"], modified)


def test_wrong_call_and_tool_digests_are_detected(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    modified = json.loads(json.dumps(transcript))
    modified["calls"][0]["response_digest"] = "0" * 64
    modified["tool_calls"][0]["arguments_sha256"] = "1" * 64
    modified["tool_calls"][0]["result_sha256"] = "2" * 64
    _forge(kernel, artifacts, run_id, modified)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    text = " ".join(report.errors)
    assert "response_digest" in text
    assert "arguments_sha256" in text
    assert "result_sha256" in text


def test_a_synthesis_needs_a_successful_tool_call(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    modified = json.loads(json.dumps(transcript))
    modified["tool_calls"][0]["ok"] = False
    _forge(kernel, artifacts, run_id, modified)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("record_synthesis" in error for error in report.errors)


def test_status_and_usage_mismatch_is_detected(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    payload = _payload(kernel, run_id)
    payload["status"] = "failed"
    payload["usage"] = {"turns": 99}
    _set_payload(kernel, run_id, payload)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    text = " ".join(report.errors)
    assert "status" in text and "usage" in text


def test_load_transcript_rejects_a_forged_format(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    modified = json.loads(json.dumps(transcript))
    modified["format"] = "lise.agent/999"
    _forge(kernel, artifacts, run_id, modified)
    with pytest.raises(ValidationError, match="format"):
        load_transcript(kernel, artifacts, run_id)


def test_missing_run_reports_status(corpus: Any):
    report = verify_run(corpus.kernel, corpus.artifacts, "not-a-run")
    assert report.ok is False
    assert report.run_id == "not-a-run"
    assert report.status == "missing"
    assert report.errors
    replay = replay_run(corpus.kernel, corpus.artifacts, "not-a-run")
    assert replay["ok"] is False and replay["status"] == "missing"


def test_manifest_answer_must_match_transcript(saved: Saved):
    transcript, _manifest, kernel, artifacts = saved
    run_id = transcript["run_id"]
    payload = _payload(kernel, run_id)
    payload["answer"] = {"bogus": True}
    _set_payload(kernel, run_id, payload)
    report = verify_run(kernel, artifacts, run_id)
    assert not report.ok
    assert any("answer" in error for error in report.errors)


def test_stored_version_is_real(corpus: Any):
    transcript = _transcript(corpus, corpus.run_id)
    versions = list_versions(corpus.kernel, transcript["synthesis"]["question_id"])
    assert [v["version"] for v in versions] == [1]
    assert versions[0]["answer_sha256"] == transcript["synthesis"]["answer_sha256"]
    assert versions[0]["run_id"] == corpus.run_id
    assert versions[0]["cited_tokens"]
