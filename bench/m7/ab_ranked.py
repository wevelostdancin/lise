#!/usr/bin/env python3
"""A/B the novelty verdicts before and after prior ranking.

The before run used the old broad prior order; the after run uses ranked priors
with exact first. This compares the same claims and reports which statuses moved,
so the effect is behavioural rather than a recount over the same verdicts.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _rows(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(row["claim_id"]): row for row in data.get("rows", [])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    before = _rows(args.before)
    after = _rows(args.after)
    shared = sorted(set(before) & set(after))
    rows: list[dict[str, Any]] = []
    transitions: dict[tuple[str, str], int] = {}
    for claim_id in shared:
        old = str(
            before[claim_id].get("combined", {}).get("status") or before[claim_id].get("status")
        )
        new = str(
            after[claim_id].get("status")
            or (after[claim_id].get("combined") or {}).get("status")
            or "missing"
        )
        rows.append(
            {
                "claim_id": claim_id,
                "before": old,
                "after": new,
                "changed": old != new,
                "before_false_novel": bool(before[claim_id].get("false_novel")),
                "after_exact_false_novel": bool(after[claim_id].get("exact_false_novel")),
                "after_broader_prior": bool(after[claim_id].get("novel_with_broader_prior")),
                "after_levels": after[claim_id].get("same_direction_by_level", {}),
            }
        )
        transitions[(old, new)] = transitions.get((old, new), 0) + 1
    payload = {
        "before": str(args.before),
        "after": str(args.after),
        "summary": {
            "claims": len(shared),
            "changed": sum(1 for row in rows if row["changed"]),
            "transitions": {
                f"{old}->{new}": count for (old, new), count in sorted(transitions.items())
            },
            "before_false_novel": sum(1 for row in rows if row["before_false_novel"]),
            "after_exact_false_novel": sum(1 for row in rows if row["after_exact_false_novel"]),
            "after_broader_prior": sum(1 for row in rows if row["after_broader_prior"]),
        },
        "rows": rows,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2, sort_keys=True))
    for row in rows:
        if row["changed"]:
            print(f"{row['claim_id'][:8]}: {row['before']} -> {row['after']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
