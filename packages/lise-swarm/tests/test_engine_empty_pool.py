"""An empty pool is an honest error, not a silent empty result."""

from __future__ import annotations

import asyncio

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import ValidationError
from lise_swarm.engine import EmptyPoolError, ResearchSwarm
from lise_swarm.models import ResearchQuery


class _EmptyRetriever:
    def search(self, *_args: object, **_kwargs: object) -> object:
        from lise_lake.retriever import LakeRetrievalResult

        return LakeRetrievalResult(candidates=(), excluded_retracted=(), stats={})


def test_a_run_with_no_candidates_fails_with_empty_pool(tmp_path: object) -> None:
    kernel = SqliteKernel(tmp_path / "empty.db")  # type: ignore[operator]
    try:
        engine = ResearchSwarm(kernel, InMemoryArtifactStore(), retriever=_EmptyRetriever())  # type: ignore[arg-type]
        with pytest.raises(EmptyPoolError):
            asyncio.run(engine.run(ResearchQuery(question="nothing matches this")))
    finally:
        kernel.close()


def test_empty_pool_stays_a_validation_error(tmp_path: object) -> None:
    kernel = SqliteKernel(tmp_path / "empty2.db")  # type: ignore[operator]
    try:
        engine = ResearchSwarm(kernel, InMemoryArtifactStore(), retriever=_EmptyRetriever())  # type: ignore[arg-type]
        with pytest.raises(ValidationError):
            asyncio.run(engine.run(ResearchQuery(question="nothing matches this")))
    finally:
        kernel.close()
