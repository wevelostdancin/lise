#!/usr/bin/env python3
"""Price one extraction configuration in tokens per matched claim.

Money is deliberately not computed: the provider returns usage, not a price, and
an invented unit cost would be a number nobody can check. The unit here is the
token, and the ratio is total tokens over matched claims, both taken from the
same run manifests the corpus already holds. A batch without a run id, a run
without a manifest and a manifest without usage are all refusals: a ratio that
silently ignores a call is a wrong ratio.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lise.eval import token_usage
from lise.kernel import SqliteKernel


def _batches(directory: Path) -> list[tuple[str, str]]:
    """(case, run_id) for every batch of one configuration, sorted by case."""
    found: list[tuple[str, str]] = []
    without: list[str] = []
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text("utf-8"))
        lineage = data.get("lineage") or {}
        run_id = data.get("run_id") or lineage.get("run_id")
        if not run_id:
            without.append(path.name)
            continue
        found.append((path.stem, str(run_id)))
    if without:
        raise SystemExit(f"batches without a run_id: {', '.join(without)}")
    if not found:
        raise SystemExit(f"no batch files in {directory}")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="corpus holding the run manifests")
    parser.add_argument("--runs", type=Path, required=True, help="directory of extract batches")
    parser.add_argument(
        "--matched", type=int, required=True, help="matched claims from the golden set"
    )
    parser.add_argument("--json", type=Path, help="write the report here")
    args = parser.parse_args(argv)

    batches = _batches(args.runs)
    with SqliteKernel(args.db) as kernel:
        usage = token_usage(kernel, [run_id for _, run_id in batches])
    if usage["missing"]:
        print(f"tokens: no manifest for {', '.join(usage['missing'])}", file=sys.stderr)
        return 1
    if usage["without_usage"]:
        print(f"tokens: no usage recorded for {', '.join(usage['without_usage'])}", file=sys.stderr)
        return 1

    by_run = {row["run_id"]: row for row in usage["detail"]}
    cases: list[dict[str, Any]] = []
    for case, run_id in batches:
        row = by_run[run_id]
        cases.append(
            {
                "case": case,
                "run_id": run_id,
                "paper_id": row["paper_id"],
                "cached": row["cached"],
                "prompt_tokens": row["prompt_tokens"],
                "completion_tokens": row["completion_tokens"],
                "total_tokens": row["prompt_tokens"] + row["completion_tokens"],
            }
        )
    total = usage["total_tokens"]
    report = {
        "runs_dir": str(args.runs),
        "batches": len(batches),
        "matched": args.matched,
        "cached": usage["cached"],
        "prompt_tokens": usage["prompt_tokens"],
        "completion_tokens": usage["completion_tokens"],
        "total_tokens": total,
        "tokens_per_matched": round(total / args.matched, 1) if args.matched > 0 else None,
        "cases": cases,
    }

    print(f"{'case':<16}{'prompt':>9}{'completion':>12}{'total':>9}")
    for row in cases:
        print(
            f"{row['case']:<16}{row['prompt_tokens']:>9}"
            f"{row['completion_tokens']:>12}{row['total_tokens']:>9}"
        )
    print(
        f"{'TOTAL':<16}{report['prompt_tokens']:>9}"
        f"{report['completion_tokens']:>12}{report['total_tokens']:>9}"
    )
    print(f"matched {args.matched}  tokens/matched {report['tokens_per_matched']}")
    if args.json is not None:
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
