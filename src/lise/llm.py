"""The single POST path to an OpenAI-compatible model endpoint.

Nothing else in lise calls the network. The transport is injectable so a test
can replay responses; the default urllib opener refuses redirects, because a
followed 30x would resend Authorization to another host. Successful calls are
cached by the exact input and settings that produced them. Token counts are
recorded; this module has no price table and computes no cost.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from lise.extractor import ExtractionPrompt, RawExtraction
from lise.ingest.errors import TransportError

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MAX_ATTEMPTS",
    "ChatRequest",
    "ChatResponse",
    "HttpTransport",
    "LlmCache",
    "LlmCacheRow",
    "LlmConfig",
    "OpenAiCompatibleClient",
    "ToolCall",
    "UrllibTransport",
    "call_digest",
    "chat_digest",
    "cheap_model_check",
]

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MAX_ATTEMPTS = 3

_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
#: A server that asks for an hour is not a reason to hang the caller.
_MAX_RETRY_DELAY = 60.0
_EXCERPT_CHARS = 200
#: A provider-side reasoning budget is a short lowercase token ("off", "low",
#: "max"). Anything else is a typo that would silently leave the default.
_REASONING_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,15}")

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS llm_cache ("
    "key TEXT PRIMARY KEY, "
    "raw_json TEXT, "
    "model TEXT, "
    "system_fingerprint TEXT, "
    "prompt_tokens INTEGER, "
    "completion_tokens INTEGER, "
    "response_sha256 TEXT, "
    "created_at TEXT"
    ")"
)


def _canonical(value: Mapping[str, Any]) -> bytes:
    """Serialize a mapping deterministically, with no insignificant whitespace."""
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class ToolCall:
    """One function call the model asked the harness to run."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ChatRequest:
    """One OpenAI-compatible chat request, including optional tool calling."""

    messages: tuple[Mapping[str, Any], ...]
    tools: tuple[Mapping[str, Any], ...] = ()
    tool_choice: str = ""
    max_tokens: int | None = None
    response_format: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("messages must not be empty")
        if any(not isinstance(message, Mapping) for message in self.messages):
            raise ValueError("each message must be a mapping")
        if any(not isinstance(tool, Mapping) for tool in self.tools):
            raise ValueError("each tool must be a mapping")
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("max_tokens must be a positive integer or None")


@dataclass(frozen=True)
class ChatResponse:
    """One chat answer; request_digest points at the exact input."""

    content: str
    tool_calls: tuple[ToolCall, ...]
    finish_reason: str
    model: str
    system_fingerprint: str
    prompt_tokens: int
    completion_tokens: int
    cached: bool
    response_sha256: str
    request_digest: str


def chat_digest(config: LlmConfig, request: ChatRequest) -> str:
    """Digest of the exact chat input and settings; this is the cache key.

    The tool schema is part of the key: a different set of tools is a
    different conversation, even when the messages are byte-identical.
    """
    return hashlib.sha256(
        _canonical(
            {
                "base_url": config.base_url,
                "model": config.model,
                "temperature": config.temperature,
                "seed": config.seed,
                "reasoning_effort": config.reasoning_effort,
                "messages": list(request.messages),
                "tools": list(request.tools),
                "tool_choice": request.tool_choice,
                "max_tokens": request.max_tokens,
                "response_format": request.response_format,
            }
        )
    ).hexdigest()


def call_digest(config: LlmConfig, prompt: ExtractionPrompt) -> str:
    """Digest the exact input and settings that determine a model answer.

    This is the cache key material; audit rows record it so a replay can point
    at the same call without asking the provider again.
    """
    return hashlib.sha256(
        _canonical(
            {
                "base_url": config.base_url,
                "model": config.model,
                "prompt_version": prompt.prompt_version,
                "schema_sha256": prompt.schema_sha256,
                "text_sha256": hashlib.sha256(prompt.text.encode("utf-8")).hexdigest(),
                "seed": config.seed,
                "temperature": config.temperature,
                "reasoning_effort": config.reasoning_effort,
            }
        )
    ).hexdigest()


@dataclass(frozen=True)
class LlmConfig:
    """Settings for one model endpoint; the API key is hidden from repr."""

    model: str
    base_url: str = DEFAULT_BASE_URL
    api_key: str = field(default="", repr=False)
    timeout: float = 60.0
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    temperature: float = 0.0
    seed: int | None = None
    #: Provider reasoning budget ("off"/"low"/"high"/...); empty means the
    #: provider default. hy4-flash on a 36k-character prompt spent all 65536
    #: completion tokens on reasoning and returned no content at the default,
    #: so this is the difference between a usable run and an empty answer.
    reasoning_effort: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("model must be a non-empty string")
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("base_url must be an http or https URL with a host")
        if not 1 <= self.max_attempts <= 10:
            raise ValueError("max_attempts must be between 1 and 10")
        if not 0 <= self.temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.reasoning_effort and not _REASONING_EFFORT.fullmatch(self.reasoning_effort):
            raise ValueError(
                f"reasoning_effort must be empty or a lowercase word, got {self.reasoning_effort!r}"
            )


class HttpTransport(Protocol):
    """The one network operation the client needs."""

    def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> tuple[int, Mapping[str, str], bytes]: ...


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse a 30x before Authorization can be replayed to another host."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


class UrllibTransport:
    """The default POST transport, built on the standard library."""

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def post(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> tuple[int, Mapping[str, str], bytes]:
        request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return int(response.status), dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), dict(exc.headers.items()), exc.read()


def cheap_model_check(
    model: str, base_url: str, api_key: str = "", *, timeout: float = 10.0
) -> tuple[bool, str | None]:
    """One max_tokens=1 connectivity probe; return (ok, error-without-key).

    Shared by lise setup and the settings API so both send the same cheap
    request and neither can leak the key through an error message.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }
    url = base_url.rstrip("/") + "/chat/completions"
    try:
        status, _, _ = UrllibTransport().post(
            url, headers=headers, body=_canonical(payload), timeout=timeout
        )
    except Exception as exc:
        message = str(exc)
        return False, message.replace(api_key, "[redacted]") if api_key else message
    if status != 200:
        return False, f"HTTP {status}"
    return True, None


@dataclass(frozen=True)
class LlmCacheRow:
    """One stored answer: the raw content plus the facts recorded with it."""

    raw_json: str
    model: str
    system_fingerprint: str
    prompt_tokens: int
    completion_tokens: int
    response_sha256: str


class LlmCache:
    """A SQLite cache of successful answers, keyed by input and settings."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # The swarm calls `complete` from worker threads (`asyncio.to_thread`),
        # and the cache is shared by every concurrent paper of a wave. The
        # connection therefore has to be shareable; each put is one autocommit
        # statement, so the serialisation sqlite applies is enough.
        self._conn = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(_SCHEMA)
        # sqlite3 allows the connection object across threads, but not two
        # concurrent statements on it: the swarm's worker threads would hit
        # InterfaceError without this lock.
        self._lock = threading.Lock()

    def get(self, key: str) -> LlmCacheRow | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM llm_cache WHERE key = ?", (key,)).fetchone()
            if row is None:
                return None
            # A row that no longer hashes to its recorded digest is a miss, not a hit.
            if (
                hashlib.sha256(row["raw_json"].encode("utf-8")).hexdigest()
                != row["response_sha256"]
            ):
                return None
            return LlmCacheRow(
                raw_json=row["raw_json"],
                model=row["model"],
                system_fingerprint=row["system_fingerprint"],
                prompt_tokens=int(row["prompt_tokens"]),
                completion_tokens=int(row["completion_tokens"]),
                response_sha256=row["response_sha256"],
            )

    def put(self, key: str, row: LlmCacheRow) -> None:
        with self._lock:
            self._put(key, row)

    def _put(self, key: str, row: LlmCacheRow) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO llm_cache"
            " (key, raw_json, model, system_fingerprint, prompt_tokens,"
            "  completion_tokens, response_sha256, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                row.raw_json,
                row.model,
                row.system_fingerprint,
                row.prompt_tokens,
                row.completion_tokens,
                row.response_sha256,
                datetime.now(UTC).isoformat(),
            ),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _content(data: object) -> str | None:
    if not isinstance(data, Mapping):
        return None
    choices = data.get("choices")
    if not isinstance(choices, (list, tuple)) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, Mapping):
        return None
    message = first.get("message")
    if not isinstance(message, Mapping):
        return None
    content = message.get("content")
    return content if isinstance(content, str) and content else None


def _field(data: object, name: str) -> str:
    if not isinstance(data, Mapping):
        return ""
    value = data.get(name)
    return value if isinstance(value, str) else ""


def _tokens(usage: object, name: str) -> int:
    if not isinstance(usage, Mapping):
        return 0
    value = usage.get(name, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _retry_after(headers: Mapping[str, str]) -> float | None:
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
    if value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds < 0:
        return None
    return min(seconds, _MAX_RETRY_DELAY)


def _excerpt(body: bytes) -> str:
    text = body.decode("utf-8", errors="replace").strip()
    return text[:_EXCERPT_CHARS] or "<empty>"


def _parse_tool_calls(value: object) -> tuple[ToolCall, ...]:
    """Turn the OpenAI wire form of tool_calls into ToolCall values.

    A malformed entry is skipped rather than aborting an otherwise usable
    answer; the harness only executes calls it can name and address.
    """
    if not isinstance(value, (list, tuple)):
        return ()
    calls: list[ToolCall] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        call_id = item.get("id")
        function = item.get("function")
        if not isinstance(call_id, str) or not isinstance(function, Mapping):
            continue
        name = function.get("name")
        arguments = function.get("arguments")
        if isinstance(name, str) and isinstance(arguments, str):
            calls.append(ToolCall(id=call_id, name=name, arguments=arguments))
    return tuple(calls)


def _assistant_message_json(
    content: str, tool_calls: tuple[ToolCall, ...], finish_reason: str
) -> str:
    """Canonical assistant message stored in the cache as raw_json."""
    return _canonical(
        {
            "role": "assistant",
            "content": content,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in tool_calls
            ],
            "finish_reason": finish_reason,
        }
    ).decode("utf-8")


class OpenAiCompatibleClient:
    """Complete an extraction prompt through an OpenAI-compatible chat endpoint."""

    @property
    def config(self) -> LlmConfig:
        """The exact settings that produced this client's answers."""
        return self._config

    def __init__(
        self,
        config: LlmConfig,
        *,
        transport: HttpTransport | None = None,
        cache: LlmCache | None = None,
        sleep: Callable[[float], None] = time.sleep,
        offline: bool = False,
    ) -> None:
        self._config = config
        self._transport = transport if transport is not None else UrllibTransport()
        self._cache = cache
        self._sleep = sleep
        self._offline = offline

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        key = call_digest(self._config, prompt)
        if self._cache is not None:
            row = self._cache.get(key)
            if row is not None:
                return RawExtraction(
                    raw_json=row.raw_json,
                    model=row.model,
                    system_fingerprint=row.system_fingerprint,
                    prompt_tokens=row.prompt_tokens,
                    completion_tokens=row.completion_tokens,
                    cached=True,
                    response_sha256=row.response_sha256,
                )

        url = self._config.base_url.rstrip("/") + "/chat/completions"
        if self._offline:
            raise self._error("answer is not cached; offline mode refuses a network call", url, 0)
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = "Bearer " + self._config.api_key
        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": list(prompt.messages),
            "temperature": self._config.temperature,
            "response_format": prompt.response_format,
        }
        if self._config.seed is not None:
            payload["seed"] = self._config.seed
        if self._config.reasoning_effort:
            payload["reasoning_effort"] = self._config.reasoning_effort
        body = _canonical(payload)

        attempt = 0
        while True:
            attempt += 1
            try:
                status, response_headers, response_body = self._transport.post(
                    url, headers=headers, body=body, timeout=self._config.timeout
                )
            except OSError as exc:
                # A read timeout is the provider being slow, not a bad request:
                # the attempt is retried like a 5xx before the run loses a paper.
                if attempt < self._config.max_attempts:
                    self._sleep(float(min(2**attempt, 8)))
                    continue
                raise self._error(f"network failure: {exc}", url, attempt) from exc

            if status == 200:
                result = self._parse(response_body, url, attempt)
                if self._cache is not None:
                    self._cache.put(
                        key,
                        LlmCacheRow(
                            raw_json=result.raw_json,
                            model=result.model,
                            system_fingerprint=result.system_fingerprint,
                            prompt_tokens=result.prompt_tokens,
                            completion_tokens=result.completion_tokens,
                            response_sha256=result.response_sha256,
                        ),
                    )
                return result

            if status in _RETRY_STATUSES and attempt < self._config.max_attempts:
                delay = _retry_after(response_headers)
                self._sleep(delay if delay is not None else float(min(2**attempt, 8)))
                continue

            raise self._error(f"HTTP {status}: {_excerpt(response_body)}", url, attempt)

    def _parse(self, body: bytes, url: str, attempt: int) -> RawExtraction:
        digest = hashlib.sha256(body).hexdigest()
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise self._error(f"response is not JSON (sha256={digest})", url, attempt) from exc
        content = _content(data)
        if content is None:
            raise self._error(f"missing or invalid content (sha256={digest})", url, attempt)
        usage = data.get("usage") if isinstance(data, Mapping) else None
        return RawExtraction(
            raw_json=content,
            model=_field(data, "model"),
            system_fingerprint=_field(data, "system_fingerprint"),
            prompt_tokens=_tokens(usage, "prompt_tokens"),
            completion_tokens=_tokens(usage, "completion_tokens"),
            response_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        )

    def _error(self, reason: str, url: str, attempt: int) -> TransportError:
        key = self._config.api_key
        if key and key in reason:
            reason = reason.replace(key, "[redacted]")
        return TransportError(url, attempts=attempt, reason=reason)

    def complete_chat(self, request: ChatRequest) -> ChatResponse:
        """Complete one tool-calling chat through the same POST path as complete().

        Retries, Retry-After handling, offline refusal and key redaction are
        identical to complete(); only the request body and the response shape
        differ. Empty content is a valid answer when tools were requested.
        """
        digest = chat_digest(self._config, request)
        if self._cache is not None:
            row = self._cache.get(digest)
            if row is not None:
                return self._chat_from_cache(row, digest)

        url = self._config.base_url.rstrip("/") + "/chat/completions"
        if self._offline:
            raise self._error("answer is not cached; offline mode refuses a network call", url, 0)
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = "Bearer " + self._config.api_key
        payload: dict[str, Any] = {
            "model": self._config.model,
            "messages": list(request.messages),
            "temperature": self._config.temperature,
        }
        if request.tools:
            payload["tools"] = list(request.tools)
        if request.tool_choice:
            payload["tool_choice"] = request.tool_choice
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.response_format is not None:
            payload["response_format"] = request.response_format
        if self._config.seed is not None:
            payload["seed"] = self._config.seed
        if self._config.reasoning_effort:
            payload["reasoning_effort"] = self._config.reasoning_effort
        body = _canonical(payload)

        attempt = 0
        while True:
            attempt += 1
            try:
                status, response_headers, response_body = self._transport.post(
                    url, headers=headers, body=body, timeout=self._config.timeout
                )
            except OSError as exc:
                # The same slow-provider rule as complete(): a read timeout is
                # retried before the caller loses the turn.
                if attempt < self._config.max_attempts:
                    self._sleep(float(min(2**attempt, 8)))
                    continue
                raise self._error(f"network failure: {exc}", url, attempt) from exc

            if status == 200:
                result = self._parse_chat(response_body, url, attempt, digest)
                if self._cache is not None:
                    self._cache.put(
                        digest,
                        LlmCacheRow(
                            raw_json=_assistant_message_json(
                                result.content, result.tool_calls, result.finish_reason
                            ),
                            model=result.model,
                            system_fingerprint=result.system_fingerprint,
                            prompt_tokens=result.prompt_tokens,
                            completion_tokens=result.completion_tokens,
                            response_sha256=result.response_sha256,
                        ),
                    )
                return result

            if status in _RETRY_STATUSES and attempt < self._config.max_attempts:
                delay = _retry_after(response_headers)
                self._sleep(delay if delay is not None else float(min(2**attempt, 8)))
                continue

            raise self._error(f"HTTP {status}: {_excerpt(response_body)}", url, attempt)

    def _parse_chat(self, body: bytes, url: str, attempt: int, digest: str) -> ChatResponse:
        sha = hashlib.sha256(body).hexdigest()
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise self._error(f"response is not JSON (sha256={sha})", url, attempt) from exc
        choices = data.get("choices") if isinstance(data, Mapping) else None
        if not isinstance(choices, (list, tuple)) or not choices:
            raise self._error(f"missing or empty choices (sha256={sha})", url, attempt)
        first = choices[0]
        message = first.get("message") if isinstance(first, Mapping) else None
        if not isinstance(message, Mapping):
            raise self._error(f"malformed first choice (sha256={sha})", url, attempt)
        content = message.get("content")
        # null content is normal for a tool-only answer; only a wrong type is bad.
        content = content if isinstance(content, str) else ""
        tool_calls = _parse_tool_calls(message.get("tool_calls"))
        finish_reason = first.get("finish_reason")
        finish_reason = finish_reason if isinstance(finish_reason, str) else ""
        usage = data.get("usage") if isinstance(data, Mapping) else None
        raw_json = _assistant_message_json(content, tool_calls, finish_reason)
        return ChatResponse(
            content=content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            model=_field(data, "model"),
            system_fingerprint=_field(data, "system_fingerprint"),
            prompt_tokens=_tokens(usage, "prompt_tokens"),
            completion_tokens=_tokens(usage, "completion_tokens"),
            cached=False,
            response_sha256=hashlib.sha256(raw_json.encode("utf-8")).hexdigest(),
            request_digest=digest,
        )

    def _chat_from_cache(self, row: LlmCacheRow, digest: str) -> ChatResponse:
        try:
            message = json.loads(row.raw_json)
        except (json.JSONDecodeError, UnicodeDecodeError):
            message = {}
        if not isinstance(message, Mapping):
            message = {}
        content = message.get("content")
        content = content if isinstance(content, str) else ""
        finish_reason = message.get("finish_reason")
        finish_reason = finish_reason if isinstance(finish_reason, str) else ""
        return ChatResponse(
            content=content,
            tool_calls=_parse_tool_calls(message.get("tool_calls")),
            finish_reason=finish_reason,
            model=row.model,
            system_fingerprint=row.system_fingerprint,
            prompt_tokens=row.prompt_tokens,
            completion_tokens=row.completion_tokens,
            cached=True,
            response_sha256=row.response_sha256,
            request_digest=digest,
        )
