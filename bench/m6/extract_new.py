#!/usr/bin/env python3
"""Extract claims for every full-text paper that has none yet.

Runs the product CLI in a subprocess, so the seam, the quote gate and the run
manifest are the same as a manual run. Each worker gets its own LLM cache; the
corpus is one SQLite file, written briefly at the end of each paper.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lise.kernel import SqliteKernel

REPO = Path(__file__).resolve().parents[2]
PYTHON = REPO / ".venv/bin/python"


def _papers(db: Path, limit: int) -> list[tuple[str, str]]:
    with SqliteKernel(db) as store:
        corpus = store.corpus()
        rows: list[tuple[str, str]] = []
        for paper in corpus.page(kind="paper", limit=100000):
            if not paper.payload.get("artifact_sha256"):
                continue
            if corpus.claims_of(paper.id, limit=1):
                continue
            rows.append((paper.id, str(paper.payload.get("pmcid") or paper.id)))
            if len(rows) >= limit:
                break
        return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--session", default="m6")
    parser.add_argument("--model", default="deepseek/deepseek-v4.1-flash-1017")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--limit", type=int, default=60)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--out-dir", type=Path, default=REPO / "bench/m6/live-new")
    parser.add_argument("--cache-dir", type=Path, default=Path("/tmp/lise-real"))
    args = parser.parse_args(argv)

    papers = _papers(args.db, args.limit)
    if not papers:
        print("every full-text paper already has claims", file=sys.stderr)
        return 0
    args.out_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, object]] = {}

    def run(item: tuple[int, tuple[str, str]]) -> None:
        index, (paper_id, label) = item
        cache = args.cache_dir / f"m6-extract-{index % max(1, args.workers)}.db"
        command = [
            str(PYTHON),
            "-c",
            "import sys; from lise.cli import main; raise SystemExit(main(sys.argv[1:]))",
            "extract-claims",
            "--db",
            str(args.db),
            "--paper",
            paper_id,
            "--session",
            args.session,
            "--model",
            args.model,
            "--timeout",
            str(args.timeout),
            "--cache",
            str(cache),
            "--artifacts",
            str(args.db) + ".artifacts",
            "--out",
            str(args.out_dir / f"{label}.json"),
        ]
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=args.timeout + 60
        )
        results[label] = {
            "paper_id": paper_id,
            "code": completed.returncode,
            "stdout": completed.stdout[-400:],
            "stderr": completed.stderr[-400:],
        }
        print(f"{label}: {completed.returncode}", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        list(pool.map(run, enumerate(papers)))

    ok = sum(1 for item in results.values() if item["code"] == 0)
    print(
        json.dumps(
            {"papers": len(papers), "ok": ok, "failed": len(papers) - ok},
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
