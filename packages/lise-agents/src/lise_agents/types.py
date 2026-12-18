"""Shared value types for the agentic layer."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore

__all__ = ["ToolContext", "ToolOutcome", "ToolProvider", "ToolSpec"]


@dataclass(frozen=True)
class ToolContext:
    """Everything one tool call may use; the harness assembles it per call."""

    store: LiseStore
    artifacts: ArtifactStore | None = None
    run_id: str = ""
    session_id: str = "agent"
    topic_id: str | None = None
    agent: str = "researcher"
    model: str = ""
    prompt_version: str = ""
    schema_sha256: str = ""
    question: str = ""
    domain: str = "biomed"
    seed: str = ""
    temperature: float = 0.0
    call_digest: str = ""
    response_digest: str = ""
    system_fingerprint: str = ""
    cached: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0


@dataclass(frozen=True)
class ToolOutcome:
    """The result of one tool call: data on success, a readable error otherwise."""

    ok: bool
    data: Any = None
    error: str = ""


@dataclass(frozen=True)
class ToolSpec:
    """One tool: its public schema and the handler the registry calls."""

    name: str
    description: str
    input_schema: Mapping[str, Any]
    handler: Callable[[ToolContext, Mapping[str, Any]], Any]


class ToolProvider(Protocol):
    """The tool surface an agent loop talks to: in-process registry or MCP."""

    def tool_specs(self) -> tuple[Mapping[str, Any], ...]:
        """OpenAI-compatible function tool schemas for one chat request."""
        ...

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        context: ToolContext | None = None,
    ) -> ToolOutcome:
        """Run one tool call; domain errors come back as ToolOutcome(ok=False)."""
        ...
