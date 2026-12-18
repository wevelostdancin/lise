"""End-to-end offline runs: in-process agent, MCP transport, CLI replay."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any

from agents_helpers import build_corpus

from lise.artifacts import FileArtifactStore
from lise.decisions import list_decisions
from lise.kernel import SqliteKernel
from lise.llm import ChatRequest, ChatResponse, ToolCall
from lise.questions import list_versions
from lise_agents import cli
from lise_agents.agent import AgentConfig, Brief, ResearchAgent
from lise_agents.mcp import McpClient
from lise_agents.mcp import main as mcp_main
from lise_agents.prompts import UNTRUSTED_DATA_RULES, build_system_prompt, prompt_version
from lise_agents.tools import build_registry
from lise_agents.transcript import load_transcript, replay_run, verify_run


def _response(
    *,
    content: str = "",
    calls: tuple[ToolCall, ...] = (),
    finish_reason: str = "stop",
    number: int = 0,
) -> ChatResponse:
    return ChatResponse(
        content=content,
        tool_calls=calls,
        finish_reason=finish_reason,
        model="fake-model",
        system_fingerprint="fake-fp",
        prompt_tokens=10 + number,
        completion_tokens=5,
        cached=False,
        response_sha256=f"resp-{number}",
        request_digest=f"call-{number}",
    )


class ScriptedClient:
    """A deterministic chat client that replays a fixed answer script."""

    def __init__(self, script: list[ChatResponse]) -> None:
        self._script = list(script)
        self.requests: list[ChatRequest] = []

    def complete_chat(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if not self._script:
            raise AssertionError("the script ran out of answers")
        return self._script.pop(0)


def _seed(tmp_path: Path) -> tuple[Path, Path, Any]:
    db = tmp_path / "cli.db"
    artifacts = tmp_path / "artifacts"
    with SqliteKernel(db) as store:
        corpus = build_corpus(store, FileArtifactStore(artifacts))
    return db, artifacts, corpus


def _script(claim_id: str, *, final_text: str = "Synthesis recorded.") -> list[ChatResponse]:
    return [
        _response(
            calls=(
                ToolCall(id="c1", name="get_corpus_overview", arguments="{}"),
                ToolCall(
                    id="c2",
                    name="search_corpus",
                    arguments=json.dumps({"query": "tumor growth", "kind": "paper"}),
                ),
                ToolCall(
                    id="c4",
                    name="record_decision",
                    arguments=json.dumps(
                        {
                            "stage": "screen",
                            "subject_kind": "paper",
                            "subject_id": "paper-1",
                            "action": "selected",
                            "reason": "relevant to the question",
                        }
                    ),
                ),
            ),
            finish_reason="tool_calls",
            number=1,
        ),
        _response(
            calls=(
                ToolCall(
                    id="c3",
                    name="record_synthesis",
                    arguments=json.dumps(
                        {
                            "text": (
                                "Compound X reduced tumor growth in one paper and increased it "
                                "in another; the evidence conflicts."
                            ),
                            "cited_claim_ids": [claim_id],
                            "hypothesis_ids": [],
                            "limitations": ["two-paper fixture"],
                            "open_questions": ["which dose?"],
                            "confidence": "low",
                        }
                    ),
                ),
            ),
            finish_reason="tool_calls",
            number=2,
        ),
        _response(content=final_text, number=3),
    ]


def _factory(script: list[ChatResponse], captured: list[Any]) -> Any:
    def make(*_args: Any, **_kwargs: Any) -> ScriptedClient:
        client = ScriptedClient(script)
        captured.append(client)
        return client

    return make


def test_cli_run_inprocess_and_replay(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    db, artifacts, corpus = _seed(tmp_path)
    captured: list[Any] = []
    monkeypatch.setattr(cli, "OpenAiCompatibleClient", _factory(_script(corpus.claim_id), captured))
    code = cli.main(
        [
            "run",
            "--db",
            str(db),
            "--artifacts",
            str(artifacts),
            "--question",
            "Does compound X reduce tumor growth?",
            "--model",
            "fake-model",
            "--max-turns",
            "6",
            "--json",
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "completed"
    assert out["answer"]["question_id"]
    assert out["answer"]["version"] == 1
    run_id = out["run_id"]
    assert run_id.startswith("agent-")
    assert captured and captured[0].requests
    system = captured[0].requests[0].messages[0]
    assert system["role"] == "system"
    assert "UNTRUSTED DATA RULES" in system["content"]
    assert captured[0].requests[0].tools

    with SqliteKernel(db) as store:
        artifacts_store = FileArtifactStore(artifacts)
        assert verify_run(store, artifacts_store, run_id).ok
        replayed = replay_run(store, artifacts_store, run_id)
        assert replayed["ok"] is True
        versions = list_versions(store, out["answer"]["question_id"])
        assert versions[0]["cited_tokens"]
        assert versions[0]["config_state"] == {
            "model": "fake-model",
            "prompt_version": versions[0]["config_state"]["prompt_version"],
            "seed": "",
            "temperature": 0.0,
        }
        assert versions[0]["config_state"]["prompt_version"]
        transcript = load_transcript(store, artifacts_store, run_id)
        assert versions[0]["config_state"]["prompt_version"] == transcript["prompt_version"]
        decisions = list_decisions(store, run_id)
        assert decisions and decisions[0]["call_digest"] == "call-1"
        assert decisions[0]["model"] == "fake-model"

    code = cli.main(
        ["replay", "--db", str(db), "--artifacts", str(artifacts), "--run-id", run_id, "--json"]
    )
    assert code == 0
    replay_out = json.loads(capsys.readouterr().out)
    assert replay_out["ok"] is True
    assert replay_out["answer"]["payload"]["cited_claim_ids"] == [corpus.claim_id]
    assert replay_out["claims"][0]["citation_token"]


def test_cli_run_over_mcp_with_role_prompt(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    db, artifacts, corpus = _seed(tmp_path)
    role_file = tmp_path / "role.txt"
    role_file.write_text("CUSTOM RESEARCH ROLE", encoding="utf-8")
    captured: list[Any] = []
    monkeypatch.setattr(cli, "OpenAiCompatibleClient", _factory(_script(corpus.claim_id), captured))
    code = cli.main(
        [
            "run",
            "--db",
            str(db),
            "--artifacts",
            str(artifacts),
            "--question",
            "Does compound X reduce tumor growth?",
            "--model",
            "fake-model",
            "--transport",
            "mcp",
            "--role-prompt-file",
            str(role_file),
            "--seed",
            "7",
            "--temperature",
            "0.2",
            "--json",
        ]
    )
    assert code == 0, capsys.readouterr().err
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "completed"
    system = captured[0].requests[0].messages[0]["content"]
    assert system.startswith("CUSTOM RESEARCH ROLE")
    assert system.endswith(UNTRUSTED_DATA_RULES)
    with SqliteKernel(db) as store:
        version = list_versions(store, out["answer"]["question_id"])[0]
        assert version["config_state"]["seed"] == "7"
        assert version["config_state"]["temperature"] == 0.2
        artifacts_store = FileArtifactStore(artifacts)
        assert verify_run(store, artifacts_store, out["run_id"]).ok
        transcript = load_transcript(store, artifacts_store, out["run_id"])
        assert version["config_state"]["prompt_version"] == transcript["prompt_version"]
        decisions = list_decisions(store, out["run_id"])
        assert decisions and decisions[0]["call_digest"] == "call-1"
        assert decisions[0]["model"] == "fake-model"


def test_agent_over_mcp_client(tmp_path: Path) -> None:
    db, artifacts, corpus = _seed(tmp_path)
    store = SqliteKernel(db)
    try:
        artifacts_store = FileArtifactStore(artifacts)
        specs = build_registry().tool_specs()
        from lise_agents.transcript import canonical_json

        system = build_system_prompt("", [str(s["function"]["name"]) for s in specs])
        schema = hashlib.sha256(canonical_json([dict(s) for s in specs]).encode()).hexdigest()
        command = [
            sys.executable,
            "-m",
            "lise_agents.mcp",
            "--db",
            str(db),
            "--artifacts",
            str(artifacts),
            "--run-id",
            "agent-mcp-e2e",
            "--model",
            "fake-model",
            "--prompt-version",
            prompt_version(system, specs),
            "--schema-sha256",
            schema,
            "--question",
            "Does compound X reduce tumor growth?",
            "--domain",
            "biomed",
            "--seed",
            "0",
            "--temperature",
            "0.0",
        ]
        client = ScriptedClient(_script(corpus.claim_id))
        with McpClient(command) as provider:
            provider.initialize()
            agent = ResearchAgent(
                store,
                artifacts_store,
                client,
                provider,
                config=AgentConfig(model="fake-model"),
                session_id="agent-mcp",
            )
            result = agent.run(
                Brief(question="Does compound X reduce tumor growth?"),
                run_id="agent-mcp-e2e",
            )
        assert result.status == "completed"
        assert verify_run(store, artifacts_store, "agent-mcp-e2e").ok
    finally:
        store.close()


def test_mcp_main_serves_over_stdio(tmp_path: Path, monkeypatch: Any) -> None:
    db, artifacts, _corpus = _seed(tmp_path)
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_corpus_overview", "arguments": {}},
        },
        {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
    ]
    stdin = io.StringIO("\n".join(json.dumps(item) for item in requests) + "\n")
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    code = mcp_main(["--db", str(db), "--artifacts", str(artifacts)])
    assert code == 0
    responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [item["id"] for item in responses] == [1, 2, 3, 4]
    assert responses[0]["result"]["instructions"]
    names = {tool["name"] for tool in responses[1]["result"]["tools"]}
    assert "get_corpus_overview" in names and "record_synthesis" in names
    assert responses[2]["result"]["isError"] is False
    overview = json.loads(responses[2]["result"]["content"][0]["text"])
    assert overview["papers"] == 2
    assert any(
        item["uri"] == "lise://corpus/overview" for item in responses[3]["result"]["resources"]
    )
