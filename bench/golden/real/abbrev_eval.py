#!/usr/bin/env python3
"""Measure the abbreviation lexicon on queries that fail without it.

Eight queries are written the way a reader would write them - five use the
spelled-out form that the claim pool never contains, three use the abbreviation
the corpus does contain. A query counts as answered when the expected claim
reaches the top ten; the expected claim is named by a marker string in its text.

The corpus must already carry the curated vocabulary (bench/m3/run.py attaches
it); without the entities the long forms have nothing to expand to.

Usage:
  python bench/golden/real/abbrev_eval.py --db /tmp/lise-real/relevance.db \
      --out bench/results-abbrev-2026-11-29.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import lise.store as store_module
from lise.kernel import SqliteKernel

QUERIES: tuple[tuple[str, str], ...] = (
    ("type 2 diabetes mellitus", "t2dm"),
    ("3-oxoacid CoA-transferase 1", "oxct1"),
    ("high-density lipoprotein", "hdl"),
    ("beta-hydroxybutyrate", "βhb"),
    ("β-hydroxybutyrate dehydrogenase", "bdh1"),
    ("von Willebrand factor", "von willebrand"),
    ("ketogenic diet", "ketogenic"),
    ("T2DM", "t2dm"),
)


def _run(db: Path, expand: bool) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    if not expand:
        store_module.query_extras = lambda query, known: []  # type: ignore[assignment]
    with SqliteKernel(db) as kernel:
        corpus = kernel.corpus()
        for query, marker in QUERIES:
            found = corpus.find_claims(query, limit=10)
            rank = next(
                (
                    index + 1
                    for index, entity in enumerate(found)
                    if marker in str(entity.payload.get("text") or "").lower()
                ),
                None,
            )
            rows.append({"query": query, "marker": marker, "rank": rank, "returned": len(found)})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    with_expansion = _run(args.db, expand=True)
    without = _run(args.db, expand=False)
    hits = sum(1 for row in with_expansion if row["rank"] is not None)
    base_hits = sum(1 for row in without if row["rank"] is not None)
    report = {
        "date": "2026-11-29",
        "queries": len(QUERIES),
        "with_expansion": hits,
        "without_expansion": base_hits,
        "rows": [
            {
                "query": with_row["query"],
                "rank": with_row["rank"],
                "rank_without_expansion": without_row["rank"],
                "returned": with_row["returned"],
            }
            for with_row, without_row in zip(with_expansion, without, strict=True)
        ],
    }
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(f"hit@10 with expansion {hits}/{len(QUERIES)}, without {base_hits}/{len(QUERIES)}")
    for row in report["rows"]:
        print(f"  {row['query'][:44]:46} rank {row['rank']} (was {row['rank_without_expansion']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
