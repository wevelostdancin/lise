#!/usr/bin/env python3
"""Derive a paper-level gold set of opposite-direction pairs from a corpus.

The ketogenic corpus already holds, for every paper, claims about tumour growth
under a ketogenic diet.  A paper counts as "decreasing" (or "null", or
"increasing") when the majority of its tumour-burden claims say so.  Two papers
whose majorities point in opposite directions and that differ in their system
are the gold divergence pair: the intervention and the outcome agree, the model
does not, and that is exactly the heterogeneity a reader wants named.

This is a derived label, not an expert annotation: it is computed by the rule
below and recorded with the rule, so a later hand check can dispute it.

Usage:
  uv run python bench/conflict/build_gold.py --db /tmp/lise-real/m6.db \
      --out bench/conflict/ground_truth_pairs.json
"""

from __future__ import annotations

import argparse
import collections
import itertools
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lise.kernel import SqliteKernel  # noqa: E402
from lise.resolve import _entity_set, _mention_names, _name_index, _outcome_class, split_condition  # noqa: E402

OPPOSITE = (
    frozenset(("decrease", "no_effect")),
    frozenset(("increase", "no_effect")),
    frozenset(("increase", "decrease")),
)


def majority(directions: list[str]) -> str | None:
    counted = collections.Counter(
        d for d in directions if d in ("increase", "decrease", "no_effect")
    )
    if not counted:
        return None
    top, count = counted.most_common(1)[0]
    return top if count * 2 > sum(counted.values()) else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="/tmp/lise-real/m6.db")
    parser.add_argument("--out", default="bench/conflict/ground_truth_pairs.json")
    args = parser.parse_args()

    store = SqliteKernel(args.db)
    try:
        corpus = store.corpus()
        claims = corpus.page(kind="claim", limit=corpus.count(kind="claim"))
        papers = {
            node.id: node.payload
            for node in corpus.page(kind="paper", limit=corpus.count(kind="paper"))
        }
        index = _name_index(corpus)
        per_paper: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
        for claim in claims:
            facets = claim.payload.get("facets") or {}
            if _outcome_class(facets) != "tumor_burden":
                continue
            arm, _ = split_condition(str(facets.get("intervention") or ""))
            if not _entity_set(index, _mention_names(corpus, claim.id), arm):
                continue
            paper_id = claim.payload.get("paper_id")
            per_paper[paper_id].append(
                (
                    str(facets.get("direction") or ""),
                    str(facets.get("system") or ""),
                    str(facets.get("study_type") or ""),
                )
            )
    finally:
        store.close()

    studies = []
    for paper_id, rows in sorted(per_paper.items()):
        direction = majority([row[0] for row in rows])
        if direction is None:
            continue
        payload = papers.get(paper_id, {})
        studies.append(
            {
                "paper_id": paper_id,
                "pmcid": payload.get("pmcid"),
                "doi": payload.get("doi"),
                "title": payload.get("title"),
                "system": rows[0][1],
                "study_type": rows[0][2],
                "direction": direction,
                "claims": len(rows),
            }
        )

    pairs = []
    for first, second in itertools.combinations(studies, 2):
        if first["study_type"] != second["study_type"]:
            continue
        if frozenset((first["direction"], second["direction"])) in OPPOSITE:
            pairs.append(
                {
                    "a": first["pmcid"] or first["paper_id"],
                    "b": second["pmcid"] or second["paper_id"],
                    "axis": "population",
                    "note": f"{first['direction']} in {first['system'][:60]!r} against"
                    f" {second['direction']} in {second['system'][:60]!r}",
                }
            )

    document = {
        "topic": "ketogenic diet and tumour burden",
        "source": args.db,
        "rule": "per-paper majority direction over tumour-burden claims whose arm resolves to a corpus entity;"
        " opposite majorities form a gold divergence pair with the population axis",
        "caveat": "derived label, not expert annotation; a paper with mixed claims is reduced to its majority",
        "studies": studies,
        "pairs": pairs,
    }
    Path(args.out).write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )
    print(f"studies={len(studies)} pairs={len(pairs)} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
