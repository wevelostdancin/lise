"""Committer, spend ledger and the PRISMA selection log."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from lise.kernel import SqliteKernel
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.prisma_log import SelectionEntry, prisma_summary, record_selection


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


def test_close_after_a_cancelled_worker_never_hangs(tmp_path: Path) -> None:
    """A cancelled run/loop must not leave close() waiting for a dead worker."""
    with SqliteKernel(tmp_path / "swarm.db") as kernel:

        async def scenario() -> None:
            committer = SingleWriterCommitter(kernel)
            committer.start()
            submitted = asyncio.create_task(committer.submit(lambda: "never runs"))
            await asyncio.sleep(0)  # the job is queued; the worker is about to run it
            worker = committer._worker
            assert worker is not None
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await asyncio.wait_for(committer.close(), timeout=2.0)
            await asyncio.sleep(0)  # let the awaiting submit task observe the exception
            assert submitted.done()
            await asyncio.gather(submitted, return_exceptions=True)

        asyncio.run(scenario())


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


def test_prisma_log_appends_versions_and_summarises_latest(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "swarm.db") as kernel:
        kernel.add_run("run-1")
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
        with kernel.locked() as conn:
            rows = conn.execute(
                "SELECT paper_id, stage, version, score FROM run_selection_log"
                " ORDER BY paper_id, stage, version"
            ).fetchall()
        assert [(row["paper_id"], row["stage"], row["version"], row["score"]) for row in rows] == [
            ("P1", "excluded_retracted", 1, 0.0),
            ("P1", "pool", 1, 3.0),
            ("P2", "abstract_triage", 1, 0.0),
            ("P2", "pool", 1, 1.0),
            ("P2", "pool", 2, 2.0),
        ]


def test_a_cancelled_submit_does_not_kill_the_writer(tmp_path: Path) -> None:
    with SqliteKernel(tmp_path / "swarm.db") as kernel:

        async def scenario() -> None:
            async with SingleWriterCommitter(kernel) as committer:
                task = asyncio.create_task(
                    committer.submit(kernel.add_audit, "agent", "slow", None, "slow job")
                )
                await asyncio.sleep(0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                result = await asyncio.wait_for(
                    committer.submit(kernel.add_audit, "agent", "after", None, "after job"),
                    timeout=2,
                )
                assert result is None
                await committer.flush()

        asyncio.run(scenario())
        assert len(kernel.audit_by_action("after")) == 1


def test_committer_runs_exactly_one_job_at_a_time(tmp_path: Path) -> None:
    import threading
    import time

    with SqliteKernel(tmp_path / "swarm.db") as kernel:
        lock = threading.Lock()
        active = 0
        peak = 0

        def job(index: int) -> int:
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.002)
            with lock:
                active -= 1
            return index

        async def scenario() -> list[int]:
            async with SingleWriterCommitter(kernel) as committer:
                return list(
                    await asyncio.gather(*(committer.submit(job, index) for index in range(20)))
                )

        assert asyncio.run(scenario()) == list(range(20))
        assert peak == 1
