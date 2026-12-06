"""Offline replay of the five committed Contour B receipts (no network)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]


def _gate() -> ModuleType:
    path = ROOT / "bench/platform/live_extract_v2.py"
    spec = importlib.util.spec_from_file_location("live_extract_v2_replay", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_replay_recomputes_the_committed_receipts() -> None:
    gate = _gate()
    report = gate.replay_receipts(ROOT / ".bench-cache")

    assert gate.baseline_errors(report) == []
    counters = report["counters"]
    assert counters["claims"] == 599
    assert counters["claims_rejected"] == 47
    assert counters["arms_refused"] == 5
    assert counters["refused_arm_claim_refs"] == 10
    assert counters["normalized_facets"] == 154
    assert counters["flat_shape_claims"] == 167
    assert counters["failed"] == 0
    assert {run["run"]: run["counters"]["claims"] for run in report["runs"]} == {
        1: 113,
        2: 109,
        3: 126,
        4: 120,
        5: 131,
    }
    assert report["rejected_reasons"] == {
        "comparator": 16,
        "context-facet": 1,
        "long": 10,
        "quote": 10,
        "arm": 10,
    }
    assert sum(report["rejected_reasons"].values()) == counters["claims_rejected"]


def test_summary_v2_keeps_the_old_summary() -> None:
    receipts = ROOT / "bench/platform/receipts/2026-12-06-extract-v2"
    summary = json.loads((receipts / "summary.json").read_text(encoding="utf-8"))
    previous = json.loads((receipts / "summary-v1.json").read_text(encoding="utf-8"))

    assert summary["format"] == "lise.extract-v2.summary/2"
    assert previous["format"] == "lise.extract-v2.summary/1"
    assert {"claims_rejected", "arms_refused", "refused_arm_claim_refs"} <= set(summary["metrics"])
