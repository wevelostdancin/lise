#!/usr/bin/env python3
"""Benchmark the shared name matcher against the flat index it replaced.

The acceptance claim of I8 is that 600+ names and 1000 pairs stay under a
second.  The legacy path is reproduced here as it was in `resolve._entity_set`:
a regular expression over every name for every value.  The new path builds one
trie per corpus and scans the value once.

Usage:
  uv run python bench/conflict/bench_matcher.py
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lise.matching import NameIndex, match_form  # noqa: E402


def _names(count: int) -> list[tuple[str, str, str]]:
    """A deterministic corpus of `count` distinct names."""
    rows: list[tuple[str, str, str]] = []
    kinds = ("compound", "gene", "tumour model", "receptor", "pathway")
    for index in range(count):
        kind = kinds[index % len(kinds)]
        rows.append((kind.split()[-1], f"{kind} {index}", f"node-{index}"))
    return rows


def _values(names: list[tuple[str, str, str]], count: int) -> list[str]:
    """Deterministic facet-like values naming one to three corpus names."""
    rng = random.Random(7)
    words = ("versus", "standard diet", "with", "plus", "levels", "under")
    values: list[str] = []
    for _ in range(count):
        picked = [rng.choice(names)[1] for _ in range(rng.randint(1, 3))]
        values.append(" ".join([rng.choice(words), *picked, rng.choice(words)]))
    return values


def _resolved(index: NameIndex, mentions: frozenset[str], value: str) -> frozenset[str]:
    found: set[str] = set()
    for owners in index.names_in(value).values():
        if len(owners) == 1:
            found.update(owners)
        else:
            touched = owners & mentions
            if len(touched) == 1:
                found.update(touched)
    return frozenset(found)


def _legacy_index(names: list[tuple[str, str, str]]) -> dict[str, frozenset[str]]:
    owners: dict[str, set[str]] = {}
    for _, name, node_id in names:
        owners.setdefault(match_form(name), set()).add(node_id)
    return {name: frozenset(nodes) for name, nodes in owners.items()}


def _legacy_resolved(
    index: dict[str, frozenset[str]], mentions: frozenset[str], value: str
) -> frozenset[str]:
    text = match_form(value)
    found: set[str] = set()
    for name, owners in index.items():
        if not re.search(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])", text):
            continue
        if len(owners) == 1:
            found.update(owners)
            continue
        touched = owners & mentions
        if len(touched) == 1:
            found.update(touched)
    return frozenset(found)


def main() -> int:
    names = _names(600)
    values = _values(names, 2000)
    mentions: frozenset[str] = frozenset()

    legacy = _legacy_index(names)
    started = time.perf_counter()
    legacy_result = [_legacy_resolved(legacy, mentions, value) for value in values]
    legacy_ms = (time.perf_counter() - started) * 1000.0

    started = time.perf_counter()
    index = NameIndex(names)
    build_ms = (time.perf_counter() - started) * 1000.0

    started = time.perf_counter()
    new_result = [_resolved(index, mentions, value) for value in values]
    scan_ms = (time.perf_counter() - started) * 1000.0

    assert new_result == legacy_result, "the trie and the flat index disagree"
    report = {
        "names": len(names),
        "pairs": len(values) // 2,
        "values": len(values),
        "index_build_ms": round(build_ms, 1),
        "scan_ms": round(scan_ms, 1),
        "legacy_scan_ms": round(legacy_ms, 1),
        "speedup": round(legacy_ms / scan_ms, 1) if scan_ms else None,
        "under_one_second": scan_ms < 1000.0,
    }
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["under_one_second"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
