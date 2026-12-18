"""Fixtures for the agentic-layer tests: a small corpus, no network."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper
from lise.service import attach_claim, attach_paper

RUN_ID = "agent-fixture"
TEXT_ONE = (
    "Tumor growth was reduced in treated mice. The result is clear. "
    "More words follow in the discussion."
)
QUOTE_ONE = "Tumor growth was reduced"
TEXT_TWO = (
    "Tumor growth increased in treated mice. A second study reports this. Controls were stable."
)
QUOTE_TWO = "Tumor growth increased"
FACETS = {
    "system": "mice",
    "intervention": "compound X",
    "outcome": "tumor growth",
    "direction": "decrease",
    "study_type": "in_vivo",
    "outcome_class": "tumor_burden",
}


@dataclass(frozen=True)
class Corpus:
    kernel: SqliteKernel
    artifacts: InMemoryArtifactStore
    run_id: str
    paper_id: str
    second_paper_id: str
    claim_id: str
    second_claim_id: str
    text: str
    quote: str
    second_text: str
    second_quote: str


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forbid real sockets so an accidental network call fails the test."""

    def blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("network access is forbidden in tests")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


@pytest.fixture
def kernel(tmp_path: Path) -> Iterator[SqliteKernel]:
    with SqliteKernel(tmp_path / "agents.db") as store:
        yield store


@pytest.fixture
def artifacts() -> InMemoryArtifactStore:
    return InMemoryArtifactStore()


def _add_paper(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    *,
    pmid: str,
    title: str,
    text: str,
) -> str:
    return attach_paper(
        kernel,
        Paper(
            title=title,
            authors=("Doe J",),
            year=2024,
            pmid=pmid,
            allowed_use="open",
        ),
        session_id="agent-test",
        artifact_store=artifacts,
        artifact_text=text,
        run_id=RUN_ID,
    )


def _add_claim(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    paper_id: str,
    *,
    text: str,
    quote: str,
    paper_text: str,
    direction: str,
) -> str:
    start = paper_text.index(quote)
    facets = {**FACETS, "direction": direction}
    return attach_claim(
        kernel,
        Claim(
            text=text,
            paper_id=paper_id,
            locator="Results, p. 1",
            quote=quote,
            quote_offsets=(start, start + len(quote)),
            facets=facets,
        ),
        session_id="agent-test",
        topic_id="topic-17",
        artifact_store=artifacts,
        require_artifact=True,
        run_id=RUN_ID,
    )


@pytest.fixture
def corpus(kernel: SqliteKernel, artifacts: InMemoryArtifactStore) -> Corpus:
    kernel.add_run(
        RUN_ID,
        model="test-model",
        prompt_version="test-prompt",
        seed="0",
    )
    paper_id = _add_paper(
        kernel,
        artifacts,
        pmid="pmid-17-1",
        title="Compound X reduces tumor growth",
        text=TEXT_ONE,
    )
    second_paper_id = _add_paper(
        kernel,
        artifacts,
        pmid="pmid-17-2",
        title="Compound X increases tumor growth",
        text=TEXT_TWO,
    )
    claim_id = _add_claim(
        kernel,
        artifacts,
        paper_id,
        text="Compound X reduced tumor growth",
        quote=QUOTE_ONE,
        paper_text=TEXT_ONE,
        direction="decrease",
    )
    second_claim_id = _add_claim(
        kernel,
        artifacts,
        second_paper_id,
        text="Compound X increased tumor growth",
        quote=QUOTE_TWO,
        paper_text=TEXT_TWO,
        direction="increase",
    )
    return Corpus(
        kernel=kernel,
        artifacts=artifacts,
        run_id=RUN_ID,
        paper_id=paper_id,
        second_paper_id=second_paper_id,
        claim_id=claim_id,
        second_claim_id=second_claim_id,
        text=TEXT_ONE,
        quote=QUOTE_ONE,
        second_text=TEXT_TWO,
        second_quote=QUOTE_TWO,
    )
