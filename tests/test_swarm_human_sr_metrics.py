"""Offline human-review pool metric is pure and cheap to check."""

from __future__ import annotations

from bench.swarm.human_sr_pool import measure_pool


def test_pool_recall_counts_hits_and_misses() -> None:
    metrics = measure_pool(["PMC1", "PMC2", "PMC9"], ["PMC1", "PMC2", "PMC3"])
    assert metrics == {"pool": 3, "truth": 3, "hit": 2, "recall": 0.6667}


def test_empty_truth_has_zero_recall() -> None:
    assert measure_pool(["PMC1"], [])["recall"] == 0.0
