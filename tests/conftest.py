"""Shared fixtures: a fresh kernel on a temporary database."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from lise.kernel import SqliteKernel


@pytest.fixture
def kernel(tmp_path: Path) -> Iterator[SqliteKernel]:
    """An open kernel on a database of its own, closed after the test."""
    with SqliteKernel(tmp_path / "lise.db") as store:
        yield store
