"""Committer, spend ledger and the PRISMA selection log."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lise.kernel import SqliteKernel
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.prisma_log import (
    SelectionEntry,
    ensure_prisma_table,
    prisma_summary,
    record_selection,
)


def test_one_hundred_concurrent_writes_never_lock(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "swarm.db") as kernel:

        async def scenario() -> int:
            async with SingleWriterCommitter(kernel) as committer:

                async def write(index: int) -> int:
                    return await committer.submit(
                        kernel.add_audit, "agent", "stress", None, f"job {index}"
                    )

                await asyncio.gather(*(write(index) for index in range(100)))
                await committer.flush()
                return committer.submitted

        assert asyncio.run(scenario()) == 100
        assert len(kernel.audit_by_action("stress")) == 100


def test_committer_forwards_errors_to_the_caller(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "swarm.db") as kernel:

        async def scenario() -> None:
            async with SingleWriterCommitter(kernel) as committer:
                with pytest.raises(ValueError, match="boom"):
                    await committer.submit(lambda: (_ for _ in ()).throw(ValueError("boom")))

        asyncio.run(scenario())


def test_spend_ledger_sums_calls_and_tokens() -> None:
    ledger = SpendLedger()
    ledger.record_call(prompt_tokens=100, completion_tokens=20)
    ledger.record_call(prompt_tokens=50, completion_tokens=-5)
    ledger.record_resume(3)
    ledger.record_rejections(2)
    summary = ledger.summary()
    assert summary.extractor_calls == 2
    assert summary.prompt_tokens == 150
    assert summary.completion_tokens == 20
    assert summary.resumed_papers == 3
    assert summary.rejected_claims == 2


def test_prisma_log_records_and_summarises(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "swarm.db") as kernel:
        ensure_prisma_table(kernel)
        record_selection(
            kernel,
            "run-1",
            [
                SelectionEntry("P1", "pool", score=3.0, reason="bm25"),
                SelectionEntry("P1", "excluded_retracted", reason="retracted"),
                SelectionEntry("P2", "pool", score=1.0),
                SelectionEntry("P2", "abstract_triage", reason="3 claims"),
            ],
        )
        record_selection(kernel, "run-1", [SelectionEntry("P2", "pool", score=2.0)])
        summary = prisma_summary(kernel, "run-1")
        assert summary["pool"] == 2
        assert summary["excluded_retracted"] == 1
        assert summary["abstract_triage"] == 1
        assert prisma_summary(kernel, "missing")["pool"] == 0
