#!/usr/bin/env python3
"""Census of novelty clusters: does prior art now cross papers?

No model is called. A claim is prior-art-eligible when another paper with the
same cluster key was published earlier. This measures the substrate M4 needs,
not a novelty verdict.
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
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as store:
        corpus = store.corpus()
        claims = list(corpus.page(kind="claim", limit=100000))
        papers = {p.id: p.payload for p in corpus.page(kind="paper", limit=100000)}
        keys = {}
        for claim in claims:
            keys[claim.id] = cluster_key(store, claim.id)

    paper_of = {c.id: str(c.payload.get("paper_id") or "") for c in claims}
    day_of = {pid: str(p.get("published_at") or "")[:10] for pid, p in papers.items()}
    groups: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for claim_id, key in keys.items():
        if key is not None:
            groups[key].add(paper_of[claim_id])
    cross = {key: pids for key, pids in groups.items() if len(pids) > 1}

    with_prior = 0
    dated = 0
    for claim in claims:
        key = keys[claim.id]
        if key is None:
            continue
        day = day_of.get(paper_of[claim.id], "")
        if not day:
            continue
        dated += 1
        earlier = [
            pid
            for pid in groups[key]
            if pid != paper_of[claim.id] and day_of.get(pid, "") and day_of[pid] < day
        ]
        if earlier:
            with_prior += 1

    top = sorted(
        (
            {
                "arm": key[0].split(":", 1)[1][:12],
                "outcome": key[1].split(":", 1)[1],
                "papers": len(pids),
                "claims": sum(1 for cid, k in keys.items() if k == key),
            }
            for key, pids in cross.items()
        ),
        key=lambda row: (-row["papers"], row["outcome"]),
    )[:10]

    report = {
        "db": str(args.db),
        "papers": len(papers),
        "claims": len(claims),
        "claims_with_cluster": sum(1 for key in keys.values() if key is not None),
        "claims_without_cluster": sum(1 for key in keys.values() if key is None),
        "keys": len(groups),
        "keys_crossing_papers": len(cross),
        "claims_with_earlier_prior": with_prior,
        "claims_dated": dated,
        "top_clusters": top,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if args.json is not None:
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
