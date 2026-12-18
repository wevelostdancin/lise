"""Tests for the stdio MCP server and its subprocess client."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from lise.questions import create_question
from lise.service import create_hypothesis
from lise_agents.mcp import McpClient, McpError, McpServer
from lise_agents.types import ToolContext, ToolOutcome

ECHO_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "echo",
        "description": "Echo a value",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    },
}


class StubProvider:
    """Minimal ToolProvider that records calls and returns a fixed outcome."""

    def __init__(
        self,
        *,
        tool: dict[str, Any] | None = None,
        outcome: ToolOutcome | None = None,
    ) -> None:
        self._tool = ECHO_TOOL if tool is None else tool
        self.outcome = outcome
        self.calls: list[tuple[str, Mapping[str, Any], ToolContext | None]] = []

    def tool_specs(self) -> tuple[Mapping[str, Any], ...]:
        return (self._tool,)

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        context: ToolContext | None = None,
    ) -> ToolOutcome:
        self.calls.append((name, arguments, context))
        if self.outcome is not None:
            return self.outcome
        return ToolOutcome(ok=True, data={"name": name, "arguments": dict(arguments)})


def _request(
    method: str, params: Mapping[str, Any] | None = None, msg_id: int = 1
) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = dict(params)
    return message


def _result(
    server: McpServer, method: str, params: Mapping[str, Any] | None = None
) -> Mapping[str, Any]:
    response = server.handle(_request(method, params))
    assert response is not None
    assert "error" not in response
    return response["result"]


def _error_code(server: McpServer, message: Mapping[str, Any]) -> int:
    response = server.handle(message)
    assert response is not None
    return response["error"]["code"]


# -- initialize / ping -----------------------------------------------------


def test_initialize_echoes_supported_version(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    result = _result(server, "initialize", {"protocolVersion": "2026-07-28"})
    assert result["protocolVersion"] == "2026-07-28"


@pytest.mark.parametrize("requested", ["1999-01-01", "", None, 42])
def test_initialize_unsupported_version_falls_back(kernel: Any, requested: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    params = {} if requested is None else {"protocolVersion": requested}
    result = _result(server, "initialize", params)
    assert result["protocolVersion"] == "2025-06-18"


def test_initialize_capabilities_server_info_and_instructions(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel), instructions="be careful")
    result = _result(server, "initialize", {})
    assert result["capabilities"] == {
        "tools": {"listChanged": False},
        "resources": {"subscribe": False, "listChanged": False},
    }
    assert result["serverInfo"]["name"] == "lise-agents"
    assert result["instructions"] == "be careful"


def test_ping_returns_empty_result(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert _result(server, "ping") == {}


# -- tools -----------------------------------------------------------------


def test_tools_list_converts_openai_schema(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    tools = _result(server, "tools/list")["tools"]
    assert len(tools) == 1
    tool = tools[0]
    assert set(tool) == {"name", "description", "inputSchema"}
    assert tool["name"] == "echo"
    assert tool["description"] == "Echo a value"
    assert tool["inputSchema"]["type"] == "object"


def test_tools_list_accepts_mcp_style_descriptor(kernel: Any) -> None:
    provider = StubProvider(
        tool={
            "name": "plain",
            "description": "Plain descriptor",
            "inputSchema": {"type": "object", "properties": {}},
        }
    )
    server = McpServer(provider, ToolContext(store=kernel))
    tool = _result(server, "tools/list")["tools"][0]
    assert tool["name"] == "plain"
    assert tool["inputSchema"] == {"type": "object", "properties": {}}


def test_tools_call_success(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    result = _result(server, "tools/call", {"name": "echo", "arguments": {"value": "hi"}})
    assert result["isError"] is False
    assert result["content"][0]["type"] == "text"
    assert json.loads(result["content"][0]["text"]) == {
        "name": "echo",
        "arguments": {"value": "hi"},
    }


def test_tools_call_meta_replaces_context(kernel: Any) -> None:
    provider = StubProvider()
    base = ToolContext(store=kernel, call_digest="original")
    server = McpServer(provider, base)
    meta = {
        "call_digest": "digest-1",
        "response_digest": "response-1",
        "system_fingerprint": "fp-1",
        "cached": True,
        "prompt_tokens": 11,
        "completion_tokens": 7,
    }
    _result(server, "tools/call", {"name": "echo", "arguments": {}, "_meta": meta})
    context = provider.calls[0][2]
    assert context is not None
    assert context.call_digest == "digest-1"
    assert context.response_digest == "response-1"
    assert context.system_fingerprint == "fp-1"
    assert context.cached is True
    assert context.prompt_tokens == 11
    assert context.completion_tokens == 7
    # The server's own context stays untouched: the replacement is per call.
    assert base.call_digest == "original"


@pytest.mark.parametrize(
    "meta",
    [
        {"call_digest": 1},
        {"cached": "yes"},
        {"prompt_tokens": "11"},
        {"completion_tokens": -1},
        {"prompt_tokens": True},
    ],
)
def test_tools_call_rejects_bad_meta_types(kernel: Any, meta: dict[str, Any]) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    code = _error_code(
        server,
        _request("tools/call", {"name": "echo", "arguments": {}, "_meta": meta}),
    )
    assert code == -32602


def test_tools_call_domain_error_becomes_iserror(kernel: Any) -> None:
    provider = StubProvider(outcome=ToolOutcome(ok=False, error="domain says no"))
    server = McpServer(provider, ToolContext(store=kernel))
    result = _result(server, "tools/call", {"name": "echo", "arguments": {}})
    assert result["isError"] is True
    assert json.loads(result["content"][0]["text"]) == {"error": "domain says no"}


def test_tools_call_unknown_tool_is_invalid_params(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert _error_code(server, _request("tools/call", {"name": "nope"})) == -32602


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"name": ""},
        {"name": "echo", "arguments": [1, 2]},
    ],
)
def test_tools_call_invalid_params(kernel: Any, params: dict[str, Any]) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert _error_code(server, _request("tools/call", params)) == -32602


# -- protocol errors -------------------------------------------------------


def test_unknown_method_is_method_not_found(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert _error_code(server, _request("does/not/exist")) == -32601


def test_invalid_request_with_id_gets_error(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    response = server.handle({"jsonrpc": "1.0", "id": 9, "method": "ping"})
    assert response is not None
    assert response["id"] == 9
    assert response["error"]["code"] == -32600


def test_invalid_request_without_id_is_silent(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert server.handle({"jsonrpc": "1.0", "method": "ping"}) is None
    assert server.handle({"jsonrpc": "2.0", "id": 1}) is not None


def test_request_without_method_is_invalid_request(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    response = server.handle({"jsonrpc": "2.0", "id": 1})
    assert response is not None
    assert response["error"]["code"] == -32600


def test_notification_returns_no_response(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_serve_writes_only_newline_delimited_json(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    lines = [
        json.dumps(_request("ping", msg_id=1)),
        "",
        "{not json",
        json.dumps({"jsonrpc": "1.0", "id": 2, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
    ]
    stdin = io.StringIO("\n".join(lines) + "\n")
    stdout = io.StringIO()
    server.serve(stdin, stdout)
    written = [line for line in stdout.getvalue().splitlines() if line]
    assert len(written) == 3
    payloads = [json.loads(line) for line in written]
    assert payloads[0]["result"] == {}
    assert payloads[1]["error"]["code"] == -32700
    assert payloads[1]["id"] is None
    assert payloads[2]["error"]["code"] == -32600


# -- resources -------------------------------------------------------------


def test_resources_list_and_templates(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    resources = _result(server, "resources/list")["resources"]
    uris = {resource["uri"] for resource in resources}
    assert uris == {
        "lise://corpus/overview",
        "lise://questions",
        "lise://paper/{id}",
        "lise://paper/{id}/text",
        "lise://claim/{id}",
        "lise://hypothesis/{id}",
    }
    templates = _result(server, "resources/templates/list")["resourceTemplates"]
    assert {template["uri"] for template in templates} == {
        "lise://paper/{id}",
        "lise://paper/{id}/text",
        "lise://claim/{id}",
        "lise://hypothesis/{id}",
    }


def test_resources_read_overview(corpus: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=corpus.kernel))
    result = _result(server, "resources/read", {"uri": "lise://corpus/overview"})
    content = result["contents"][0]
    assert content["mimeType"] == "application/json"
    assert json.loads(content["text"])["papers"] == 2


def test_resources_read_questions(corpus: Any) -> None:
    question_id = create_question(corpus.kernel, "Does compound X help?")
    server = McpServer(StubProvider(), ToolContext(store=corpus.kernel))
    result = _result(server, "resources/read", {"uri": "lise://questions"})
    questions = json.loads(result["contents"][0]["text"])
    assert any(question["id"] == question_id for question in questions)


def test_resources_read_paper_and_text(corpus: Any) -> None:
    server = McpServer(
        StubProvider(),
        ToolContext(store=corpus.kernel, artifacts=corpus.artifacts),
    )
    paper = _result(server, "resources/read", {"uri": f"lise://paper/{corpus.paper_id}"})
    body = json.loads(paper["contents"][0]["text"])
    assert body["id"] == corpus.paper_id
    assert body["kind"] == "paper"
    text = _result(server, "resources/read", {"uri": f"lise://paper/{corpus.paper_id}/text"})
    assert text["contents"][0]["mimeType"] == "text/plain"
    assert corpus.text in text["contents"][0]["text"]


def test_resources_read_claim(corpus: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=corpus.kernel))
    result = _result(server, "resources/read", {"uri": f"lise://claim/{corpus.claim_id}"})
    body = json.loads(result["contents"][0]["text"])
    assert body["id"] == corpus.claim_id
    assert body["kind"] == "claim"


def test_resources_read_hypothesis(corpus: Any) -> None:
    hypothesis_id = create_hypothesis(
        corpus.kernel,
        "Compound X changes tumor growth",
        session_id="agent-test",
        topic_id="topic-17",
    )
    server = McpServer(StubProvider(), ToolContext(store=corpus.kernel))
    result = _result(
        server,
        "resources/read",
        {"uri": f"lise://hypothesis/{hypothesis_id}"},
    )
    body = json.loads(result["contents"][0]["text"])
    assert body["id"] == hypothesis_id
    assert body["versions"][0]["status"] == "open"
    assert body["evidence"] == []


@pytest.mark.parametrize(
    "uri",
    [
        "lise://unknown",
        "lise://paper/missing",
        "lise://claim/missing",
        "http://example.com/paper/1",
    ],
)
def test_resources_read_unknown_uri_is_invalid_params(corpus: Any, uri: str) -> None:
    server = McpServer(StubProvider(), ToolContext(store=corpus.kernel))
    assert _error_code(server, _request("resources/read", {"uri": uri})) == -32602


def test_resources_read_wrong_entity_kind_is_invalid_params(corpus: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=corpus.kernel))
    uri = f"lise://paper/{corpus.claim_id}"
    assert _error_code(server, _request("resources/read", {"uri": uri})) == -32602


def test_resources_read_requires_uri(kernel: Any) -> None:
    server = McpServer(StubProvider(), ToolContext(store=kernel))
    assert _error_code(server, _request("resources/read", {})) == -32602


# -- subprocess client -----------------------------------------------------


INLINE_SERVER = r"""
import sys
from lise_agents.mcp import McpServer
from lise_agents.types import ToolContext, ToolOutcome

TOOL = {
    "type": "function",
    "function": {
        "name": "echo",
        "description": "Echo a value",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "additionalProperties": False,
        },
    },
}
FAIL_TOOL = {
    "type": "function",
    "function": {
        "name": "fail",
        "description": "Always fail",
        "parameters": {"type": "object", "properties": {}},
    },
}

class Stub:
    def tool_specs(self):
        return (TOOL, FAIL_TOOL)

    def call_tool(self, name, arguments, *, context=None):
        if name == "fail":
            return ToolOutcome(ok=False, error="tool failed on purpose")
        if name != "echo":
            return ToolOutcome(ok=False, error="unknown tool: " + name)
        return ToolOutcome(ok=True, data={
            "name": name,
            "value": arguments.get("value", ""),
            "call_digest": context.call_digest if context else "",
            "prompt_tokens": context.prompt_tokens if context else 0,
        })

McpServer(Stub(), ToolContext(store=object())).serve(sys.stdin, sys.stdout)
"""


@pytest.fixture
def client() -> Iterator[McpClient]:
    with McpClient([sys.executable, "-c", INLINE_SERVER]) as started:
        yield started


def test_client_initialize(client: McpClient) -> None:
    result = client.initialize()
    assert result["protocolVersion"] == "2025-06-18"
    assert result["serverInfo"]["name"] == "lise-agents"


def test_client_list_tools_and_specs(client: McpClient) -> None:
    tools = client.list_tools()
    assert tools[0]["name"] == "echo"
    specs = client.tool_specs()
    assert specs[0]["type"] == "function"
    assert specs[0]["function"]["name"] == "echo"
    assert specs[0]["function"]["parameters"]["type"] == "object"


def test_client_call_tool_success(client: McpClient) -> None:
    outcome = client.call_tool("echo", {"value": "hello"})
    assert outcome.ok is True
    assert outcome.data["value"] == "hello"
    assert outcome.error == ""


def test_client_call_tool_error(client: McpClient) -> None:
    outcome = client.call_tool("fail", {})
    assert outcome.ok is False
    assert "tool failed on purpose" in outcome.error


def test_client_unknown_tool_is_rpc_error(client: McpClient) -> None:
    with pytest.raises(McpError) as raised:
        client.call_tool("missing", {})
    assert raised.value.code == -32602


def test_client_meta_reaches_tool_context(client: McpClient) -> None:
    context = ToolContext(store=object(), call_digest="digest-1", prompt_tokens=17)
    outcome = client.call_tool("echo", {"value": "x"}, context=context)
    assert outcome.ok is True
    assert outcome.data["call_digest"] == "digest-1"
    assert outcome.data["prompt_tokens"] == 17


def test_client_jsonrpc_error_becomes_mcp_error(client: McpClient) -> None:
    with pytest.raises(McpError) as raised:
        client.request("bogus/method")
    assert raised.value.code == -32601
    assert "Method not found" in raised.value.message


def test_client_list_resources(client: McpClient) -> None:
    resources = client.list_resources()
    assert any(resource["uri"] == "lise://corpus/overview" for resource in resources)


def test_error_attributes() -> None:
    error = McpError("bad thing", code=-1234, data={"why": "test"})
    assert error.message == "bad thing"
    assert error.code == -1234
    assert error.data == {"why": "test"}


def test_client_lifecycle_is_idempotent() -> None:
    client = McpClient([sys.executable, "-c", INLINE_SERVER])
    client.close()
    with pytest.raises(McpError):
        client.request("ping")
    client.start()
    client.start()
    assert client.initialize()["protocolVersion"] == "2025-06-18"
    client.close()
    client.close()


def test_client_times_out_on_a_silent_server() -> None:
    client = McpClient([sys.executable, "-c", "import time; time.sleep(1.2)"], timeout=0.2)
    with client:
        with pytest.raises(McpError, match="did not answer"):
            client.request("ping")
        assert client._proc is not None


def test_client_rejects_non_positive_timeout() -> None:
    with pytest.raises(ValueError):
        McpClient([sys.executable, "-c", "pass"], timeout=0)
