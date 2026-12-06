"""Tests for the OpenAI-compatible LLM transport behind the extractor seam."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from lise.extractor import ExtractionPrompt, RawExtraction
from lise.ingest.errors import TransportError
from lise.llm import LlmCache, LlmCacheRow, LlmConfig, OpenAiCompatibleClient, _NoRedirectHandler

CONFIG = LlmConfig(
    model="test-model",
    base_url="https://api.example.com/v1",
    api_key="secret-key",
    timeout=7.0,
)
CONTENT = '{"claims": []}'

Response = tuple[int, Mapping[str, str], bytes]
Request = tuple[str, dict[str, str], bytes, float]


@dataclass
class FakeTransport:
    """Replay scripted HTTP responses and record every POST."""

    responses: list[Response] = field(default_factory=list)
    requests: list[Request] = field(default_factory=list)

    def post(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> Response:
        self.requests.append((url, dict(headers), body, timeout))
        if not self.responses:
            raise AssertionError(f"unscripted POST to {url}")
        return self.responses.pop(0)


def _prompt() -> ExtractionPrompt:
    return ExtractionPrompt(
        paper_id="p1",
        artifact_sha256="a" * 64,
        prompt_version="v123456789ab",
        schema_sha256="s123456789ab",
        text="ROCK inhibition raised phagocytosis.",
        messages=(
            {"role": "system", "content": "Extract claims."},
            {"role": "user", "content": "ROCK inhibition raised phagocytosis."},
        ),
        response_format={"type": "json_object"},
    )


def _raw_response(payload: dict[str, Any]) -> Response:
    return 200, {"Content-Type": "application/json"}, json.dumps(payload).encode()


def _ok(content: str = CONTENT, **changes: Any) -> Response:
    payload: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "test-model",
        "system_fingerprint": "fp_123",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 13, "completion_tokens": 7, "total_tokens": 20},
    }
    payload.update(changes)
    return _raw_response(payload)


def _client(
    transport: FakeTransport,
    *,
    config: LlmConfig = CONFIG,
    cache: LlmCache | None = None,
    sleeps: list[float] | None = None,
) -> OpenAiCompatibleClient:
    return OpenAiCompatibleClient(
        config,
        transport=transport,
        cache=cache,
        sleep=sleeps.append if sleeps is not None else lambda _: None,
    )


def _key(config: LlmConfig, prompt: ExtractionPrompt) -> str:
    """The cache-key contract, derived here from the documented field list."""
    material = json.dumps(
        {
            "base_url": config.base_url,
            "model": config.model,
            "prompt_version": prompt.prompt_version,
            "schema_sha256": prompt.schema_sha256,
            "text_sha256": hashlib.sha256(prompt.text.encode("utf-8")).hexdigest(),
            "seed": config.seed,
            "temperature": config.temperature,
            "reasoning_effort": config.reasoning_effort,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


@pytest.fixture
def cache(tmp_path: Path) -> Iterator[LlmCache]:
    opened = LlmCache(tmp_path / "llm-cache.db")
    try:
        yield opened
    finally:
        opened.close()


def test_request_is_a_post_to_chat_completions_with_bearer_and_body() -> None:
    transport = FakeTransport([_ok()])

    _client(transport).complete(_prompt())

    assert len(transport.requests) == 1
    url, headers, body, timeout = transport.requests[0]
    assert url == "https://api.example.com/v1/chat/completions"
    assert headers["Content-Type"] == "application/json"
    assert headers["Authorization"] == "Bearer secret-key"
    assert timeout == 7.0
    payload = json.loads(body)
    assert payload["model"] == "test-model"
    assert payload["messages"] == [
        {"role": "system", "content": "Extract claims."},
        {"role": "user", "content": "ROCK inhibition raised phagocytosis."},
    ]
    assert payload["temperature"] == 0.0
    assert payload["response_format"] == {"type": "json_object"}
    assert "seed" not in payload


def test_empty_api_key_sends_no_authorization_header() -> None:
    transport = FakeTransport([_ok()])
    config = LlmConfig(model="m", base_url="https://api.example.com/v1")

    _client(transport, config=config).complete(_prompt())

    assert "Authorization" not in transport.requests[0][1]


def test_seed_is_sent_when_configured() -> None:
    transport = FakeTransport([_ok()])
    config = LlmConfig(model="m", base_url="https://api.example.com/v1", seed=42, temperature=0.5)

    _client(transport, config=config).complete(_prompt())

    payload = json.loads(transport.requests[0][2])
    assert payload["seed"] == 42
    assert payload["temperature"] == 0.5


def test_reasoning_effort_is_sent_only_when_configured() -> None:
    # hy4-flash spends the whole completion budget on reasoning unless the
    # effort is capped: 65536 reasoning tokens and zero content characters.
    transport = FakeTransport([_ok()])
    config = LlmConfig(model="m", base_url="https://api.example.com/v1", reasoning_effort="low")

    _client(transport, config=config).complete(_prompt())

    payload = json.loads(transport.requests[0][2])
    assert payload["reasoning_effort"] == "low"

    default = FakeTransport([_ok()])
    _client(default).complete(_prompt())
    assert "reasoning_effort" not in json.loads(default.requests[0][2])


def test_successful_response_parses_into_raw_extraction() -> None:
    transport = FakeTransport([_ok(CONTENT)])

    result = _client(transport).complete(_prompt())

    assert result == RawExtraction(
        raw_json=CONTENT,
        model="test-model",
        system_fingerprint="fp_123",
        prompt_tokens=13,
        completion_tokens=7,
        response_sha256=hashlib.sha256(CONTENT.encode("utf-8")).hexdigest(),
        cached=False,
    )


def test_missing_usage_fields_default_token_counts_to_zero() -> None:
    transport = FakeTransport([_ok(usage={}, model=None, system_fingerprint=None)])

    result = _client(transport).complete(_prompt())

    assert result.prompt_tokens == 0
    assert result.completion_tokens == 0
    assert result.model == ""
    assert result.system_fingerprint == ""


def test_429_then_200_retries_once_and_honours_retry_after() -> None:
    transport = FakeTransport([(429, {"Retry-After": "2"}, b"slow down"), _ok()])
    sleeps: list[float] = []

    result = _client(transport, sleeps=sleeps).complete(_prompt())

    assert result.raw_json == CONTENT
    assert result.cached is False
    assert len(transport.requests) == 2
    assert sleeps == [2.0]


def test_500_at_max_attempts_raises_after_three_tries() -> None:
    transport = FakeTransport([(500, {}, b"boom") for _ in range(3)])
    sleeps: list[float] = []
    config = LlmConfig(model="m", base_url="https://api.example.com/v1", max_attempts=3)

    with pytest.raises(TransportError) as caught:
        _client(transport, config=config, sleeps=sleeps).complete(_prompt())

    assert "500" in str(caught.value)
    assert caught.value.attempts == 3
    assert len(transport.requests) == 3
    assert sleeps == [2.0, 4.0]


class _TimeoutThenOk:
    """A transport that times out once, then answers like a healthy provider."""

    def __init__(self, response: Response) -> None:
        self._response = response
        self.calls = 0

    def post(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> Response:
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("read timed out")
        return self._response


def test_the_shared_cache_survives_concurrent_worker_threads(cache: LlmCache) -> None:
    """The swarm calls complete() from a thread pool; the cache is shared."""
    import hashlib
    import threading

    digest = hashlib.sha256(CONTENT.encode()).hexdigest()
    errors: list[BaseException] = []

    def worker(worker_id: int) -> None:
        try:
            for index in range(50):
                key = f"{worker_id}-{index}"
                cache.put(
                    key,
                    LlmCacheRow(
                        raw_json=CONTENT,
                        model="test-model",
                        system_fingerprint="",
                        prompt_tokens=1,
                        completion_tokens=1,
                        response_sha256=digest,
                    ),
                )
                assert cache.get(key) is not None
        except BaseException as exc:  # noqa: BLE001 - the test reports the race
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(worker_id,)) for worker_id in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == [], f"concurrent cache access failed: {errors[:3]}"


def test_a_network_timeout_is_retried_before_losing_the_paper() -> None:
    transport = _TimeoutThenOk(_ok())
    sleeps: list[float] = []

    raw = _client(transport, sleeps=sleeps).complete(_prompt())  # type: ignore[arg-type]

    assert transport.calls == 2, "a slow provider must not erase the paper"
    assert raw.raw_json == CONTENT
    assert sleeps == [2.0]


def test_a_permanent_timeout_reports_the_attempts() -> None:
    class _AlwaysTimeout:
        def post(
            self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
        ) -> Response:
            raise TimeoutError("read timed out")

    with pytest.raises(TransportError) as caught:
        _client(_AlwaysTimeout(), config=replace(CONFIG, max_attempts=3)).complete(_prompt())  # type: ignore[arg-type]

    assert caught.value.attempts == 3
    assert "network failure" in str(caught.value)


def test_401_fails_without_retry_and_never_reports_key_or_headers() -> None:
    transport = FakeTransport([(401, {"WWW-Authenticate": "Bearer"}, b"bad key: secret-key")])
    sleeps: list[float] = []

    with pytest.raises(TransportError) as caught:
        _client(transport, sleeps=sleeps).complete(_prompt())

    message = str(caught.value)
    assert "401" in message
    assert "secret-key" not in message
    assert "WWW-Authenticate" not in message
    assert len(transport.requests) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "status",
    [400, 403, 404, 418],
)
def test_other_client_errors_fail_immediately(status: int) -> None:
    transport = FakeTransport([(status, {}, b"nope")])

    with pytest.raises(TransportError) as caught:
        _client(transport).complete(_prompt())

    assert str(status) in str(caught.value)
    assert len(transport.requests) == 1


def test_non_json_response_raises_with_digest_not_body() -> None:
    body = b"<html>not json</html>"
    transport = FakeTransport([(200, {}, body)])

    with pytest.raises(TransportError) as caught:
        _client(transport).complete(_prompt())

    message = str(caught.value)
    assert "not json" not in message
    assert hashlib.sha256(body).hexdigest() in message


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {"content": ""}}]},
        {"choices": [{"message": {"content": 123}}]},
    ],
)
def test_missing_or_invalid_content_raises_transport_error(payload: dict[str, Any]) -> None:
    transport = FakeTransport([_raw_response(payload)])

    with pytest.raises(TransportError):
        _client(transport).complete(_prompt())


def test_redirect_response_raises_without_a_second_request() -> None:
    transport = FakeTransport([(302, {"Location": "https://evil.example/"}, b"moved")])

    with pytest.raises(TransportError) as caught:
        _client(transport).complete(_prompt())

    assert "302" in str(caught.value)
    assert len(transport.requests) == 1


def test_urllib_redirect_handler_refuses_to_follow() -> None:
    handler = _NoRedirectHandler()

    assert handler.redirect_request(None, None, 302, "Found", None, "https://evil.example/") is None


def test_cache_hit_makes_no_request_and_marks_result_cached(cache: LlmCache) -> None:
    row = LlmCacheRow(
        raw_json=CONTENT,
        model="cached-model",
        system_fingerprint="fp_cached",
        prompt_tokens=3,
        completion_tokens=4,
        response_sha256=hashlib.sha256(CONTENT.encode("utf-8")).hexdigest(),
    )
    cache.put(_key(CONFIG, _prompt()), row)
    transport = FakeTransport()

    result = _client(transport, cache=cache).complete(_prompt())

    assert result == RawExtraction(
        raw_json=CONTENT,
        model="cached-model",
        system_fingerprint="fp_cached",
        prompt_tokens=3,
        completion_tokens=4,
        response_sha256=hashlib.sha256(CONTENT.encode("utf-8")).hexdigest(),
        cached=True,
    )
    assert transport.requests == []


def test_same_prompt_twice_uses_one_cached_key(cache: LlmCache) -> None:
    prompt = _prompt()
    transport = FakeTransport([_ok()])
    client = _client(transport, cache=cache)

    first = client.complete(prompt)
    second = client.complete(prompt)

    assert first.cached is False
    assert second.cached is True
    assert second.raw_json == first.raw_json
    assert len(transport.requests) == 1
    row = cache.get(_key(CONFIG, prompt))
    assert row is not None
    assert row.raw_json == CONTENT
    assert row.prompt_tokens == 13
    assert row.completion_tokens == 7
    assert row.response_sha256 == hashlib.sha256(CONTENT.encode("utf-8")).hexdigest()


def test_cache_key_changes_with_prompt_text(cache: LlmCache) -> None:
    transport = FakeTransport([_ok(), _ok()])
    client = _client(transport, cache=cache)
    first = _prompt()

    client.complete(first)
    client.complete(ExtractionPrompt(**{**first.__dict__, "text": first.text + " More text."}))

    assert len(transport.requests) == 2
    assert cache.get(_key(CONFIG, first)) is not None


def test_llm_cache_round_trips_and_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "llm-cache.db"
    row = LlmCacheRow(
        raw_json=CONTENT,
        model="m",
        system_fingerprint="fp",
        prompt_tokens=9,
        completion_tokens=2,
        response_sha256=hashlib.sha256(CONTENT.encode("utf-8")).hexdigest(),
    )
    opened = LlmCache(path)
    opened.put("round-trip", row)
    opened.close()

    reopened = LlmCache(path)
    try:
        assert reopened.get("round-trip") == row
        assert reopened.get("absent") is None
    finally:
        reopened.close()


def test_offline_cache_miss_raises_without_a_network_call(cache: LlmCache) -> None:
    transport = FakeTransport()
    client = OpenAiCompatibleClient(CONFIG, transport=transport, cache=cache, offline=True)

    with pytest.raises(TransportError) as caught:
        client.complete(_prompt())

    assert "not cached" in str(caught.value)
    assert transport.requests == []


def test_urllib_transport_turns_a_redirect_into_a_status() -> None:
    import io
    import urllib.error

    from lise.llm import UrllibTransport

    def _raise_redirect(*_: Any, **__: Any) -> Any:
        raise urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions",
            302,
            "Found",
            {"Location": "https://evil.example.com/"},
            io.BytesIO(b"moved"),
        )

    transport = UrllibTransport()
    transport._opener.open = _raise_redirect  # type: ignore[method-assign]

    status, headers, body = transport.post(
        "https://api.example.com/v1/chat/completions",
        headers={"Authorization": "Bearer secret"},
        body=b"{}",
        timeout=1.0,
    )

    assert status == 302
    assert headers["Location"] == "https://evil.example.com/"
    assert body == b"moved"


@pytest.mark.parametrize("value", ["nan", "inf", "-5", "soon"])
def test_a_hostile_retry_after_falls_back_to_backoff(value: str) -> None:
    sleeps: list[float] = []
    transport = FakeTransport(responses=[(429, {"Retry-After": value}, b"slow down"), _ok()])
    client = _client(transport, sleeps=sleeps)

    result = client.complete(_prompt())

    assert result.raw_json == CONTENT
    assert sleeps == [2.0]


def test_a_corrupted_cache_row_is_a_miss(cache: LlmCache) -> None:
    transport = FakeTransport(responses=[_ok()])
    client = _client(transport, cache=cache)
    client.complete(_prompt())

    cache._conn.execute("UPDATE llm_cache SET raw_json = ?", ('{"claims": [1]}',))
    second = FakeTransport(responses=[_ok()])
    result = _client(second, cache=cache).complete(_prompt())

    assert result.cached is False
    assert len(second.requests) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "other-model"},
        {"seed": 7},
        {"temperature": 0.5},
        {"base_url": "https://other.example.com/v1"},
        # A cached answer was produced under a different reasoning budget; a
        # run that changes it must not read the old answer as its own.
        {"reasoning_effort": "low"},
    ],
)
def test_cache_key_changes_with_every_setting(cache: LlmCache, changes: dict[str, Any]) -> None:
    transport = FakeTransport(responses=[_ok()])
    _client(transport, cache=cache).complete(_prompt())

    other = FakeTransport(responses=[_ok()])
    config = replace(CONFIG, **changes)
    result = _client(other, config=config, cache=cache).complete(_prompt())

    assert result.cached is False
    assert len(other.requests) == 1


def test_repr_does_not_expose_the_api_key() -> None:
    representation = repr(LlmConfig(model="m", api_key="secret"))

    assert "secret" not in representation
    assert "model='m'" in representation


@pytest.mark.parametrize(
    "kwargs",
    [
        {"model": ""},
        {"model": "m", "base_url": "ftp://api.example.com/v1"},
        {"model": "m", "base_url": "not-a-url"},
        {"model": "m", "max_attempts": 0},
        {"model": "m", "max_attempts": 11},
        {"model": "m", "temperature": -0.1},
        {"model": "m", "temperature": 2.1},
        {"model": "m", "timeout": 0},
        {"model": "m", "reasoning_effort": "Low"},
        {"model": "m", "reasoning_effort": "x" * 17},
    ],
)
def test_invalid_config_is_rejected(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        LlmConfig(**kwargs)


def test_the_cache_is_usable_from_a_worker_thread(tmp_path: Path) -> None:
    """The swarm calls complete() from to_thread; one cache serves every call."""
    import threading

    cache = LlmCache(tmp_path / "cache.db")
    row = LlmCacheRow(
        raw_json=CONTENT,
        model="test-model",
        system_fingerprint="",
        prompt_tokens=1,
        completion_tokens=1,
        response_sha256=hashlib.sha256(CONTENT.encode()).hexdigest(),
    )
    cache.put("key", row)
    seen: list[str] = []
    errors: list[BaseException] = []

    def read() -> None:
        try:
            found = cache.get("key")
            assert found is not None
            seen.append(found.model)
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=read)
    worker.start()
    worker.join(timeout=10)
    cache.close()
    assert errors == []
    assert seen == ["test-model"]
