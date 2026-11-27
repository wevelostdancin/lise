"""Shared fixtures for the atlas test suite (CONTRACT, T1)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from atlas.kernel import SqliteKernel
from atlas.runs import SqliteRunRegistry


@pytest.fixture
def kernel(tmp_path) -> Iterator[SqliteKernel]:
    """A fresh SQLite kernel backed by a database in a temporary directory."""
    with SqliteKernel(tmp_path / "atlas.db") as store:
        yield store


@pytest.fixture
def store(kernel: SqliteKernel):
    """Corpus store sharing the kernel connection."""
    # Imported lazily: the corpus layer is owned by another task.
    from atlas.store import SqliteCorpusStore

    return SqliteCorpusStore(kernel)


@pytest.fixture
def runs(kernel: SqliteKernel) -> SqliteRunRegistry:
    """Run registry sharing the kernel connection."""
    return SqliteRunRegistry(kernel)
