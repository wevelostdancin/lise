#!/usr/bin/env python3
"""How much of the golden set the union of several models covers.

Human recall is cancelled, so the reference is no longer "what a person found":
it is what one independent extraction found, what two agreed on, and what nobody
found. That is an upper bound on model coverage, not truth, and the report says
so. Coverage is computed from stored batches only: no model is called here.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lise.extract import load_extract_batch
from lise.score import QUOTE_MATCH_MODES, golden_matches, load_golden


def _parse_runs(specs: list[str]) -> list[tuple[str, Path]]:
    runs: list[tuple[str, Path]] = []
    for spec in specs:
        name, sep, path = spec.partition("=")
        if not sep or not name or not path:
            raise SystemExit(f"--run must be NAME=DIR, got {spec!r}")
        runs.append((name, Path(path)))
    if len(runs) < 2:
        raise SystemExit("coverage needs at least two runs: --run A=DIR --run B=DIR")
    return runs


def _claims_by_case(directory: Path) -> dict[str, list[dict[str, Any]]]:
    if not directory.is_dir():
        raise SystemExit(f"not a directory: {directory}")
    found: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(directory.glob("*.json")):
        batch = load_extract_batch(path)
        found[path.stem] = [dict(claim) for claim in batch.claims]
    if not found:
        raise SystemExit(f"no batches in {directory}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", type=Path, required=True)
    parser.add_argument(
        "--run",
        action="append",
        default=[],
        required=True,
        metavar="NAME=DIR",
        help="a stored batch directory",
    )
    parser.add_argument("--match-quotes", choices=QUOTE_MATCH_MODES, default="contains")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    runs = _parse_runs(args.run)
    cases = load_golden(args.golden)
    produced = {name: _claims_by_case(directory) for name, directory in runs}
    missing = {
        name: [case.name for case in cases if case.name not in batches]
        for name, batches in produced.items()
    }
    missing = {name: names for name, names in missing.items() if names}
    if missing:
        for name, names in missing.items():
            print(f"coverage: {name} has no batch for {', '.join(names)}", file=sys.stderr)
        return 1

    rows: list[dict[str, Any]] = []
    totals = {
        "golden": sum(len(case.claims) for case in cases),
        "per_model": {name: 0 for name, _ in runs},
        "found_by_all": 0,
        "found_by_at_least_one": 0,
        "found_by_none": 0,
        "only_this_model": {name: 0 for name, _ in runs},
    }
    for case in cases:
        matches = {
            name: golden_matches(case, produced[name][case.name], match_quotes=args.match_quotes)
            for name, _ in runs
        }
        per_case = {
            "case": case.name,
            "golden": len(case.claims),
            "per_model": {name: sum(flags) for name, flags in matches.items()},
            "found_by_all": 0,
            "found_by_at_least_one": 0,
            "found_by_none": 0,
        }
        for index in range(len(case.claims)):
            found = [matches[name][index] for name, _ in runs]
            per_case["found_by_all"] += int(all(found))
            per_case["found_by_at_least_one"] += int(any(found))
            per_case["found_by_none"] += int(not any(found))
            if found.count(True) == 1:
                winner = [name for name, _ in runs][found.index(True)]
                totals["only_this_model"][winner] += 1
        rows.append(per_case)
        for name, _ in runs:
            totals["per_model"][name] += per_case["per_model"][name]
        for key in ("found_by_all", "found_by_at_least_one", "found_by_none"):
            totals[key] += per_case[key]

    report = {
        "golden": str(args.golden),
        "match_quotes": args.match_quotes,
        "models": [name for name, _ in runs],
        "runs": {name: str(directory) for name, directory in runs},
        "note": "union coverage is an upper bound on model recall, not truth",
        "totals": totals,
        "cases": rows,
    }

    header = (
        f"{'case':<16}"
        + "".join(f"{name:>10}" for name, _ in runs)
        + f"{'all':>6}{'>=1':>6}{'none':>6}"
    )
    print(header)
    for row in rows:
        line = f"{row['case']:<16}" + "".join(f"{row['per_model'][name]:>10}" for name, _ in runs)
        print(
            line
            + f"{row['found_by_all']:>6}{row['found_by_at_least_one']:>6}{row['found_by_none']:>6}"
        )
    line = f"{'TOTAL':<16}" + "".join(f"{totals['per_model'][name]:>10}" for name, _ in runs)
    print(
        line
        + f"{totals['found_by_all']:>6}{totals['found_by_at_least_one']:>6}{totals['found_by_none']:>6}"
    )
    print(
        f"golden {totals['golden']}  union {totals['found_by_at_least_one']}  "
        f"all {totals['found_by_all']}  none {totals['found_by_none']}"
    )
    if args.json is not None:
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
