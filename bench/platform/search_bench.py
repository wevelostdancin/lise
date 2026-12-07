#!/usr/bin/env python3
"""Deterministic 10k regression gate for the one ranked search door.

A synthetic corpus of 10,000 claims (1,000 papers, ten claims each) is built
through the public `add_entity` path; every claim owns a unique four-token
vocabulary phrase, so 200 labelled queries have a known single relevant claim
and recall@10 is simply "is that id in the top ten".

Two numbers are gated. Each measurement runs ROUNDS=5 rounds of the 200-query
loop; the decision uses the median of the five round p95 values. The gate fails
when recall@10 drops below the recorded baseline, or when that median p95
exceeds the documented noise allowance:

    tolerance = max(baseline_p95_ms * 1.25, baseline_p95_ms + 0.5 ms)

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
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel

WORKS = 10_000
PAPERS = 1_000
QUERIES = 200
WARMUP = 20
ROUNDS = 5
LIMIT = 10
EXTRA_MS = 0.5
FACTOR = 1.25
BASELINE = Path(__file__).with_name("search_baseline.json")
#: The ranker being baselined is frozen here; find_claims is unchanged since.
BASELINE_COMMIT = "5c7c849"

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


def _measure(labels: list[tuple[str, str]], lookup: Callable[[str], list[str]]) -> dict[str, Any]:
    """Warm up once, then run ROUNDS full labelled loops and take medians."""
    for query, _ in labels[:WARMUP]:
        lookup(query)
    rounds: list[dict[str, float]] = []
    for _ in range(ROUNDS):
        hits = 0
        samples: list[float] = []
        for query, expected in labels:
            start = time.perf_counter_ns()
            found = lookup(query)
            samples.append((time.perf_counter_ns() - start) / 1_000_000)
            hits += expected in found[:LIMIT]
        rounds.append(
            {
                "recall_at_10": round(hits / len(labels), 4),
                "p50_ms": round(statistics.median(samples), 4),
                "p95_ms": round(_percentile(samples, 0.95), 4),
            }
        )
    p95_rounds = [item["p95_ms"] for item in rounds]
    return {
        "recall_at_10": rounds[-1]["recall_at_10"],
        "p50_ms": round(statistics.median([item["p50_ms"] for item in rounds]), 4),
        "p95_ms": round(statistics.median(p95_rounds), 4),
        "p95_rounds_ms": p95_rounds,
    }


def _old_wire(store: SqliteKernel, query: str) -> list[str]:
    expression = " AND ".join('"' + token + '"' for token in query.split())
    try:
        with store.locked() as conn:
            rows = conn.execute(_OLD_WIRE_SQL, (expression, LIMIT)).fetchall()
    except Exception:  # a broken index is a zero-result search in the old door
        return []
    return [str(row["id"]) for row in rows]


def _allowed_p95(baseline: Mapping[str, Any]) -> float:
    """The documented tolerance, read from the baseline when it declares one."""
    base = float(baseline["p95_ms"])
    tolerance = baseline.get("tolerance") or {}
    extra = float(tolerance.get("extra_ms", EXTRA_MS))
    factor = float(tolerance.get("factor", FACTOR))
    return max(base * factor, base + extra)


def gate_decision(measured: Mapping[str, Any], baseline: Mapping[str, Any]) -> tuple[bool, str]:
    """Pure gate: recall must not drop, median p95 must stay within tolerance."""
    recall = float(measured["recall_at_10"])
    base_recall = float(baseline["recall_at_10"])
    if recall < base_recall:
        return False, f"recall@10 {recall:.4f} below baseline {base_recall:.4f}"
    allowed = _allowed_p95(baseline)
    p95 = float(measured["p95_ms"])
    if p95 > allowed:
        return False, f"p95 {p95:.4f} ms above tolerance {allowed:.4f} ms"
    return True, f"recall@10 {recall:.4f} >= {base_recall:.4f}, p95 {p95:.4f} <= {allowed:.4f} ms"


def _record(kernel: SqliteKernel, labels: list[tuple[str, str]]) -> dict[str, Any]:
    corpus = kernel.corpus()
    baseline = _measure(
        labels, lambda query: [e.id for e in corpus.find_claims(query, limit=LIMIT)]
    )
    wire = _measure(labels, lambda query: _old_wire(kernel, query))
    return {
        "works": WORKS,
        "queries": QUERIES,
        "rounds": ROUNDS,
        "recall_at_10": baseline["recall_at_10"],
        "p50_ms": baseline["p50_ms"],
        "p95_ms": baseline["p95_ms"],
        "p95_rounds_ms": baseline["p95_rounds_ms"],
        "commit": BASELINE_COMMIT,
        "ranker_path": "lise.store.SqliteCorpusStore.find_claims at 5c7c849 (eval path)",
        "tolerance": {
            "rule": "max(baseline_p95_ms * factor, baseline_p95_ms + extra_ms)",
            "extra_ms": EXTRA_MS,
            "factor": FACTOR,
        },
        "old_wire": {
            "recall_at_10": wire["recall_at_10"],
            "p50_ms": wire["p50_ms"],
            "p95_ms": wire["p95_ms"],
            "p95_rounds_ms": wire["p95_rounds_ms"],
            "ranker_path": "lise_web.answer.search_view strict-AND SQL at 5c7c849",
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-baseline", action="store_true")
    args = parser.parse_args(argv)

    with (
        tempfile.TemporaryDirectory(prefix="lise-search-bench-") as directory,
        SqliteKernel(Path(directory) / "bench.db") as kernel,
    ):
        ids, queries = _build(kernel)
        labels = [(query, ids[index * (WORKS // QUERIES)]) for index, query in enumerate(queries)]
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
        if (
            saved.get("works") != WORKS
            or saved.get("queries") != QUERIES
            or saved.get("rounds") != ROUNDS
        ):
            print("baseline fixture/rounds do not match this bench", file=sys.stderr)
            return 1
        corpus = kernel.corpus()
        current = _measure(
            labels,
            lambda query: [
                hit.id for hit in corpus.search_page(query, kind="claim", limit=LIMIT).hits
            ],
        )
        ok, reason = gate_decision(current, saved)
        print(
            f"rounds={ROUNDS} recall@10={current['recall_at_10']:.4f} "
            f"p50_ms={current['p50_ms']:.4f} p95_ms={current['p95_ms']:.4f} "
            f"(baseline p95 {float(saved['p95_ms']):.4f})"
        )
        print(f"gate: {reason}")
        if not ok:
            print("search bench 10k: REGRESSION", file=sys.stderr)
            return 1
    print("search bench 10k: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
