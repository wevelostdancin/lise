#!/usr/bin/env python3
"""Measure facet completeness and whether a missing facet blocks any pair.

Read-only over an existing corpus. It answers the question the M3 plan asks: is
the matrix unable to compare claims because they lack facets, or because their
conditions genuinely differ? A pair is *blocked* only when it is
`insufficient_scope`: every comparable facet present on both sides agrees and a
required one is absent. A `scope_difference` pair cannot become a contradiction
by filling a missing facet — it already differs on a present one — and an
`agree` pair never reaches the facet comparison at all.

Usage:
  python bench/m3/facet_gap.py --db /tmp/lise-real/relevance.db [--json PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel
from lise.models import REQUIRED_FACETS
from lise.resolve import contradiction_matrix


def _papers(corpus: Any) -> dict[str, str]:
    titles: dict[str, str] = {}
    for node in corpus.page(kind="paper", limit=10_000):
        titles[node.id] = str(node.payload.get("pmcid") or node.id)
    return titles


def _completeness(corpus: Any, titles: dict[str, str]) -> dict[str, Any]:
    rows: dict[str, dict[str, int]] = {}
    for claim in corpus.page(kind="claim", limit=100_000):
        payload = claim.payload
        pmcid = titles.get(str(payload.get("paper_id") or ""), "unknown")
        row = rows.setdefault(pmcid, {"claims": 0, "complete": 0, "no_facets": 0})
        facets = payload.get("facets") or {}
        row["claims"] += 1
        row["complete"] += int(set(facets) >= REQUIRED_FACETS)
        row["no_facets"] += int(not facets)
    total = {
        key: sum(row[key] for row in rows.values()) for key in ("claims", "complete", "no_facets")
    }
    return {"by_paper": dict(sorted(rows.items())), "total": total}


def _hypotheses(store: SqliteKernel) -> dict[str, dict[str, Any]]:
    corpus = store.corpus()
    out: dict[str, dict[str, Any]] = {}
    for node in corpus.page(kind="hypothesis", limit=10_000):
        matrix = contradiction_matrix(store, node.id)
        claims = matrix["claims"]
        out[str(node.payload.get("text") or node.id)] = {
            "claims": len(claims),
            "complete": sum(int(set(c["facets"]) >= REQUIRED_FACETS) for c in claims),
            "summary": dict(matrix["summary"]),
            "pairs_that_could_flip_on_a_filled_facet": sum(
                int(pair["verdict"] == "insufficient_scope") for pair in matrix["pairs"]
            ),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as store:
        corpus = store.corpus()
        titles = _papers(corpus)
        report = {
            "date": date.today().isoformat(),
            "required_facets": sorted(REQUIRED_FACETS),
            "papers": _completeness(corpus, titles),
            "hypotheses": _hypotheses(store),
        }
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
