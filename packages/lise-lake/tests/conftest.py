"""Shared fixtures for the lake tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from lise_lake.store import LakeStore


@pytest.fixture
def lake(tmp_path: Path) -> Iterator[LakeStore]:
    store = LakeStore(tmp_path / "lake.db")
    try:
        yield store
    finally:
        store.close()
