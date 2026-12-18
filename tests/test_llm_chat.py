"""Tests for the tool-calling chat path of the OpenAI-compatible client."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any

import pytest

from lise.ingest.errors import TransportError
from lise.llm import (
    ChatRequest,
    ChatResponse,
    LlmCache,
    LlmConfig,
    OpenAiCompatibleClient,
    ToolCall,
    chat_digest,
)

CONFIG = LlmConfig(
    model="test-model",
    base_url="https://api.example.com/v1",
    api_key="secret-chat-key",  # pragma: allowlist secret
    timeout=7.0,
)

Response = tuple[int, Mapping[str, str], bytes]
Request = tuple[str, dict[str, str], bytes, float]


class FakeTransport:
    """Replay scripted HTTP responses and record every POST."""

    def __init__(self, responses: list[Response] | None = None) -> None:
        self.responses = list(responses or [])
        self.requests: list[Request] = []

    def post(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> Response:
        self.requests.append((url, dict(headers), body, timeout))
        if not self.responses:
            raise AssertionError(f"unscripted POST to {url}")
        return self.responses.pop(0)


class _TimeoutThenOk:
    def __init__(self, response: Response) -> None:
        self.response = response
        self.calls = 0

    def post(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> Response:
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("read timed out")
        return self.response


def _messages() -> tuple[Mapping[str, Any], ...]:
    return (
        {"role": "system", "content": "Use tools."},
        {"role": "user", "content": "Search for tumor growth."},
    )


def _tools() -> tuple[Mapping[str, Any], ...]:
    return (
        {
            "type": "function",
            "function": {
                "name": "search_corpus",
                "description": "Search the corpus.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        },
    )


def _request(**changes: Any) -> ChatRequest:
    base: dict[str, Any] = {
        "messages": _messages(),
        "tools": _tools(),
        "tool_choice": "auto",
        "max_tokens": 256,
        "response_format": {"type": "json_object"},
    }
    base.update(changes)
    return ChatRequest(**base)


def _ok(
    content: str | None = "Some answer.",
    *,
    finish_reason: str = "stop",
    tool_calls: list[dict[str, Any]] | None = None,
    **changes: Any,
) -> Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    payload: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "test-model",
        "system_fingerprint": "fp_chat",
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16},
    }
    payload.update(changes)
    return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()


def _raw_response(payload: dict[str, Any]) -> Response:
    return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()


def _tool_call(call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _expected_sha(content: str, calls: tuple[ToolCall, ...], reason: str) -> str:
    """Independently compute the documented cache digest of an assistant message."""
    message = {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in calls
        ],
        "finish_reason": reason,
    }
    raw = json.dumps(message, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _client(
    transport: Any,
    *,
    config: LlmConfig = CONFIG,
    cache: LlmCache | None = None,
    sleeps: list[float] | None = None,
    offline: bool = False,
) -> OpenAiCompatibleClient:
    return OpenAiCompatibleClient(
        config,
        transport=transport,
        cache=cache,
        sleep=sleeps.append if sleeps is not None else lambda _: None,
        offline=offline,
    )


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[LlmCache]:
    opened = LlmCache(tmp_path / "chat-cache.db")
    try:
        yield opened
    finally:
        opened.close()


def test_payload_carries_tools_choice_max_tokens_and_response_format() -> None:
    transport = FakeTransport([_ok()])

    _client(transport).complete_chat(_request())

    assert len(transport.requests) == 1
    url, headers, body, timeout = transport.requests[0]
    assert url == "https://api.example.com/v1/chat/completions"
    assert headers["Authorization"] == "Bearer secret-chat-key"
    assert timeout == 7.0
    payload = json.loads(body)
    assert payload["model"] == "test-model"
    assert payload["messages"] == list(_messages())
    assert payload["tools"] == list(_tools())
    assert payload["tool_choice"] == "auto"
    assert payload["max_tokens"] == 256
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["temperature"] == 0.0
    assert "seed" not in payload
    assert "reasoning_effort" not in payload


def test_optional_fields_and_empty_key_are_omitted() -> None:
    transport = FakeTransport([_ok()])
    config = LlmConfig(model="m", base_url="https://api.example.com/v1")

    _client(transport, config=config).complete_chat(ChatRequest(messages=_messages()))

    headers, body = transport.requests[0][1], transport.requests[0][2]
    assert "Authorization" not in headers
    payload = json.loads(body)
    for field in ("tools", "tool_choice", "max_tokens", "response_format"):
        assert field not in payload


def test_seed_and_reasoning_effort_are_sent_when_configured() -> None:
    transport = FakeTransport([_ok()])
    config = replace(CONFIG, seed=7, reasoning_effort="low")

    _client(transport, config=config).complete_chat(_request())

    payload = json.loads(transport.requests[0][2])
    assert payload["seed"] == 7
    assert payload["reasoning_effort"] == "low"


def test_content_only_response_parses_into_chat_response() -> None:
    request = _request()

    result = _client(FakeTransport([_ok(content="Plain answer.")])).complete_chat(request)

    assert result == ChatResponse(
        content="Plain answer.",
        tool_calls=(),
        finish_reason="stop",
        model="test-model",
        system_fingerprint="fp_chat",
        prompt_tokens=11,
        completion_tokens=5,
        cached=False,
        response_sha256=_expected_sha("Plain answer.", (), "stop"),
        request_digest=chat_digest(CONFIG, request),
    )


def test_tool_calls_are_parsed_from_the_wire_format() -> None:
    transport = FakeTransport(
        [
            _ok(
                None,
                finish_reason="tool_calls",
                tool_calls=[
                    _tool_call("call_1", "search_corpus", '{"query": "x"}'),
                    _tool_call("call_2", "get_paper", '{"paper_id": "p1"}'),
                ],
            )
        ]
    )

    result = _client(transport).complete_chat(_request())

    assert result.content == ""
    assert result.tool_calls == (
        ToolCall(id="call_1", name="search_corpus", arguments='{"query": "x"}'),
        ToolCall(id="call_2", name="get_paper", arguments='{"paper_id": "p1"}'),
    )
    assert result.finish_reason == "tool_calls"
    assert result.response_sha256 == _expected_sha(
        result.content, result.tool_calls, result.finish_reason
    )


def test_empty_content_without_tool_calls_is_a_valid_answer() -> None:
    request = _request()

    result = _client(FakeTransport([_ok("", finish_reason="length")])).complete_chat(request)

    assert result.content == ""
    assert result.tool_calls == ()
    assert result.finish_reason == "length"
    assert result.response_sha256 == _expected_sha("", (), "length")


def test_missing_usage_and_fields_default_to_zero() -> None:
    transport = FakeTransport([_ok(usage={}, model=None, system_fingerprint=None)])

    result = _client(transport).complete_chat(_request())

    assert (result.prompt_tokens, result.completion_tokens) == (0, 0)
    assert result.model == ""
    assert result.system_fingerprint == ""


def test_cache_round_trip_stores_and_restores_tool_calls(cache: LlmCache) -> None:
    request = _request()
    calls = [_tool_call("call_1", "search_corpus", '{"query": "x"}')]
    transport = FakeTransport([_ok(None, finish_reason="tool_calls", tool_calls=calls)])

    first = _client(transport, cache=cache).complete_chat(request)

    row = cache.get(chat_digest(CONFIG, request))
    assert row is not None
    stored = json.loads(row.raw_json)
    assert stored["role"] == "assistant"
    assert stored["content"] == ""
    assert stored["finish_reason"] == "tool_calls"
    assert stored["tool_calls"][0]["function"]["name"] == "search_corpus"
    assert row.response_sha256 == hashlib.sha256(row.raw_json.encode("utf-8")).hexdigest()
    assert row.response_sha256 == first.response_sha256

    second = _client(FakeTransport(), cache=cache).complete_chat(request)
    assert second.cached is True
    assert second.tool_calls == first.tool_calls
    assert second.content == first.content
    assert second.finish_reason == first.finish_reason
    assert second.response_sha256 == first.response_sha256
    assert second.request_digest == first.request_digest


def test_offline_cache_miss_refuses_before_a_network_call(cache: LlmCache) -> None:
    transport = FakeTransport()
    client = _client(transport, cache=cache, offline=True)

    with pytest.raises(TransportError, match="not cached"):
        client.complete_chat(_request())

    assert transport.requests == []


def test_offline_cache_hit_returns_the_cached_answer(cache: LlmCache) -> None:
    request = _request()
    fresh = _client(FakeTransport([_ok()]), cache=cache).complete_chat(request)
    transport = FakeTransport()

    cached = _client(transport, cache=cache, offline=True).complete_chat(request)

    assert cached.cached is True
    assert cached.content == fresh.content
    assert cached.response_sha256 == fresh.response_sha256
    assert transport.requests == []


def test_a_corrupted_cache_row_is_a_miss(cache: LlmCache) -> None:
    request = _request()
    _client(FakeTransport([_ok()]), cache=cache).complete_chat(request)
    cache._conn.execute("UPDATE llm_cache SET raw_json = ?", ("{broken",))

    transport = FakeTransport([_ok()])
    result = _client(transport, cache=cache).complete_chat(request)

    assert result.cached is False
    assert len(transport.requests) == 1


def test_503_then_200_retries_once_and_honours_retry_after() -> None:
    transport = FakeTransport([(503, {"Retry-After": "1"}, b"busy"), _ok()])
    sleeps: list[float] = []

    result = _client(transport, sleeps=sleeps).complete_chat(_request())

    assert result.cached is False
    assert len(transport.requests) == 2
    assert sleeps == [1.0]


def test_retries_are_bounded_by_max_attempts() -> None:
    transport = FakeTransport([(503, {}, b"busy") for _ in range(3)])
    sleeps: list[float] = []

    with pytest.raises(TransportError) as caught:
        _client(transport, sleeps=sleeps).complete_chat(_request())

    assert caught.value.attempts == 3
    assert len(transport.requests) == 3
    assert sleeps == [2.0, 4.0]


def test_a_network_timeout_is_retried_before_losing_the_turn() -> None:
    transport = _TimeoutThenOk(_ok())
    sleeps: list[float] = []

    result = _client(transport, sleeps=sleeps).complete_chat(_request())

    assert transport.calls == 2
    assert result.content == "Some answer."
    assert sleeps == [2.0]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [{}]},
        {"choices": [{"message": None}]},
        {"choices": [{"message": "not a mapping"}]},
    ],
)
def test_malformed_or_empty_choices_raise_transport_error(payload: dict[str, Any]) -> None:
    transport = FakeTransport([_raw_response(payload)])

    with pytest.raises(TransportError):
        _client(transport).complete_chat(_request())


def test_non_json_response_reports_a_digest_not_the_body() -> None:
    body = b"<html>not json</html>"
    transport = FakeTransport([(200, {}, body)])

    with pytest.raises(TransportError) as caught:
        _client(transport).complete_chat(_request())

    assert "not json" not in str(caught.value)
    assert hashlib.sha256(body).hexdigest() in str(caught.value)


def test_digest_depends_on_messages_tools_and_settings() -> None:
    request = _request()
    digest = chat_digest(CONFIG, request)
    assert chat_digest(CONFIG, request) == digest
    more_messages = (*_messages(), {"role": "user", "content": "more"})
    assert chat_digest(CONFIG, replace(request, messages=more_messages)) != digest
    assert chat_digest(CONFIG, replace(request, tools=())) != digest
    assert chat_digest(CONFIG, replace(request, tool_choice="none")) != digest
    assert chat_digest(CONFIG, replace(request, max_tokens=257)) != digest
    assert chat_digest(CONFIG, replace(request, response_format=None)) != digest
    assert chat_digest(replace(CONFIG, temperature=0.7), request) != digest
    assert chat_digest(replace(CONFIG, model="other"), request) != digest


def test_different_tools_do_not_share_a_cache_entry(cache: LlmCache) -> None:
    transport = FakeTransport([_ok(), _ok()])
    client = _client(transport, cache=cache)

    client.complete_chat(_request())
    client.complete_chat(replace(_request(), tools=()))

    assert len(transport.requests) == 2


def test_request_digest_equals_chat_digest_for_fresh_and_cached_answers(cache: LlmCache) -> None:
    request = _request()
    fresh = _client(FakeTransport([_ok()]), cache=cache).complete_chat(request)
    assert fresh.request_digest == chat_digest(CONFIG, request)

    cached = _client(FakeTransport(), cache=cache).complete_chat(request)
    assert cached.cached is True
    assert cached.request_digest == chat_digest(CONFIG, request)


def test_api_key_never_leaks_into_body_errors_or_repr() -> None:
    transport = FakeTransport([_ok()])
    _client(transport).complete_chat(_request())
    assert "secret-chat-key" not in transport.requests[0][2].decode("utf-8")
    assert "secret-chat-key" not in repr(CONFIG)

    failing = FakeTransport([(401, {}, b"bad key: secret-chat-key")])
    with pytest.raises(TransportError) as caught:
        _client(failing).complete_chat(_request())
    assert "secret-chat-key" not in str(caught.value)


@pytest.mark.parametrize(
    "changes",
    [
        {"messages": ()},
        {"messages": ({"role": "user", "content": "x"}, "not a mapping")},
        {"tools": ("not a mapping",)},
        {"max_tokens": 0},
        {"max_tokens": -1},
        {"max_tokens": True},
    ],
)
def test_invalid_chat_request_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        _request(**changes)


def test_value_types_are_frozen() -> None:
    call = ToolCall(id="1", name="n", arguments="{}")
    with pytest.raises(FrozenInstanceError):
        call.id = "2"  # type: ignore[misc]

    response = _client(FakeTransport([_ok()])).complete_chat(_request())
    with pytest.raises(FrozenInstanceError):
        response.content = "changed"  # type: ignore[misc]


def test_request_is_frozen_too() -> None:
    request = _request()
    with pytest.raises(FrozenInstanceError):
        request.max_tokens = 1  # type: ignore[misc]
