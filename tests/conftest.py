"""Shared fixtures: a fresh kernel on a temporary database."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from lise.kernel import SqliteKernel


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
    """An open kernel on a database of its own, closed after the test."""
    with SqliteKernel(tmp_path / "lise.db") as store:
        yield store
