#!/usr/bin/env python3
"""Cluster-slice benchmark: conflict scan over one indexed cluster at scale.

Builds a synthetic corpus of --claims claims, of which a target share carries
one outcome class, then measures corpus_conflicts(outcome_class=...) - the
claim_index slice path.  The gate in PLATFORM_ROADMAP §5 is a median under
200 ms at 50 000 claims.

Usage:
  uv run python bench/platform/conflict_scale.py --claims 50000 --runs 5
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lise.kernel import SqliteKernel  # noqa: E402
from lise.models import canonical_payload  # noqa: E402
from lise.resolve import corpus_conflicts  # noqa: E402

CLASSES = (
    "glucose",
    "ketones",
    "lipids",
    "body_weight",
    "survival",
    "cell_growth",
    "tumor_initiation",
    "tumor_metabolism",
    "immune_response",
    "gene_expression",
    "protein_activity",
    "histology",
    "microbiome",
    "cognition",
    "adverse_event",
    "coagulation",
    "drug_level",
    "imaging_quality",
    "meta_summary",
    "other",
)
DIRECTIONS = ("increase", "decrease")


def build(path: Path, claims: int, target_share: float) -> tuple[int, int]:
    papers = max(2, claims // 250)
    target = max(10, int(claims * target_share))
    with SqliteKernel(path) as kernel:
        corpus = kernel.corpus()
        with kernel.write_transaction():
            paper_ids = [
                corpus.add_entity(
                    "paper",
                    canonical_payload(
                        "paper",
                        {
                            "title": f"paper {index}",
                            "authors": ["A"],
                            "year": 2020,
                            "doi": f"10.1000/scale.{index}",
                            "source": "manual",
                            "allowed_use": "open",
                        },
                    ),
                    session_id="scale",
                )
                for index in range(papers)
            ]
            for index in range(claims):
                outcome_class = "tumor_burden" if index < target else CLASSES[index % len(CLASSES)]
                paper_id = paper_ids[index % papers]
                direction = DIRECTIONS[index % 2]
                quote = f"claim {index}"
                corpus.add_entity(
                    "claim",
                    canonical_payload(
                        "claim",
                        {
                            "text": f"claim {index} says the outcome changed",
                            "paper_id": paper_id,
                            "locator": "Results",
                            "quote": quote,
                            "quote_offsets": [0, len(quote)],
                            "facets": {
                                "system": f"model {index % 50}",
                                "intervention": f"arm {index % 7}",
                                "outcome": "tumour volume",
                                "outcome_class": outcome_class,
                                "direction": direction,
                                "study_type": "in_vivo",
                            },
                        },
                    ),
                    session_id="scale",
                )
    return papers, target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claims", type=int, default=50000)
    parser.add_argument("--target-share", type=float, default=0.002)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    workdir = Path(tempfile.mkdtemp(prefix="lise-scale-"))
    db = workdir / "scale.db"
    try:
        started = time.perf_counter()
        papers, target = build(db, args.claims, args.target_share)
        build_seconds = time.perf_counter() - started

        store = SqliteKernel(db)
        try:
            timings: list[float] = []
            result = None
            for _ in range(args.runs):
                moment = time.perf_counter()
                result = corpus_conflicts(store, outcome_class="tumor_burden")
                timings.append((time.perf_counter() - moment) * 1000)
        finally:
            store.close()
        payload = {
            "claims": args.claims,
            "papers": papers,
            "target_claims": target,
            "cluster": "tumor_burden",
            "build_seconds": round(build_seconds, 3),
            "runs_ms": [round(value, 1) for value in timings],
            "median_ms": round(statistics.median(timings), 1),
            "min_ms": round(min(timings), 1),
            "max_ms": round(max(timings), 1),
            "cluster_claims": result["claims"] if result else 0,
            "pairs": len(result.get("pairs") or []) if result else 0,
            "gate_ms": 200,
            "pass": statistics.median(timings) < 200,
        }
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0 if payload["pass"] else 1
    finally:
        if not args.keep:
            import shutil

            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
