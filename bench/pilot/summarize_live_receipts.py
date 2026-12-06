"""Summarise a Contour B receipt directory as a markdown table.

Reads the committed per-run receipts (no network, no model) and prints the
distribution of every counter as median [min..max], plus the invariant that the
rejection reasons add up to claims_rejected. Used by the pass-11 report so its
numbers are derived from the receipts, not retyped.
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

__all__ = ["main", "summarise"]

KEYS = (
    "claims",
    "claims_rejected",
    "arms_refused",
    "refused_arm_claim_refs",
    "normalized_facets",
    "flat_shape_claims",
    "contexts",
    "linked",
    "dosage",
    "effect_metric",
    "failed",
    "prompt_tokens",
    "completion_tokens",
)


def summarise(receipts_dir: Path) -> dict[str, Any]:
    """Load the receipts and return per-key distributions and invariants."""
    runs = []
    for path in sorted(receipts_dir.glob("run-*.json")):
        receipt = json.loads(path.read_text(encoding="utf-8"))
        runs.append({"run": int(receipt["run"]), "counters": receipt["counters"]})
    if not runs:
        raise SystemExit(f"no run-*.json in {receipts_dir}")
    distributions = {}
    for key in KEYS:
        values = [int(run["counters"].get(key) or 0) for run in runs]
        distributions[key] = {
            "median": statistics.median(values),
            "min": min(values),
            "max": max(values),
            "per_run": values,
        }
    problems = []
    for run in runs:
        counters = run["counters"]
        reasons = counters.get("rejected_reasons") or {}
        if sum(reasons.values()) != int(counters.get("claims_rejected") or 0):
            problems.append(
                f"run {run['run']}: reasons {sum(reasons.values())} != "
                f"claims_rejected {counters.get('claims_rejected')}"
            )
    total_reasons: dict[str, int] = {}
    for run in runs:
        for key, value in (run["counters"].get("rejected_reasons") or {}).items():
            total_reasons[key] = total_reasons.get(key, 0) + int(value)
    return {
        "runs": len(runs),
        "model": json.loads((receipts_dir / f"run-{runs[0]['run']}.json").read_text())["model"],
        "distributions": distributions,
        "rejected_reasons": total_reasons,
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="summarise Contour B receipts")
    parser.add_argument(
        "--receipts",
        type=Path,
        default=Path("bench/platform/receipts/2026-12-06-z11-extract-v3"),
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = summarise(args.receipts)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    print("| метрика | median [min..max] | по прогонам |")
    print("|---|---|---|")
    for key, values in report["distributions"].items():
        print(
            f"| `{key}` | {values['median']} [{values['min']}..{values['max']}] | "
            f"{values['per_run']} |"
        )
    print()
    print("rejected_reasons:", json.dumps(report["rejected_reasons"], sort_keys=True))
    print("problems:", report["problems"] or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
