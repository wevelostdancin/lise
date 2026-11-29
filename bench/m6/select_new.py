#!/usr/bin/env python3
"""Link the keto/tumour cluster of new papers to one hypothesis.

Only papers that already hold a claim in the target cluster are selected: the
filter is deterministic, the edge decision is the product seam (lise.select).
Each worker runs the CLI, so the evidence edge carries its normal provenance.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lise.kernel import SqliteKernel
from lise.novelty import cluster_key

REPO = Path(__file__).resolve().parents[2]
PYTHON = REPO / ".venv/bin/python"


def _target_key(store: SqliteKernel, label: str, outcome_class: str) -> tuple[str, str] | None:
    corpus = store.corpus()
    node = next(
        (
            entity
            for entity in corpus.page(kind="entity", limit=10000)
            if str(entity.payload.get("label") or "").casefold() == label.casefold()
        ),
        None,
    )
    if node is None:
        return None
    return (f"intervention:{node.id}", f"outcome_class:{outcome_class}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--hypothesis", required=True)
    parser.add_argument("--arm", default="ketogenic diet")
    parser.add_argument("--outcome-class", default="tumor_burden")
    parser.add_argument("--session", default="m6")
    parser.add_argument("--model", default="xiaomi/mimo-v2.6-pro")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--out-dir", type=Path, default=REPO / "bench/m6/select-new")
    parser.add_argument("--cache-dir", type=Path, default=Path("/tmp/lise-real"))
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as store:
        target = _target_key(store, args.arm, args.outcome_class)
        if target is None:
            print(f"no entity named {args.arm!r}", flush=True)
            return 1
        linked = {link.dst_id for link in store.corpus().links_of(args.hypothesis)}
        papers: list[tuple[str, str]] = []
        seen: set[str] = set()
        for claim in store.corpus().page(kind="claim", limit=100000):
            paper_id = str(claim.payload.get("paper_id") or "")
            if not paper_id or paper_id in seen:
                continue
            if cluster_key(store, claim.id) == target:
                seen.add(paper_id)
                papers.append((paper_id, paper_id[:12]))
        print(f"target {target} papers {len(papers)} linked claims {len(linked)}", flush=True)

    papers = papers[: args.limit]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, int] = {}

    def run(item: tuple[int, tuple[str, str]]) -> None:
        index, (paper_id, label) = item
        command = [
            str(PYTHON),
            "-c",
            "import sys; from lise.cli import main; raise SystemExit(main(sys.argv[1:]))",
            "select-evidence",
            "--db",
            str(args.db),
            "--hypothesis",
            args.hypothesis,
            "--paper",
            paper_id,
            "--session",
            args.session,
            "--model",
            args.model,
            "--timeout",
            str(args.timeout),
            "--cache",
            str(args.cache_dir / f"m6-select-{index % max(1, args.workers)}.db"),
        ]
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=args.timeout + 60
        )
        results[label] = completed.returncode
        (args.out_dir / f"{label}.json").write_text(
            completed.stdout or completed.stderr, encoding="utf-8"
        )
        print(f"{label}: {completed.returncode}", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        list(pool.map(run, enumerate(papers)))
    ok = sum(1 for code in results.values() if code == 0)
    print(json.dumps({"papers": len(papers), "ok": ok, "failed": len(papers) - ok}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
