"""Fixtures for the agentic-layer tests: a small corpus, no network."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from agents_helpers import Corpus, build_corpus

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel

__all__ = ["Corpus"]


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


@pytest.fixture
def corpus(kernel: SqliteKernel, artifacts: InMemoryArtifactStore) -> Corpus:
    return build_corpus(kernel, artifacts)
