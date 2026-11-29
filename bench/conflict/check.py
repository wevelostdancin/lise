#!/usr/bin/env python3
"""Check the corpus scan against the derived gold set.

Recall is the share of gold paper pairs the scan reports.  "Extra" pairs are
not automatically wrong: the gold set reduces each paper to its majority
direction, so a minority claim can form a real pair that the gold rule does not
see.  They are printed for a hand check, and the score is reported as is.

Usage:
  uv run python bench/conflict/check.py --db /tmp/lise-real/m6.db
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lise.kernel import SqliteKernel  # noqa: E402
from lise.resolve import corpus_conflicts  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="/tmp/lise-real/m6.db")
    parser.add_argument(
        "--gold", default=str(ROOT / "bench" / "conflict" / "ground_truth_pairs.json")
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    gold = json.loads(Path(args.gold).read_text())
    gold_pairs = {frozenset((pair["a"], pair["b"])) for pair in gold["pairs"]}

    store = SqliteKernel(args.db)
    try:
        corpus = store.corpus()
        papers = {
            node.id: node.payload
            for node in corpus.page(kind="paper", limit=corpus.count(kind="paper"))
        }
        claims = corpus.page(kind="claim", limit=corpus.count(kind="claim"))
        paper_of = {
            claim.id: (papers.get(claim.payload.get("paper_id"), {}) or {}).get("pmcid")
            for claim in claims
        }
        report = corpus_conflicts(store)
    finally:
        store.close()

    reported = set()
    for pair in report["pairs"]:
        first, second = paper_of.get(pair["a"]), paper_of.get(pair["b"])
        if first and second:
            reported.add(frozenset((first, second)))
    found = gold_pairs & reported
    extra = reported - gold_pairs
    missing = gold_pairs - reported

    result = {
        "claims": report["claims"],
        "gold_pairs": len(gold_pairs),
        "reported_paper_pairs": len(reported),
        "recall": round(len(found) / len(gold_pairs), 3) if gold_pairs else None,
        "extra": len(extra),
        "missing": len(missing),
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    print(f"claims={result['claims']} gold={len(gold_pairs)} reported_paper_pairs={len(reported)}")
    print(f"recall={len(found)}/{len(gold_pairs)}  extra={len(extra)}  missing={len(missing)}")
    if extra:
        print("extra pairs (hand check; the gold rule reduces a paper to its majority):")
        for pair in sorted(extra)[:10]:
            print("  ", "/".join(sorted(pair)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
