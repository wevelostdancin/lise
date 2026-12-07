"""Unit tests for the pure 10k search-gate decision."""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_MODULE_PATH = Path(__file__).resolve().parents[1] / "bench" / "platform" / "search_bench.py"
_SPEC = spec_from_file_location("search_bench_gate", _MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

RATIO_FACTOR = _MODULE.RATIO_FACTOR
gate_decision = _MODULE.gate_decision

BASELINE = {
    "recall_at_10": 1.0,
    "p95_ms": 1.0,
    "p95_ratio": 1.0,
    "tolerance": {
        "ratio_factor": RATIO_FACTOR,
        "max_peak_python_mib": 512.0,
        "max_snapshot_build_s": 5.0,
    },
}
CONTROL = {"p95_ms": 1.0}
MEASURED = {"recall_at_10": 1.0, "p95_ms": 1.2, "peak_python_mib": 10.0, "snapshot_build_s": 0.1}


def test_recall_drop_fails_the_gate() -> None:
    measured = {**MEASURED, "recall_at_10": 0.995}

    ok, reason = gate_decision(measured, BASELINE, CONTROL)

    assert not ok
    assert "recall" in reason


def test_p95_ratio_above_tolerance_fails_the_gate() -> None:
    measured = {**MEASURED, "p95_ms": RATIO_FACTOR * 1.0 + 0.01}

    ok, reason = gate_decision(measured, BASELINE, CONTROL)

    assert not ok
    assert "ratio" in reason


def test_p95_ratio_between_baseline_and_tolerance_passes() -> None:
    ok, reason = gate_decision(MEASURED, BASELINE, CONTROL)

    assert ok
    assert "ratio" in reason


def test_same_ratio_on_a_slower_host_passes() -> None:
    """Absolute latency may differ: only the control-relative ratio matters."""
    measured = {**MEASURED, "p95_ms": 60.0}

    ok, _ = gate_decision(measured, BASELINE, {"p95_ms": 50.0})

    assert ok
