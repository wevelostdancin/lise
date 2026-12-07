"""Unit tests for the pure 10k search-gate decision."""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_MODULE_PATH = Path(__file__).resolve().parents[1] / "bench" / "platform" / "search_bench.py"
_SPEC = spec_from_file_location("search_bench_gate", _MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

EXTRA_MS = _MODULE.EXTRA_MS
FACTOR = _MODULE.FACTOR
gate_decision = _MODULE.gate_decision

BASELINE = {"recall_at_10": 1.0, "p95_ms": 1.0}


def test_recall_drop_fails_the_gate() -> None:
    ok, reason = gate_decision({"recall_at_10": 0.995, "p95_ms": 1.0}, BASELINE)

    assert not ok
    assert "recall" in reason


def test_p95_above_tolerance_fails_the_gate() -> None:
    above = max(1.0 * FACTOR, 1.0 + EXTRA_MS) + 0.01
    ok, reason = gate_decision({"recall_at_10": 1.0, "p95_ms": above}, BASELINE)

    assert not ok
    assert "p95" in reason


def test_p95_between_baseline_and_tolerance_passes() -> None:
    ok, reason = gate_decision({"recall_at_10": 1.0, "p95_ms": 1.2}, BASELINE)

    assert ok
    assert "p95" in reason
