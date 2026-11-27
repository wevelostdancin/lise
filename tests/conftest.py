"""Shared fixtures for the lise test suite (CONTRACT, T1)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from lise.kernel import SqliteKernel
from lise.runs import SqliteRunRegistry


@pytest.fixture
def kernel(tmp_path) -> Iterator[SqliteKernel]:
    """A fresh SQLite kernel backed by a database in a temporary directory."""
    with SqliteKernel(tmp_path / "lise.db") as store:
        yield store


@pytest.fixture
def store(kernel: SqliteKernel):
    """Corpus store sharing the kernel connection."""
    # Imported lazily: the corpus layer is owned by another task.
    from lise.store import SqliteCorpusStore

    return SqliteCorpusStore(kernel)


@pytest.fixture
def runs(kernel: SqliteKernel) -> SqliteRunRegistry:
    """Run registry sharing the kernel connection."""
    return SqliteRunRegistry(kernel)
