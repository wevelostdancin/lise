"""Fixtures for the swarm tests; the doubles live in helpers.py."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel


@pytest.fixture
def artifacts() -> InMemoryArtifactStore:
    return InMemoryArtifactStore()


@pytest.fixture
def kernel(tmp_path: Path) -> Iterator[SqliteKernel]:
    with SqliteKernel(tmp_path / "swarm.db") as store:
        yield store
