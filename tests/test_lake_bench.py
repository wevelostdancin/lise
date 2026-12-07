"""Argument parsing for the lake bench: defaults and strict positive ints."""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).resolve().parents[1] / "bench" / "platform" / "lake_bench.py"
_SPEC = spec_from_file_location("lake_bench_args", _MODULE_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

parse_args = _MODULE.parse_args


def test_defaults_keep_the_full_hundred_k_direct_run() -> None:
    args = parse_args([])

    assert args.works == 100_000
    assert args.runs == 5


def test_flags_override_both_defaults() -> None:
    args = parse_args(["--works", "5000", "--runs", "2"])

    assert args.works == 5_000
    assert args.runs == 2


@pytest.mark.parametrize("flag", ["--works", "--runs"])
@pytest.mark.parametrize("value", ["0", "-1", "true", "1.5", "abc"])
def test_non_positive_or_non_integer_values_are_rejected(flag: str, value: str) -> None:
    with pytest.raises(SystemExit) as excinfo:
        parse_args([flag, value])

    assert excinfo.value.code == 2
