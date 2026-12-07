#!/usr/bin/env python3
"""Deterministic 10k regression gate for the one ranked search door.

A synthetic corpus of 10,000 claims (1,000 papers, ten claims each) and 300
entity nodes with labels and aliases is built through the public add_entity
path. Labels are known by construction and cover three query shapes: unique
four-token queries (tier 0), multi-match queries where a shared term appears in
about 100 claims and eight times in the target (so recall@10 tests ranking, not
just presence), and synonym-only queries whose label phrase shares no FTS
token with the claim text: only the cached name snapshot's alias expansion can
find the target, so the synonym map is load-bearing in the measured path.

Each measurement runs ROUNDS=5 loops of QUERIES=200 labelled queries. The gate
is self-calibrating: the frozen old-wire control is measured on the same
fixture in the same process, and the search_page/control p95 ratio is compared
to the ratio recorded in the baseline:

    ratio = median_p95(search_page) / median_p95(old_wire)
    pass when ratio <= baseline_p95_ratio * ratio_factor (1.5)

Absolute p95 is printed for forensics but is no longer the deciding number;
recall@10 is still compared exactly to the committed baseline. Python peak
allocations (tracemalloc), snapshot build time and corpus name count are
measured and gated by documented, generous ceilings so the pass-16 memory and
index budgets are operational rather than stated wishes.

Usage:
    python bench/platform/search_bench.py
    python bench/platform/search_bench.py --record-baseline
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tempfile
import time
import tracemalloc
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
NAMES = 300
UNIQUE_QUERIES = 80
FOCUS_QUERIES = 60
SYNONYM_QUERIES = 60
GROUP_SIZE = 100
TARGET_SLOTS = (7, 23)
TARGET_REPEATS = 8
RATIO_FACTOR = 1.5
MAX_PEAK_MIB = 512.0
MAX_SNAPSHOT_S = 5.0
BASELINE = Path(__file__).with_name("search_baseline.json")
# Baseline latencies were measured on post-16.A cached-snapshot code at 8e619ba;
# 5c7c849 is the branch base whose find_claims ranking semantics are preserved.
BASELINE_COMMIT = "8e619ba (branch base 5c7c849)"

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

# Frozen strict-AND wire ranker from lise_web.answer at 5c7c849, kept here as
# the live control for the self-calibrating gate.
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


def _build(kernel: SqliteKernel) -> list[tuple[str, str]]:
    """Seed the corpus and return (query, relevant_claim_id) labels."""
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
            focus = f"focus{number // GROUP_SIZE}"
            repeats = TARGET_REPEATS if number % GROUP_SIZE in TARGET_SLOTS else 1
            alias = f" aliasword{number}" if number < SYNONYM_QUERIES else ""
            text = (
                f"{' '.join(words)} {' '.join([focus] * repeats)}{alias}"
                " intervention outcome observed in the cohort study with repeated measures."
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
    for index in range(NAMES):
        corpus.add_entity(
            "entity",
            {
                "type": "concept",
                "label": f"synonym concept label{index}",
                "aliases": [f"aliasword{index}"],
            },
        )

    labels: list[tuple[str, str]] = []
    for index in range(UNIQUE_QUERIES):
        number = index * (WORKS // UNIQUE_QUERIES)
        labels.append((" ".join(_phrase(number)), ids[number]))
    for index in range(FOCUS_QUERIES):
        group = index // len(TARGET_SLOTS)
        slot = TARGET_SLOTS[index % len(TARGET_SLOTS)]
        labels.append((f"focus{group}", ids[group * GROUP_SIZE + slot]))
    for index in range(SYNONYM_QUERIES):
        labels.append((f"synonym concept label{index}", ids[index]))
    return labels


def _index_stats(kernel: SqliteKernel) -> dict[str, float]:
    """Index budget: snapshot/trie build time and the corpus name count."""
    corpus = kernel.corpus()
    started = time.perf_counter()
    snapshot = corpus.names_snapshot()
    snapshot.index(min_chars=3)
    elapsed = time.perf_counter() - started
    return {
        "snapshot_build_s": round(elapsed, 4),
        "names_count": len(snapshot.names),
    }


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


def _allowed_ratio(baseline: Mapping[str, Any]) -> float:
    """Tolerance for the new/control p95 ratio, read from the baseline."""
    factor = float((baseline.get("tolerance") or {}).get("ratio_factor", RATIO_FACTOR))
    return float(baseline["p95_ratio"]) * factor


def gate_decision(
    measured: Mapping[str, Any], baseline: Mapping[str, Any], control: Mapping[str, Any]
) -> tuple[bool, str]:
    """Pure gate: exact recall, relative p95, and documented memory/index ceilings."""
    recall = float(measured["recall_at_10"])
    base_recall = float(baseline["recall_at_10"])
    if recall < base_recall:
        return False, f"recall@10 {recall:.4f} below baseline {base_recall:.4f}"
    control_p95 = float(control["p95_ms"])
    if control_p95 <= 0:
        return False, "control p95 must be positive"
    ratio = float(measured["p95_ms"]) / control_p95
    allowed = _allowed_ratio(baseline)
    if ratio > allowed:
        return False, f"p95 ratio {ratio:.3f} above tolerance {allowed:.3f}"
    tolerance = baseline.get("tolerance") or {}
    peak = float(measured.get("peak_python_mib", 0.0))
    peak_ceiling = float(tolerance.get("max_peak_python_mib", MAX_PEAK_MIB))
    if peak > peak_ceiling:
        return False, f"peak {peak:.1f} MiB above ceiling {peak_ceiling:.0f} MiB"
    snapshot = float(measured.get("snapshot_build_s", 0.0))
    snapshot_ceiling = float(tolerance.get("max_snapshot_build_s", MAX_SNAPSHOT_S))
    if snapshot > snapshot_ceiling:
        return False, f"snapshot build {snapshot:.3f} s above ceiling {snapshot_ceiling:.0f} s"
    return (
        True,
        f"recall@10 {recall:.4f} >= {base_recall:.4f}, p95 ratio {ratio:.3f} <= {allowed:.3f},"
        f" peak {peak:.1f} MiB <= {peak_ceiling:.0f}, snapshot {snapshot:.3f} s"
        f" <= {snapshot_ceiling:.0f} s",
    )


def _record(kernel: SqliteKernel, labels: list[tuple[str, str]]) -> dict[str, Any]:
    corpus = kernel.corpus()
    baseline = _measure(
        labels, lambda query: [e.id for e in corpus.find_claims(query, limit=LIMIT)]
    )
    wire = _measure(labels, lambda query: _old_wire(kernel, query))
    ratio = round(baseline["p95_ms"] / wire["p95_ms"], 4) if wire["p95_ms"] else 0.0
    return {
        "works": WORKS,
        "queries": QUERIES,
        "rounds": ROUNDS,
        "recall_at_10": baseline["recall_at_10"],
        "p50_ms": baseline["p50_ms"],
        "p95_ms": baseline["p95_ms"],
        "p95_rounds_ms": baseline["p95_rounds_ms"],
        "p95_ratio": ratio,
        "peak_python_mib": 0.0,  # filled by main after tracemalloc stops
        "snapshot_build_s": 0.0,  # filled by main from _index_stats
        "names_count": 0,  # filled by main from _index_stats
        "commit": BASELINE_COMMIT,
        "ranker_path": (
            "lise.store.SqliteCorpusStore.find_claims, cached-snapshot code at 8e619ba"
            " (post-16.A; ranking semantics unchanged from base 5c7c849)"
        ),
        "tolerance": {
            "rule": (
                "recall@10 >= baseline recall; median_p95/control_p95 <="
                " baseline_p95_ratio * ratio_factor; peak_python_mib <="
                " max_peak_python_mib; snapshot_build_s <= max_snapshot_build_s"
            ),
            "ratio_factor": RATIO_FACTOR,
            "max_peak_python_mib": MAX_PEAK_MIB,
            "max_snapshot_build_s": MAX_SNAPSHOT_S,
        },
        "old_wire": {
            "recall_at_10": wire["recall_at_10"],
            "p50_ms": wire["p50_ms"],
            "p95_ms": wire["p95_ms"],
            "p95_rounds_ms": wire["p95_rounds_ms"],
            "ranker_path": ("frozen strict-AND SQL from lise_web.answer at branch base 5c7c849"),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-baseline", action="store_true")
    args = parser.parse_args(argv)

    tracemalloc.start()
    try:
        with (
            tempfile.TemporaryDirectory(prefix="lise-search-bench-") as directory,
            SqliteKernel(Path(directory) / "bench.db") as kernel,
        ):
            labels = _build(kernel)
            stats = _index_stats(kernel)
            print(f"works={WORKS} queries={QUERIES} names={stats['names_count']}")
            if args.record_baseline:
                baseline = _record(kernel, labels)
                peak = tracemalloc.get_traced_memory()[1] / (1024 * 1024)
                baseline["peak_python_mib"] = round(peak, 1)
                baseline["snapshot_build_s"] = stats["snapshot_build_s"]
                baseline["names_count"] = stats["names_count"]
                BASELINE.write_text(
                    json.dumps(baseline, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                print(
                    f"peak_python_mib={baseline['peak_python_mib']:.1f}"
                    f" snapshot_build_s={stats['snapshot_build_s']:.4f}"
                    f" names={stats['names_count']}"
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
                or "p95_ratio" not in saved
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
            control = _measure(labels, lambda query: _old_wire(kernel, query))
            peak = tracemalloc.get_traced_memory()[1] / (1024 * 1024)
            measured = {**current, **stats, "peak_python_mib": peak}
            ok, reason = gate_decision(measured, saved, control)
            ratio = current["p95_ms"] / control["p95_ms"] if control["p95_ms"] else 0.0
            print(
                f"rounds={ROUNDS} recall@10={current['recall_at_10']:.4f}"
                f" p50_ms={current['p50_ms']:.4f} p95_ms={current['p95_ms']:.4f}"
                f" (control p95 {control['p95_ms']:.4f})"
            )
            print(
                f"p95_ratio={ratio:.3f} baseline_ratio={float(saved['p95_ratio']):.3f}"
                f" allowed={_allowed_ratio(saved):.3f}"
                f" peak_python_mib={peak:.1f}"
                f" snapshot_build_s={stats['snapshot_build_s']:.4f}"
                f" names={stats['names_count']}"
            )
            print(f"gate: {reason}")
            if not ok:
                print("search bench 10k: REGRESSION", file=sys.stderr)
                return 1
    finally:
        tracemalloc.stop()
    print("search bench 10k: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
