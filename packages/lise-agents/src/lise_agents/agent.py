"""A bounded OpenAI-compatible tool loop that records everything it does.

The model decides which tools to call; lise validates and writes. Every model
answer and framed tool result is kept for a later, model-free audit.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore
from lise.llm import DEFAULT_BASE_URL, ChatRequest, ChatResponse, ToolCall
from lise.models import ValidationError
from lise_agents import prompts
from lise_agents.framing import new_envelope
from lise_agents.transcript import TRANSCRIPT_FORMAT, canonical_json, write_transcript
from lise_agents.types import ToolContext, ToolOutcome, ToolProvider

__all__ = ["AgentConfig", "AgentResult", "Brief", "ChatClient", "ResearchAgent"]

BUDGET_NUDGE = "Budget is nearly exhausted. Call record_synthesis now with what you have."
SYNTHESIS_NUDGE = (
    "You have not recorded a synthesis yet. Call record_synthesis now with what you have."
)
_TRUNCATION_SUFFIX = "...[truncated]"
_FIELD_UNSAFE = re.compile(r"[^A-Za-z0-9_.:-]")


class ChatClient(Protocol):
    """The smallest model surface the loop needs."""

    def complete_chat(self, request: ChatRequest) -> ChatResponse: ...


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _field_name(name: str) -> str:
    """A tool name is model output: make it a safe data-frame field name."""
    cleaned = _FIELD_UNSAFE.sub("_", name)
    return cleaned or "tool"


def _redact(text: str, api_key: str) -> str:
    """Remove a configured key from any string that leaves the loop."""
    return text.replace(api_key, "[REDACTED]") if api_key else text


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class AgentConfig:
    """Bounded model settings; no secret is part of the repr."""

    model: str
    base_url: str = DEFAULT_BASE_URL
    api_key: str = field(default="", repr=False)
    temperature: float = 0.0
    seed: int | None = None
    reasoning_effort: str = ""
    timeout: float = 120.0
    max_attempts: int = 3
    max_turns: int = 24
    max_tokens: int = 120_000
    max_seconds: float = 900.0
    max_tool_result_chars: int = 30_000

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValidationError("model must be a non-empty string")
        if not _is_int(self.max_turns) or self.max_turns < 1:
            raise ValidationError("max_turns must be at least 1")
        if not _is_int(self.max_tokens) or self.max_tokens <= 0:
            raise ValidationError("max_tokens must be positive")
        if (
            not isinstance(self.max_seconds, (int, float))
            or isinstance(self.max_seconds, bool)
            or self.max_seconds <= 0
        ):
            raise ValidationError("max_seconds must be positive")
        if (
            not isinstance(self.timeout, (int, float))
            or isinstance(self.timeout, bool)
            or self.timeout <= 0
        ):
            raise ValidationError("timeout must be positive")
        if not _is_int(self.max_attempts) or not 1 <= self.max_attempts <= 10:
            raise ValidationError("max_attempts must be between 1 and 10")
        if (
            not isinstance(self.temperature, (int, float))
            or isinstance(self.temperature, bool)
            or not 0 <= self.temperature <= 2
        ):
            raise ValidationError("temperature must be between 0 and 2")
        if not _is_int(self.max_tool_result_chars) or self.max_tool_result_chars <= 0:
            raise ValidationError("max_tool_result_chars must be positive")


@dataclass(frozen=True)
class Brief:
    """Trusted operator input; corpus data never enters the user message."""

    question: str
    domain: str = "biomed"
    topic_id: str | None = None
    constraints: tuple[str, ...] = ()
    notes: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.question, str) or not self.question.strip():
            raise ValidationError("a brief needs a non-empty question")


@dataclass(frozen=True)
class AgentResult:
    """What the caller sees after the loop and the transcript have finished."""

    run_id: str
    status: str
    answer: Mapping[str, Any] | None
    transcript_sha256: str
    usage: Mapping[str, int]
    error: str = ""


class ResearchAgent:
    """Run one question through the tool loop and record the whole exchange."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        client: ChatClient,
        provider: ToolProvider,
        *,
        config: AgentConfig,
        session_id: str = "agent",
        role: str = "researcher",
        role_prompt: str | None = None,
    ) -> None:
        if not isinstance(config, AgentConfig):
            raise ValidationError("config must be an AgentConfig")
        self.store = store
        self.artifacts = artifacts
        self.client = client
        self.provider = provider
        self.config = config
        self.session_id = session_id
        self.role = role
        self.role_prompt = role_prompt

    def _new_run_id(self, requested: str | None) -> str:
        if requested is not None:
            if not isinstance(requested, str) or not requested:
                raise ValidationError("run_id must be a non-empty string")
            if self.store.get_run(requested) is not None:
                raise ValidationError(f"run {requested!r} already exists")
            return requested
        while True:
            candidate = "agent-" + uuid4().hex[:16]
            if self.store.get_run(candidate) is None:
                return candidate

    def run(self, brief: Brief, *, run_id: str | None = None) -> AgentResult:
        """Drive the model until it synthesises, nudges fail or a budget runs out."""
        if not isinstance(brief, Brief):
            raise ValidationError("brief must be a Brief")
        current_run = self._new_run_id(run_id)
        config = self.config
        tool_specs = list(self.provider.tool_specs())
        tool_names = [str(spec["function"]["name"]) for spec in tool_specs]
        system = prompts.build_system_prompt(self.role_prompt or "", tool_names)
        prompt_version = prompts.prompt_version(system, tool_specs)
        schema_sha256 = _sha(canonical_json(tool_specs))
        seed = str(config.seed) if config.seed is not None else ""
        base_context = ToolContext(
            store=self.store,
            artifacts=self.artifacts,
            run_id=current_run,
            session_id=self.session_id,
            topic_id=brief.topic_id,
            agent=self.role,
            model=config.model,
            prompt_version=prompt_version,
            schema_sha256=schema_sha256,
            question=brief.question,
            domain=brief.domain,
            seed=seed,
            temperature=config.temperature,
        )
        self.store.add_run(
            current_run,
            model=config.model,
            prompt_version=prompt_version,
            seed=seed,
            payload={"format": TRANSCRIPT_FORMAT, "status": "running"},
        )

        def redact(value: str) -> str:
            return _redact(value, config.api_key)

        safe_question = redact(brief.question)
        safe_domain = redact(brief.domain)
        safe_topic = redact(brief.topic_id) if brief.topic_id else None
        safe_constraints = [redact(item) for item in brief.constraints]
        safe_notes = redact(brief.notes)
        brief_lines = [f"Question: {safe_question}", f"Domain: {safe_domain}"]
        if safe_topic:
            brief_lines.append(f"Topic: {safe_topic}")
        if safe_constraints:
            brief_lines.append("Constraints: " + "; ".join(safe_constraints))
        if safe_notes:
            brief_lines.append(f"Operator notes: {safe_notes}")
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n".join(brief_lines)},
        ]
        calls: list[dict[str, Any]] = []
        tool_calls_record: list[dict[str, Any]] = []
        synthesis: dict[str, Any] | None = None
        status = "running"
        error = ""
        turns = 0
        call_seq = 0
        tool_seq = 0
        prompt_tokens = 0
        completion_tokens = 0
        cached_calls = 0
        budget_nudged = False
        synthesis_nudged = False
        started = time.monotonic()

        try:
            while True:
                used = prompt_tokens + completion_tokens
                elapsed = time.monotonic() - started
                if (
                    turns >= config.max_turns
                    or used >= config.max_tokens
                    or elapsed >= config.max_seconds
                ):
                    status = "completed" if synthesis is not None else "budget_exhausted"
                    break
                if (
                    synthesis is None
                    and not budget_nudged
                    and (turns >= config.max_turns - 1 or used >= 0.8 * config.max_tokens)
                ):
                    messages.append({"role": "user", "content": BUDGET_NUDGE})
                    budget_nudged = True
                try:
                    response = self.client.complete_chat(
                        ChatRequest(messages=tuple(messages), tools=tuple(tool_specs))
                    )
                except Exception as exc:
                    error = redact(str(exc))
                    status = "failed"
                    break
                turns += 1
                # Every model-controlled string is redacted before it enters the
                # transcript or a tool message: a provider that echoes the key
                # must not turn the audit artifact into a secret store.
                content = redact(response.content)
                redacted_calls = tuple(
                    ToolCall(
                        id=redact(call.id),
                        name=redact(call.name),
                        arguments=redact(call.arguments),
                    )
                    for call in response.tool_calls
                )
                model_name = redact(response.model)
                fingerprint = redact(response.system_fingerprint)
                finish_reason = redact(response.finish_reason)
                request_digest = redact(response.request_digest)
                assistant_message: dict[str, Any] = {"role": "assistant", "content": content}
                if redacted_calls:
                    assistant_message["tool_calls"] = [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments},
                        }
                        for call in redacted_calls
                    ]
                response_digest = _sha(canonical_json(assistant_message))
                assistant_index = len(messages)
                messages.append(assistant_message)
                call_seq += 1
                calls.append(
                    {
                        "seq": call_seq,
                        "assistant_index": assistant_index,
                        "call_digest": request_digest,
                        "response_digest": response_digest,
                        "model": model_name,
                        "system_fingerprint": fingerprint,
                        "cached": bool(response.cached),
                        "prompt_tokens": int(response.prompt_tokens),
                        "completion_tokens": int(response.completion_tokens),
                        "finish_reason": finish_reason,
                    }
                )
                prompt_tokens += int(response.prompt_tokens)
                completion_tokens += int(response.completion_tokens)
                if response.cached:
                    cached_calls += 1

                if redacted_calls:
                    envelope = new_envelope()
                    for position, call in enumerate(redacted_calls):
                        tool_seq += 1
                        arguments: dict[str, Any] = {}
                        try:
                            parsed = json.loads(call.arguments)
                            if not isinstance(parsed, dict):
                                raise ValueError("tool arguments must be an object")
                            arguments = parsed
                        except (ValueError, TypeError) as exc:
                            outcome = ToolOutcome(ok=False, error=f"invalid tool arguments: {exc}")
                        else:
                            context = replace(
                                base_context,
                                call_digest=request_digest,
                                response_digest=response_digest,
                                system_fingerprint=fingerprint,
                                cached=bool(response.cached),
                                prompt_tokens=int(response.prompt_tokens),
                                completion_tokens=int(response.completion_tokens),
                            )
                            try:
                                outcome = self.provider.call_tool(
                                    call.name, arguments, context=context
                                )
                            except Exception as exc:
                                outcome = ToolOutcome(
                                    ok=False,
                                    error=redact(f"{type(exc).__name__}: {exc}"),
                                )
                        result_obj: dict[str, Any] = (
                            {"ok": True, "data": outcome.data}
                            if outcome.ok
                            else {"ok": False, "error": redact(str(outcome.error))}
                        )
                        json_text = json.dumps(
                            result_obj, ensure_ascii=False, sort_keys=True, default=str
                        )
                        json_text = redact(json_text)
                        limit = max(config.max_tool_result_chars, len(_TRUNCATION_SUFFIX) + 1)
                        if len(json_text) > limit:
                            json_text = (
                                json_text[: limit - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
                            )
                        field = "tool:" + _field_name(call.name)
                        framed = (
                            envelope.intro() + "\n\n" + envelope.wrap(field, json_text)
                            if position == 0
                            else envelope.wrap(field, json_text)
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": framed,
                            }
                        )
                        tool_calls_record.append(
                            {
                                "seq": tool_seq,
                                "call_id": call.id,
                                "name": call.name,
                                "assistant_index": assistant_index,
                                "arguments_sha256": _sha(call.arguments),
                                "result_sha256": _sha(framed),
                                "ok": bool(outcome.ok),
                            }
                        )
                        if (
                            call.name == "record_synthesis"
                            and outcome.ok
                            and isinstance(outcome.data, Mapping)
                        ):
                            synthesis = dict(outcome.data)
                    continue

                if synthesis is not None:
                    status = "completed"
                    break
                if not synthesis_nudged:
                    messages.append({"role": "user", "content": SYNTHESIS_NUDGE})
                    synthesis_nudged = True
                    continue
                status = "incomplete"
                break
        except Exception as exc:
            # An unexpected failure still finalises the transcript; the run is
            # marked failed instead of being left at status="running".
            error = redact(f"{type(exc).__name__}: {exc}")
            status = "failed"

        if status == "running":
            status = "completed" if synthesis is not None else "incomplete"
        usage = {
            "turns": turns,
            "calls": len(calls),
            "tool_calls": len(tool_calls_record),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached_calls": cached_calls,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        run = self.store.get_run(current_run) or {}
        transcript = {
            "format": TRANSCRIPT_FORMAT,
            "run_id": current_run,
            "created_at": run.get("created_at", ""),
            "completed_at": _now(),
            "brief": {
                "question": safe_question,
                "domain": safe_domain,
                "topic_id": safe_topic,
                "constraints": safe_constraints,
                "notes": safe_notes,
            },
            "model": config.model,
            "prompt_version": prompt_version,
            "tool_schema_sha256": schema_sha256,
            "messages": messages,
            "calls": calls,
            "tool_calls": tool_calls_record,
            "synthesis": synthesis,
            "status": status,
            "usage": usage,
            "error": error,
        }
        manifest = write_transcript(self.store, self.artifacts, current_run, transcript)
        return AgentResult(
            run_id=current_run,
            status=status,
            answer=synthesis,
            transcript_sha256=manifest["transcript_sha256"],
            usage=usage,
            error=error,
        )
