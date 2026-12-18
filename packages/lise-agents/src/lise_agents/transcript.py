"""Append-only agent transcripts and audits that never call the model.

The transcript lives in the artifact store; the run payload holds a compact
manifest of digests. Verification only reads both and reports every mismatch.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, TypeGuard

from lise.artifacts import ArtifactStore
from lise.decisions import list_decisions, record_decision
from lise.kernel import LiseStore
from lise.models import ValidationError
from lise.questions import list_versions

__all__ = [
    "TRANSCRIPT_FORMAT",
    "ReplayReport",
    "canonical_json",
    "load_transcript",
    "replay_run",
    "verify_run",
    "write_transcript",
]

TRANSCRIPT_FORMAT = "lise.agent/1"


@dataclass(frozen=True)
class ReplayReport:
    """The result of a read-only audit; every problem is an error string."""

    ok: bool
    run_id: str
    status: str
    errors: tuple[str, ...]
    answer: Mapping[str, Any] | None = None


def canonical_json(value: Any) -> str:
    """One byte-identical JSON serialisation for every digest in this module."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _digest(value: Any) -> str:
    return _sha(canonical_json(value))


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _question_of(transcript: Mapping[str, Any]) -> str:
    brief = transcript.get("brief")
    if isinstance(brief, Mapping):
        value = brief.get("question", "")
        return value if isinstance(value, str) else ""
    return brief if isinstance(brief, str) else ""


def _anchors(store: LiseStore, run_id: str) -> list[Mapping[str, Any]]:
    """The append-only journal rows that pin one run's final transcript."""
    return [
        row["payload"]
        for row in list_decisions(store, run_id, limit=10**6)
        if isinstance(row.get("payload"), Mapping)
        and "transcript_sha256" in row["payload"]
        and "manifest_sha256" in row["payload"]
    ]


def write_transcript(
    store: LiseStore,
    artifacts: ArtifactStore,
    run_id: str,
    transcript: Mapping[str, Any],
) -> dict[str, Any]:
    """Store one transcript and pin its manifest in the append-only journal.

    A run is finalized once: the transcript hash is anchored in agent_decisions,
    whose triggers refuse UPDATE/DELETE, so a later call cannot silently replace
    an already recorded transcript.
    """
    if store.get_run(run_id) is None:
        raise ValidationError(f"unknown run {run_id!r}")
    if not isinstance(transcript, Mapping):
        raise ValidationError("transcript must be a mapping")
    if _anchors(store, run_id):
        raise ValidationError(f"run {run_id!r} transcript is already finalized")
    try:
        text = canonical_json(transcript)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"transcript is not JSON-serializable: {exc}") from exc

    ref = artifacts.put(text)
    store.put_artifact(ref.sha256, uri=ref.uri, chars=ref.chars, size=ref.bytes)
    messages = transcript.get("messages", [])
    calls = transcript.get("calls", [])
    tool_calls = transcript.get("tool_calls", [])
    manifest = {
        "format": TRANSCRIPT_FORMAT,
        "run_id": run_id,
        "question": _question_of(transcript),
        "model": transcript.get("model", ""),
        "prompt_version": transcript.get("prompt_version", ""),
        "tool_schema_sha256": transcript.get("tool_schema_sha256", ""),
        "transcript_sha256": ref.sha256,
        "transcript_uri": ref.uri,
        "transcript_chars": ref.chars,
        "messages_sha256": _digest(messages),
        "calls_sha256": _digest(calls),
        "tool_calls_sha256": _digest(tool_calls),
        "answer": transcript.get("synthesis"),
        "usage": transcript.get("usage", {}),
        "status": transcript.get("status", ""),
        "error": transcript.get("error", ""),
        "created_at": transcript.get("created_at", ""),
        "completed_at": transcript.get("completed_at", ""),
    }
    usage = transcript.get("usage")
    prompt_tokens = int(usage.get("prompt_tokens", 0)) if isinstance(usage, Mapping) else 0
    completion_tokens = int(usage.get("completion_tokens", 0)) if isinstance(usage, Mapping) else 0
    with store.write_transaction() as conn:
        row = conn.execute("SELECT payload FROM corpus_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise ValidationError(f"unknown run {run_id!r}")
        payload = json.loads(row["payload"])
        if not isinstance(payload, dict):
            raise ValidationError(f"run payload for {run_id!r} is not an object")
        payload.update(manifest)
        cursor = conn.execute(
            "UPDATE corpus_runs SET payload = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True), run_id),
        )
        if cursor.rowcount == 0:
            raise ValidationError(f"could not update run {run_id!r}")
        # The anchor lives in the append-only journal: a consistent rewrite of
        # the transcript and the manifest can no longer pass verification.
        record_decision(
            store,
            run_id,
            stage="select",
            subject_kind="query",
            subject_id=run_id,
            action="verified",
            reason="agent run transcript finalized",
            model=str(transcript.get("model", "")),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            payload={
                "transcript_sha256": ref.sha256,
                "manifest_sha256": _digest(payload),
            },
        )
    return manifest


def load_transcript(store: LiseStore, artifacts: ArtifactStore, run_id: str) -> dict[str, Any]:
    """Read the transcript named by a run manifest, checking its digest."""
    run = store.get_run(run_id)
    if run is None:
        raise ValidationError(f"unknown run {run_id!r}")
    payload = run.get("payload")
    if not isinstance(payload, Mapping):
        raise ValidationError(f"run payload for {run_id!r} is not an object")
    sha = payload.get("transcript_sha256")
    if not isinstance(sha, str) or not sha:
        raise ValidationError(f"run {run_id!r} has no transcript")
    try:
        text = artifacts.get(sha)
    except (LookupError, ValueError, OSError) as exc:
        raise ValidationError(f"transcript artifact {sha!r} is unreadable: {exc}") from exc
    if _sha(text) != sha:
        raise ValidationError(f"transcript artifact digest does not match {sha!r}")
    try:
        data = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"transcript is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("transcript must be an object")
    if data.get("format") != TRANSCRIPT_FORMAT:
        raise ValidationError(f"unsupported transcript format {data.get('format')!r}")
    if data.get("run_id") != run_id:
        raise ValidationError(f"transcript names run {data.get('run_id')!r}, not {run_id!r}")
    return data


def _verify_sections(
    data: Mapping[str, Any],
    payload: Mapping[str, Any],
    errors: list[str],
) -> dict[str, list[Any]]:
    sections: dict[str, list[Any]] = {}
    for name in ("messages", "calls", "tool_calls"):
        value = data.get(name)
        if not isinstance(value, list):
            errors.append(f"{name} must be a list")
            value = []
        sections[name] = value
        if payload.get(f"{name}_sha256") != _digest(value):
            errors.append(f"{name}_sha256 does not match the transcript")
    return sections


def _verify_calls(calls: list[Any], messages: list[Any], errors: list[str]) -> None:
    for call in calls:
        if not isinstance(call, Mapping):
            errors.append("every call must be an object")
            continue
        index = call.get("assistant_index")
        if not _is_int(index) or not 0 <= index < len(messages):
            errors.append(f"call assistant_index {index!r} is out of range")
            continue
        message = messages[index]
        if not isinstance(message, Mapping) or message.get("role") != "assistant":
            errors.append(f"call at index {index} does not point at an assistant message")
            continue
        if _digest(message) != call.get("response_digest"):
            errors.append(f"call at index {index} has a wrong response_digest")
        if not isinstance(call.get("call_digest"), str) or not call["call_digest"]:
            errors.append(f"call at index {index} has no call_digest")


def _verify_tool_calls(tool_calls: list[Any], messages: list[Any], errors: list[str]) -> None:
    for tool_call in tool_calls:
        if not isinstance(tool_call, Mapping):
            errors.append("every tool call must be an object")
            continue
        index = tool_call.get("assistant_index")
        call_id = tool_call.get("call_id")
        if not _is_int(index) or not 0 <= index < len(messages):
            errors.append(f"tool call {call_id!r} has an out-of-range assistant_index")
            continue
        assistant = messages[index]
        if not isinstance(assistant, Mapping) or assistant.get("role") != "assistant":
            errors.append(f"tool call {call_id!r} does not point at an assistant message")
            continue
        entries = assistant.get("tool_calls")
        match: Mapping[str, Any] | None = None
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, Mapping) and entry.get("id") == call_id:
                    match = entry
                    break
        if match is None:
            errors.append(f"tool call {call_id!r} is not in its assistant message")
        else:
            function = match.get("function")
            if not isinstance(function, Mapping) or function.get("name") != tool_call.get("name"):
                errors.append(f"tool call {call_id!r} has a wrong name")
            elif _sha(str(function.get("arguments", ""))) != tool_call.get("arguments_sha256"):
                errors.append(f"tool call {call_id!r} has a wrong arguments_sha256")
        result: Mapping[str, Any] | None = None
        for position in range(index + 1, len(messages)):
            message = messages[position]
            if (
                isinstance(message, Mapping)
                and message.get("role") == "tool"
                and message.get("tool_call_id") == call_id
            ):
                result = message
                break
        if result is None:
            errors.append(f"tool result for {call_id!r} is missing")
        elif _sha(str(result.get("content", ""))) != tool_call.get("result_sha256"):
            errors.append(f"tool result for {call_id!r} has a wrong result_sha256")


def _citation_exists(store: LiseStore, token: str) -> bool:
    with store.locked() as conn:
        row = conn.execute(
            "SELECT 1 FROM corpus_entities"
            " WHERE json_extract(payload, '$.citation_token') = ? LIMIT 1",
            (token,),
        ).fetchone()
    return row is not None


def _verify_synthesis(
    store: LiseStore,
    run_id: str,
    synthesis: Any,
    status: str,
    errors: list[str],
) -> None:
    if status == "completed" and not isinstance(synthesis, Mapping):
        errors.append("a completed run needs a synthesis")
    if not isinstance(synthesis, Mapping):
        return
    question_id = synthesis.get("question_id")
    version = synthesis.get("version")
    digest = synthesis.get("answer_sha256")
    if not isinstance(question_id, str) or not question_id:
        errors.append("synthesis needs a question_id")
        return
    if not _is_int(version):
        errors.append("synthesis needs an integer version")
        return
    if not isinstance(digest, str) or not digest:
        errors.append("synthesis needs an answer_sha256")
        return
    try:
        versions = list_versions(store, question_id)
    except (ValidationError, ValueError) as exc:
        errors.append(f"synthesis question cannot be read: {exc}")
        return
    row = next((item for item in versions if item.get("version") == version), None)
    if row is None:
        errors.append(f"synthesis version {version} is not stored for {question_id!r}")
        return
    if row.get("run_id") != run_id:
        errors.append("synthesis version belongs to another run")
    if row.get("answer_sha256") != digest:
        errors.append("synthesis answer_sha256 does not match the stored version")
    answer = row.get("answer")
    if isinstance(answer, Mapping):
        cited = answer.get("cited_claim_ids", [])
        if isinstance(cited, list):
            for claim_id in cited:
                entity = store.corpus().get(str(claim_id))
                if entity is None or entity.kind != "claim":
                    errors.append(f"cited claim {claim_id!r} does not exist")
    tokens = row.get("cited_tokens", [])
    if isinstance(tokens, list):
        for token in tokens:
            if not isinstance(token, str) or not _citation_exists(store, token):
                errors.append(f"cited token {token!r} is not in the corpus")


def _verify_anchor(
    store: LiseStore, run_id: str, run_payload: Mapping[str, Any], errors: list[str]
) -> None:
    anchors = _anchors(store, run_id)
    if len(anchors) != 1:
        errors.append(f"expected exactly one journal transcript anchor, found {len(anchors)}")
        return
    anchor = anchors[0]
    if anchor.get("transcript_sha256") != run_payload.get("transcript_sha256"):
        errors.append("journal anchor transcript_sha256 does not match the manifest")
    if anchor.get("manifest_sha256") != _digest(run_payload):
        errors.append("journal anchor manifest_sha256 does not match the run manifest")


def _verify_synthesis_tool(
    tool_calls: list[Any], synthesis: Any, status: str, errors: list[str]
) -> None:
    if synthesis is None and status != "completed":
        return
    ok_calls = [
        item
        for item in tool_calls
        if isinstance(item, Mapping)
        and item.get("name") == "record_synthesis"
        and item.get("ok") is True
    ]
    if not ok_calls:
        errors.append("a synthesis needs a successful record_synthesis tool call")
    if status == "completed" and not ok_calls:
        errors.append("a completed run needs a successful record_synthesis tool call")


def verify_run(store: LiseStore, artifacts: ArtifactStore, run_id: str) -> ReplayReport:
    """Check every recorded claim about one run without writing or calling a model."""
    run = store.get_run(run_id)
    if run is None:
        return ReplayReport(False, run_id, "missing", (f"unknown run {run_id!r}",))
    payload = run.get("payload")
    if not isinstance(payload, Mapping):
        return ReplayReport(False, run_id, "", ("run payload is not an object",))
    errors: list[str] = []
    status = str(payload.get("status", "") or "")
    if payload.get("format") != TRANSCRIPT_FORMAT:
        errors.append(f"manifest format is not {TRANSCRIPT_FORMAT!r}")

    sha = payload.get("transcript_sha256")
    if not isinstance(sha, str) or not sha:
        errors.append("manifest has no transcript_sha256")
        return ReplayReport(False, run_id, status, tuple(errors))
    record = store.get_artifact(sha)
    if record is None:
        errors.append(f"transcript artifact {sha!r} is not registered")
    try:
        text = artifacts.get(sha)
    except (LookupError, ValueError, OSError) as exc:
        errors.append(f"transcript artifact is unreadable: {exc}")
        text = ""
    if text and _sha(text) != sha:
        errors.append("transcript artifact sha256 mismatch")
    if text and "transcript_chars" in payload and payload["transcript_chars"] != len(text):
        errors.append("transcript_chars does not match the artifact")

    data: Mapping[str, Any] = {}
    if text:
        try:
            decoded = json.loads(text)
        except (TypeError, ValueError) as exc:
            errors.append(f"transcript is not JSON: {exc}")
        else:
            if isinstance(decoded, Mapping):
                data = decoded
            else:
                errors.append("transcript must be an object")
    if data.get("format") != TRANSCRIPT_FORMAT:
        errors.append(f"transcript format is not {TRANSCRIPT_FORMAT!r}")
    if data.get("run_id") != run_id:
        errors.append("transcript run_id does not match the manifest")
    if data.get("status") != payload.get("status"):
        errors.append("transcript status does not match the manifest")
    if data.get("usage") != payload.get("usage"):
        errors.append("transcript usage does not match the manifest")
    synthesis = data.get("synthesis")
    if synthesis != payload.get("answer"):
        errors.append("manifest answer does not match the transcript synthesis")

    _verify_anchor(store, run_id, payload, errors)
    sections = _verify_sections(data, payload, errors)
    messages = sections["messages"]
    _verify_calls(sections["calls"], messages, errors)
    _verify_tool_calls(sections["tool_calls"], messages, errors)
    _verify_synthesis_tool(sections["tool_calls"], synthesis, status, errors)
    _verify_synthesis(store, run_id, synthesis, status, errors)
    answer = synthesis if isinstance(synthesis, Mapping) else None
    return ReplayReport(not errors, run_id, status, tuple(errors), answer)


def replay_run(store: LiseStore, artifacts: ArtifactStore, run_id: str) -> dict[str, Any]:
    """Return the audited answer and its provenance; no writes, no model calls."""
    report = verify_run(store, artifacts, run_id)
    if not report.ok:
        return {
            "ok": False,
            "run_id": run_id,
            "status": report.status,
            "errors": list(report.errors),
        }
    run = store.get_run(run_id)
    if run is None:  # pragma: no cover - verify_run has already checked this
        return {"ok": False, "run_id": run_id, "status": "missing", "errors": []}
    payload = run["payload"]
    transcript = load_transcript(store, artifacts, run_id)
    synthesis = report.answer or {}
    question_id = synthesis.get("question_id")
    version = synthesis.get("version")
    answer: dict[str, Any] | None = None
    claims: list[dict[str, Any]] = []
    hypotheses: list[dict[str, Any]] = []
    if isinstance(question_id, str) and question_id and _is_int(version):
        row = next(
            (item for item in list_versions(store, question_id) if item.get("version") == version),
            None,
        )
        if row is None:  # pragma: no cover - verify_run has already checked this
            return {"ok": False, "run_id": run_id, "status": report.status, "errors": []}
        answer_payload = row["answer"]
        answer = {
            "question_id": question_id,
            "version": version,
            "answer_sha256": row["answer_sha256"],
            "payload": answer_payload,
            "cited_tokens": row["cited_tokens"],
        }
        corpus = store.corpus()
        for claim_id in answer_payload.get("cited_claim_ids", []):
            entity = corpus.get(str(claim_id))
            if entity is not None and entity.kind == "claim":
                claims.append(dict(entity.payload))
        for hypothesis_id in answer_payload.get("hypothesis_ids", []):
            entity = corpus.get(str(hypothesis_id))
            if entity is not None and entity.kind == "hypothesis":
                hypotheses.append(dict(entity.payload))
    return {
        "ok": True,
        "run_id": run_id,
        "status": report.status,
        "answer": answer,
        "claims": claims,
        "hypotheses": hypotheses,
        "usage": transcript.get("usage", {}),
        "transcript_sha256": payload["transcript_sha256"],
    }
