#!/usr/bin/env python3
"""Pick claims that have earlier prior art for a cross-model novelty sample.

The pick is deterministic: same cluster key, another paper published earlier.
No model is called; the output is a manifest for bench/m7/cross_model.py.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

from lise.kernel import SqliteKernel
from lise.novelty import cluster_key


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--outcome", default="tumor_burden")
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as store:
        corpus = store.corpus()
        claims = list(corpus.page(kind="claim", limit=100000))
        papers = {p.id: p.payload for p in corpus.page(kind="paper", limit=100000)}
        keys = {claim.id: cluster_key(store, claim.id) for claim in claims}

    paper_of = {c.id: str(c.payload.get("paper_id") or "") for c in claims}
    day_of = {pid: str(p.get("published_at") or "")[:10] for pid, p in papers.items()}
    groups: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for claim_id, key in keys.items():
        if key is not None:
            groups[key].add(paper_of[claim_id])
    picked: list[dict[str, object]] = []
    for claim in claims:
        key = keys[claim.id]
        if key is None or key[1] != f"outcome_class:{args.outcome}":
            continue
        day = day_of.get(paper_of[claim.id], "")
        if not day:
            continue
        earlier = [
            pid
            for pid in groups[key]
            if pid != paper_of[claim.id] and day_of.get(pid, "") and day_of[pid] < day
        ]
        if not earlier:
            continue
        picked.append(
            {
                "claim_id": claim.id,
                "paper_id": paper_of[claim.id],
                "published_at": day,
                "prior_papers": len(earlier),
                "claim": str(claim.payload.get("text") or "")[:160],
            }
        )
        if len(picked) >= args.limit:
            break
    args.out.write_text(json.dumps(picked, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"picked": len(picked), "out": str(args.out)}, ensure_ascii=False))
    return 0 if picked else 1


if __name__ == "__main__":
    raise SystemExit(main())
