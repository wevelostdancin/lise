#!/usr/bin/env python3
"""Compare one-call batch verdicts with the per-claim verdicts on the same claims.

The batch seam is only useful if it agrees with the seam it replaces. This
script reads the step-1 per-claim JSON and the batch JSON of each article, joins
them by claim id and reports exact verdict agreement plus agreement on the
decision that matters ("does this claim get rejected"). Read-only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

_REJECTED = frozenset({"overstates", "unsupported"})


def _batch_rows(directory: Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("*.json")):
        if path.stat().st_size == 0:
            continue  # a run still in flight writes its file only at the end
        data = json.loads(path.read_text(encoding="utf-8"))
        for row in data.get("results") or []:
            rows[str(row["claim_id"])] = row
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--single", type=Path, required=True)
    parser.add_argument("--batch-dir", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    single = json.loads(args.single.read_text(encoding="utf-8"))
    batch = _batch_rows(args.batch_dir)
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for paper in single["papers"]:
        for claim in paper["claims"]:
            claim_id = str(claim["claim_id"])
            other = batch.get(claim_id)
            if other is None:
                missing.append(claim_id)
                continue
            one = str(claim["verdict"])
            many = str(other["verdict"])
            rows.append(
                {
                    "claim_id": claim_id,
                    "paper_id": paper["paper_id"],
                    "pmcid": paper["pmcid"],
                    "single": one,
                    "batch": many,
                    "agree": one == many,
                    "reject_agree": (one in _REJECTED) == (many in _REJECTED),
                    "single_reason": claim["reason"],
                    "batch_reason": other["reason"],
                }
            )

    total = len(rows)
    exact = sum(1 for row in rows if row["agree"])
    reject = sum(1 for row in rows if row["reject_agree"])
    payload = {
        "single": str(args.single),
        "batch_dir": str(args.batch_dir),
        "summary": {
            "compared": total,
            "exact_agree": exact,
            "exact_agree_share": round(exact / total, 3) if total else None,
            "reject_agree": reject,
            "reject_agree_share": round(reject / total, 3) if total else None,
            "missing_from_batch": len(missing),
        },
        "missing": missing,
        "rows": rows,
    }
    if args.json is not None:
        args.json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2, sort_keys=True))
    for row in rows:
        if not row["agree"]:
            print(f"{row['pmcid']} {row['claim_id']}: {row['single']} vs batch {row['batch']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
