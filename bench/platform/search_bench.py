#!/usr/bin/env python3
"""Deterministic 10k regression gate for the one ranked search door.

A synthetic corpus of 10,000 claims (1,000 papers, ten claims each) is built
through the public `add_entity` path; every claim owns a unique four-token
vocabulary phrase, so 200 labelled queries have a known single relevant claim
and recall@10 is simply "is that id in the top ten".

Two numbers are gated. The gate fails when recall@10 drops below the recorded
baseline, or when p95 latency exceeds the documented noise allowance:

    tolerance = max(baseline_p95_ms + 10 ms, baseline_p95_ms * 1.25)

The baseline is measured on this fixture with the ranker being replaced
(`SqliteCorpusStore.find_claims` at 5c7c849, the eval path); the old wire
ranker (strict-AND SQL from `lise_web.answer` at 5c7c849) is measured on the
same fixture and recorded alongside it for comparison. No network, no model,
no wall-clock constants: a regression is relative to a measured number.

Usage:
    python bench/platform/search_bench.py            # gate against baseline
    python bench/platform/search_bench.py --record-baseline  # re-measure
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from lise.kernel import SqliteKernel

WORKS = 10_000
PAPERS = 1_000
QUERIES = 200
WARMUP = 20
LIMIT = 10
EXTRA_MS = 10.0
FACTOR = 1.25
BASELINE = Path(__file__).with_name("search_baseline.json")

_ROOTS_A = (
    "hepatic",
    "renal",
    "tumour",
    "immune",
    "neuronal",
    "cardiac",
    "pulmonary",
    "muscle",
    "gut",
    "bone",
)
_ROOTS_B = (
    "glucose",
    "ketone",
    "lipid",
    "insulin",
    "cytokine",
    "receptor",
    "enzyme",
    "gene",
    "protein",
    "cell",
)
_ROOTS_C = (
    "response",
    "pathway",
    "marker",
    "level",
    "culture",
    "assay",
    "cohort",
    "trial",
    "model",
    "signal",
)
_PHASES = tuple(f"phase{index}" for index in range(1, 11))

# Frozen strict-AND wire ranker from lise_web.answer at 5c7c849, kept here so
# the comparison remains reproducible after the door delegates to the store.
_OLD_WIRE_SQL = """SELECT e.id AS id
  FROM corpus_claims_fts
  JOIN corpus_entities AS e ON e.rowid = corpus_claims_fts.rowid
 WHERE corpus_claims_fts MATCH ?
 ORDER BY bm25(corpus_claims_fts), e.id
 LIMIT ?
"""


def _phrase(number: int) -> tuple[str, ...]:
    return (
        _ROOTS_A[number % 10],
        _ROOTS_B[(number // 10) % 10],
        _ROOTS_C[(number // 100) % 10],
        _PHASES[(number // 1000) % 10],
    )


def _build(kernel: SqliteKernel) -> tuple[list[str], list[str]]:
    """Seed the corpus and return (claim_id, query) pairs for every work."""
    corpus = kernel.corpus()
    ids: list[str] = []
    for paper in range(PAPERS):
        head = _ROOTS_A[paper % 10]
        subject = _ROOTS_B[paper % 10]
        paper_id = corpus.add_entity(
            "paper",
            {
                "title": f"{head} {subject} clinical trial",
                "authors": ["Bench Author"],
                "year": 2024,
                "doi": f"10.1000/bench{paper}",
                "abstract": f"We measured {subject} and outcomes in {head} cohorts.",
            },
        )
        for offset in range(WORKS // PAPERS):
            number = paper * (WORKS // PAPERS) + offset
            words = _phrase(number)
            text = (
                f"{' '.join(words)} intervention outcome observed in the "
                f"cohort study with repeated measures."
            )
            ids.append(
                corpus.add_entity(
                    "claim",
                    {
                        "text": text,
                        "paper_id": paper_id,
                        "locator": "section:Results",
                        "quote": text,
                        "quote_offsets": [0, len(text)],
                    },
                )
            )
    queries = [" ".join(_phrase(number)) for number in range(0, WORKS, WORKS // QUERIES)]
    return ids, queries


def _percentile(samples: list[float], fraction: float) -> float:
    """Nearest-rank percentile, so the number is an observed sample."""
    ordered = sorted(samples)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def _measure(labels: list[tuple[str, str]], lookup: Callable[[str], list[str]]) -> dict[str, float]:
    """Warm up once, then time and score every labelled query."""
    for query, _ in labels[:WARMUP]:
        lookup(query)
    hits = 0
    samples: list[float] = []
    for query, expected in labels:
        start = time.perf_counter_ns()
        found = lookup(query)
        samples.append((time.perf_counter_ns() - start) / 1_000_000)
        hits += expected in found[:LIMIT]
    return {
        "recall_at_10": round(hits / len(labels), 4),
        "p50_ms": round(statistics.median(samples), 4),
        "p95_ms": round(_percentile(samples, 0.95), 4),
    }


def _old_wire(store: SqliteKernel, query: str) -> list[str]:
    expression = " AND ".join('"' + token + '"' for token in query.split())
    try:
        with store.locked() as conn:
            rows = conn.execute(_OLD_WIRE_SQL, (expression, LIMIT)).fetchall()
    except Exception:  # a broken index is a zero-result search in the old door
        return []
    return [str(row["id"]) for row in rows]


def _commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _record(kernel: SqliteKernel, labels: list[tuple[str, str]]) -> dict[str, Any]:
    corpus = kernel.corpus()
    baseline = _measure(
        labels, lambda query: [e.id for e in corpus.find_claims(query, limit=LIMIT)]
    )
    wire = _measure(labels, lambda query: _old_wire(kernel, query))
    return {
        "works": WORKS,
        "queries": QUERIES,
        "recall_at_10": baseline["recall_at_10"],
        "p50_ms": baseline["p50_ms"],
        "p95_ms": baseline["p95_ms"],
        "commit": _commit(),
        "ranker_path": "lise.store.SqliteCorpusStore.find_claims at 5c7c849 (eval path)",
        "tolerance": {
            "rule": "max(baseline_p95_ms + extra_ms, baseline_p95_ms * factor)",
            "extra_ms": EXTRA_MS,
            "factor": FACTOR,
        },
        "old_wire": {
            "recall_at_10": wire["recall_at_10"],
            "p50_ms": wire["p50_ms"],
            "p95_ms": wire["p95_ms"],
            "ranker_path": "lise_web.answer.search_view strict-AND SQL at 5c7c849",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-baseline", action="store_true")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="lise-search-bench-") as directory:
        with SqliteKernel(Path(directory) / "bench.db") as kernel:
            ids, queries = _build(kernel)
            labels = [
                (query, ids[index * (WORKS // QUERIES)]) for index, query in enumerate(queries)
            ]
            print(f"works={WORKS} queries={QUERIES}")
            if args.record_baseline:
                baseline = _record(kernel, labels)
                BASELINE.write_text(
                    json.dumps(baseline, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                print(json.dumps(baseline, indent=2, sort_keys=True))
                return 0

            if not BASELINE.exists():
                print(f"missing baseline: {BASELINE}; run --record-baseline", file=sys.stderr)
                return 1
            saved = json.loads(BASELINE.read_text(encoding="utf-8"))
            if saved.get("works") != WORKS or saved.get("queries") != QUERIES:
                print("baseline fixture size does not match this bench", file=sys.stderr)
                return 1
            corpus = kernel.corpus()
            current = _measure(
                labels,
                lambda query: [
                    hit.id for hit in corpus.search_page(query, kind="claim", limit=LIMIT).hits
                ],
            )
            allowed = max(float(saved["p95_ms"]) + EXTRA_MS, float(saved["p95_ms"]) * FACTOR)
            recall_ok = current["recall_at_10"] >= float(saved["recall_at_10"])
            latency_ok = current["p95_ms"] <= allowed
            print(
                f"recall@10={current['recall_at_10']:.4f} "
                f"(baseline {float(saved['recall_at_10']):.4f}) "
                f"p50_ms={current['p50_ms']:.4f} p95_ms={current['p95_ms']:.4f} "
                f"(baseline {float(saved['p95_ms']):.4f}, allowed {allowed:.4f})"
            )
            if not recall_ok or not latency_ok:
                print("search bench 10k: REGRESSION", file=sys.stderr)
                return 1
    print("search bench 10k: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
