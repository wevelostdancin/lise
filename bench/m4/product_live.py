#!/usr/bin/env python3
"""Answer lise.novelty prompts with a harness subagent and report stability.

The product seam builds the variants and parses the answers; this script only
moves the text across the missing provider key, like the other live benches.

Usage:
  python bench/m4/product_live.py --db DB --dir DIR build --claim ID [--claim ID ...] [--variants 3]
  python bench/m4/product_live.py --db DB --dir DIR apply --json OUT
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lise.extractor import RawExtraction
from lise.kernel import SqliteKernel
from lise.novelty import prepare_novelty, report_novelty

MODEL = "hy4-flash (harness subagent, reasoning max)"


def build(db: Path, out: Path, claims: list[str], variants: int) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, object]] = []
    with SqliteKernel(db) as kernel:
        for claim_id in claims:
            calls = prepare_novelty(kernel, claim_id, variants=variants)
            names = []
            for call in calls:
                body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in call.prompt.messages)
                filename = f"{claim_id}.{call.variant}.prompt.md"
                (out / filename).write_text(body, encoding="utf-8")
                names.append(call.variant)
            manifest.append(
                {"claim_id": claim_id, "variants": names, "priors": len(calls[0].priors)}
            )
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps({"claims": len(manifest), "variants": sum(len(m["variants"]) for m in manifest)})
    )
    return 0


def apply(db: Path, out: Path, report_path: Path | None) -> int:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    reports: list[dict[str, object]] = []
    with SqliteKernel(db) as kernel:
        for item in manifest:
            claim_id = str(item["claim_id"])
            calls = prepare_novelty(kernel, claim_id, variants=len(item["variants"]))
            raws = [
                RawExtraction(
                    raw_json=(out / f"{claim_id}.{call.variant}.answer.json").read_text(
                        encoding="utf-8"
                    ),
                    model=MODEL,
                )
                for call in calls
            ]
            reports.append(report_novelty(calls, raws))
    stability = [float(item["stability"]) for item in reports]
    payload = {
        "claims": len(reports),
        "mean_stability": round(sum(stability) / len(stability), 3) if stability else 0.0,
        "novel": sum(1 for item in reports if item["status"] == "novel"),
        "known": sum(1 for item in reports if item["status"] == "known"),
        "contested": sum(1 for item in reports if item["status"] == "contested"),
        "reports": reports,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if report_path is not None:
        report_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--claim", action="append", default=None)
    parser.add_argument("--variants", type=int, default=3)
    parser.add_argument("--json", type=Path)
    parser.add_argument("action", choices=("build", "apply"))
    args = parser.parse_args(argv)
    if args.action == "build":
        return build(args.db, args.dir, args.claim or [], args.variants)
    return apply(args.db, args.dir, args.json)


if __name__ == "__main__":
    sys.exit(main())
