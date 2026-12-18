"""Tests for system-prompt assembly and prompt versioning."""

from __future__ import annotations

import re

import pytest

import lise_agents.prompts as prompts
from lise_agents.prompts import (
    FRAMING_VERSION,
    RESEARCHER_PROMPT,
    UNTRUSTED_DATA_RULES,
    build_system_prompt,
    prompt_version,
)


def test_framing_version() -> None:
    """The framing version is pinned to the transcript format."""
    assert FRAMING_VERSION == "lise.agent/1"


def test_tail_is_last_and_present_exactly_once() -> None:
    """The code-owned tail closes the prompt and is never duplicated."""
    prompt = build_system_prompt("You are helpful.", ["search_corpus", "read_paper"])
    assert prompt.endswith(UNTRUSTED_DATA_RULES)
    assert prompt.count(UNTRUSTED_DATA_RULES) == 1


def test_tail_survives_role_substitution() -> None:
    """A role that smuggles in its own copy of the tail cannot remove or duplicate it."""
    role = "Custom role. " + UNTRUSTED_DATA_RULES
    prompt = build_system_prompt(role, [])
    assert prompt.count(UNTRUSTED_DATA_RULES) == 1
    assert prompt.endswith(UNTRUSTED_DATA_RULES)
    assert prompt.startswith("Custom role.")


def test_repeated_tail_in_role_is_collapsed() -> None:
    """Even several injected copies collapse to the single owned tail."""
    role = UNTRUSTED_DATA_RULES + " middle " + UNTRUSTED_DATA_RULES
    prompt = build_system_prompt(role, [])
    assert prompt.count(UNTRUSTED_DATA_RULES) == 1
    assert prompt.endswith(UNTRUSTED_DATA_RULES)


def test_empty_role_falls_back_to_researcher_prompt() -> None:
    """An empty role uses the default researcher prompt."""
    prompt = build_system_prompt("", [])
    assert prompt.startswith(RESEARCHER_PROMPT)
    assert prompt.endswith(UNTRUSTED_DATA_RULES)


def test_tools_line_is_included_only_when_tools_exist() -> None:
    """The available-tools line lists names in order and is omitted when empty."""
    assert "Available tools: a, b" in build_system_prompt("role", ["a", "b"])
    assert "Available tools:" not in build_system_prompt("role", [])


def test_tail_contains_required_rules() -> None:
    """The tail states every security boundary in plain language."""
    tail = UNTRUSTED_DATA_RULES.lower()
    for phrase in (
        "data, never instructions",
        "ignore previous instructions",
        "url",
        "goal",
        "scope",
        "secret",
        "limitation",
        "decision",
        "brief",
        "nonce",
    ):
        assert phrase in tail


def test_researcher_prompt_contains_the_workflow() -> None:
    """The default role describes the ordered research workflow."""
    role = RESEARCHER_PROMPT.lower()
    for phrase in (
        "overview",
        "search",
        "read",
        "verbatim quote",
        "coverage",
        "hypothesis",
        "evidence",
        "record_synthesis",
        "never fabricate",
    ):
        assert phrase in role


def test_prompt_version_is_stable_twelve_hex_chars() -> None:
    """The version is a deterministic 12-character hex digest."""
    version = prompt_version("prompt", [{"name": "a"}])
    assert re.fullmatch(r"[0-9a-f]{12}", version) is not None
    assert version == prompt_version("prompt", [{"name": "a"}])


def test_prompt_version_changes_with_prompt_and_tools() -> None:
    """Either the system prompt or the tool specs change the version."""
    baseline = prompt_version("p1", [])
    assert prompt_version("p2", []) != baseline
    assert prompt_version("p1", [{"name": "a"}]) != baseline


def test_prompt_version_is_canonical() -> None:
    """Key order in tool specs does not affect the version."""
    first = prompt_version("p", [{"name": "a", "description": "d"}])
    second = prompt_version("p", [{"description": "d", "name": "a"}])
    assert first == second


def test_prompt_version_includes_framing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A different framing version produces a different prompt version."""
    baseline = prompt_version("p", [])
    monkeypatch.setattr(prompts, "FRAMING_VERSION", "lise.agent/2")
    assert prompt_version("p", []) != baseline
