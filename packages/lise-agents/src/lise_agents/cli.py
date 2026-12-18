"""Command line for the agentic research layer: MCP server, run, replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise.llm import DEFAULT_BASE_URL, LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.models import ValidationError
from lise_agents import __version__
from lise_agents.agent import AgentConfig, AgentResult, Brief, ResearchAgent
from lise_agents.mcp import McpClient, McpError
from lise_agents.mcp import main as mcp_main
from lise_agents.prompts import build_system_prompt, prompt_version
from lise_agents.tools import build_registry
from lise_agents.transcript import canonical_json, replay_run

__all__ = ["main"]

DEFAULT_TIMEOUT = 120.0
DEFAULT_MAX_ATTEMPTS = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lise-agents",
        description="Agentic research layer over the deterministic lise corpus",
    )
    parser.add_argument("--version", action="version", version=f"lise-agents {__version__}")
    commands = parser.add_subparsers(dest="command")

    commands.add_parser(
        "mcp",
        help="run the stdio MCP server (see 'lise-agents mcp --help')",
        add_help=False,
    )

    run = commands.add_parser("run", help="run one research agent over the corpus")
    run.add_argument("--db", required=True, type=Path)
    run.add_argument("--artifacts", required=True, type=Path)
    run.add_argument("--question", required=True)
    run.add_argument("--domain", default="biomed")
    run.add_argument("--topic-id", dest="topic_id", default=None)
    run.add_argument(
        "--constraint",
        action="append",
        default=[],
        help="one operator constraint; repeat for several",
    )
    run.add_argument("--notes", default="")
    run.add_argument("--model", required=True)
    run.add_argument("--base-url", dest="base_url", default=DEFAULT_BASE_URL)
    run.add_argument("--api-key-env", dest="api_key_env", default="LISE_LLM_API_KEY")
    run.add_argument("--llm-cache", dest="llm_cache", type=Path, default=None)
    run.add_argument("--offline", action="store_true")
    run.add_argument("--transport", choices=("inprocess", "mcp"), default="inprocess")
    run.add_argument("--session-id", dest="session_id", default="agent")
    run.add_argument("--role", default="researcher")
    run.add_argument("--role-prompt-file", dest="role_prompt_file", type=Path, default=None)
    run.add_argument("--run-id", dest="run_id", default=None)
    run.add_argument("--temperature", type=float, default=0.0)
    run.add_argument("--seed", type=int, default=None)
    run.add_argument("--reasoning-effort", dest="reasoning_effort", default="")
    run.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    run.add_argument("--max-attempts", dest="max_attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    run.add_argument("--max-turns", dest="max_turns", type=int, default=24)
    run.add_argument("--max-tokens", dest="max_tokens", type=int, default=120_000)
    run.add_argument("--max-seconds", dest="max_seconds", type=float, default=900.0)
    run.add_argument("--json", action="store_true", help="print compact JSON")

    replay = commands.add_parser("replay", help="audit-replay one recorded agent run")
    replay.add_argument("--db", required=True, type=Path)
    replay.add_argument("--artifacts", required=True, type=Path)
    replay.add_argument("--run-id", dest="run_id", required=True)
    replay.add_argument("--json", action="store_true", help="print compact JSON")
    return parser


def _emit(payload: Any, *, compact: bool) -> None:
    if compact:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _schema_sha256(specs: Sequence[Any]) -> str:
    material = canonical_json([dict(spec) for spec in specs])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _role_prompt(path: Path | None) -> str | None:
    if path is None:
        return None
    return path.read_text(encoding="utf-8")


def _mcp_command(
    args: argparse.Namespace,
    *,
    run_id: str,
    brief: Brief,
    prompt_version_value: str,
    schema_sha256: str,
) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "lise_agents.mcp",
        "--db",
        str(args.db),
        "--artifacts",
        str(args.artifacts),
        "--run-id",
        run_id,
        "--session-id",
        args.session_id,
        "--model",
        args.model,
        "--prompt-version",
        prompt_version_value,
        "--schema-sha256",
        schema_sha256,
        "--question",
        brief.question,
        "--domain",
        brief.domain,
        "--agent",
        args.role,
        "--seed",
        "" if args.seed is None else str(args.seed),
        "--temperature",
        str(args.temperature),
    ]
    if brief.topic_id is not None:
        command.extend(["--topic-id", brief.topic_id])
    return command


def _run_inprocess(
    args: argparse.Namespace,
    store: SqliteKernel,
    artifacts: FileArtifactStore,
    client: OpenAiCompatibleClient,
    config: AgentConfig,
    brief: Brief,
    role_prompt: str | None,
    run_id: str,
) -> AgentResult:
    agent = ResearchAgent(
        store,
        artifacts,
        client,
        build_registry(),
        config=config,
        session_id=args.session_id,
        role=args.role,
        role_prompt=role_prompt,
    )
    return agent.run(brief, run_id=run_id)


def _run_over_mcp(
    args: argparse.Namespace,
    store: SqliteKernel,
    artifacts: FileArtifactStore,
    client: OpenAiCompatibleClient,
    config: AgentConfig,
    brief: Brief,
    role_prompt: str | None,
    run_id: str,
) -> AgentResult:
    # The server context must carry the same prompt version the agent records
    # for coverage/answer config_state; compute it from the same tool schema.
    specs = build_registry().tool_specs()
    system = build_system_prompt(role_prompt or "", [str(s["function"]["name"]) for s in specs])
    command = _mcp_command(
        args,
        run_id=run_id,
        brief=brief,
        prompt_version_value=prompt_version(system, specs),
        schema_sha256=_schema_sha256(specs),
    )
    # The MCP server never calls the model, so it must not inherit the model key.
    child_env = {key: value for key, value in os.environ.items() if key != args.api_key_env}
    with McpClient(command, env=child_env) as provider:
        provider.initialize()
        agent = ResearchAgent(
            store,
            artifacts,
            client,
            provider,
            config=config,
            session_id=args.session_id,
            role=args.role,
            role_prompt=role_prompt,
        )
        return agent.run(brief, run_id=run_id)


def _cmd_run(args: argparse.Namespace) -> int:
    brief = Brief(
        question=args.question,
        domain=args.domain,
        topic_id=args.topic_id,
        constraints=tuple(args.constraint or ()),
        notes=args.notes,
    )
    role_prompt = _role_prompt(args.role_prompt_file)
    api_key = os.environ.get(args.api_key_env, "")
    run_id = args.run_id or f"agent-{uuid4().hex[:16]}"
    llm_config = LlmConfig(
        model=args.model,
        base_url=args.base_url,
        api_key=api_key,
        timeout=args.timeout,
        max_attempts=args.max_attempts,
        temperature=args.temperature,
        seed=args.seed,
        reasoning_effort=args.reasoning_effort,
    )
    config = AgentConfig(
        model=args.model,
        base_url=args.base_url,
        api_key=api_key,
        temperature=args.temperature,
        seed=args.seed,
        reasoning_effort=args.reasoning_effort,
        timeout=args.timeout,
        max_attempts=args.max_attempts,
        max_turns=args.max_turns,
        max_tokens=args.max_tokens,
        max_seconds=args.max_seconds,
    )
    cache = LlmCache(args.llm_cache) if args.llm_cache is not None else None
    try:
        client = OpenAiCompatibleClient(llm_config, cache=cache, offline=args.offline)
        artifacts = FileArtifactStore(args.artifacts)
        with SqliteKernel(args.db) as store:
            runner = _run_over_mcp if args.transport == "mcp" else _run_inprocess
            result = runner(args, store, artifacts, client, config, brief, role_prompt, run_id)
        _emit(asdict(result), compact=args.json)
        return 0 if result.status == "completed" else 1
    finally:
        if cache is not None:
            cache.close()


def _cmd_replay(args: argparse.Namespace) -> int:
    artifacts = FileArtifactStore(args.artifacts)
    with SqliteKernel(args.db) as store:
        result = replay_run(store, artifacts, args.run_id)
    _emit(result, compact=args.json)
    return 0 if result.get("ok") is True else 1


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch one CLI invocation; returns the process exit code."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "mcp":
        return int(mcp_main(arguments[1:]))
    parser = _parser()
    args = parser.parse_args(arguments)
    if args.command == "run":
        try:
            return _cmd_run(args)
        except (ValidationError, McpError, OSError, ValueError) as exc:
            print(f"lise-agents: {exc}", file=sys.stderr)
            return 1
    if args.command == "replay":
        try:
            return _cmd_replay(args)
        except (ValidationError, McpError, OSError, ValueError) as exc:
            print(f"lise-agents: {exc}", file=sys.stderr)
            return 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
