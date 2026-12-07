#!/usr/bin/env python3
"""Offline precision/coverage gate for structural hypotheses on the conflict fixture.

The fixture is rebuilt from checked-in extraction artifacts by
bench/conflict/rebuild_corpus.py into a temporary directory, the curated
condition vocabulary is seeded, and generate_candidates ranks the corpus with no
model and no network. A gold pair is covered when a candidate's support papers
contain both papers of the pair; precision@k asks how many of the top k
candidates cover any gold pair. Earlier coverage loss was caused by the run cap
plus empty-cell crowding (97 cheap empty cells pushed grounded disagreements
out), not by the conflict scan's recall; per-kind slotting now keeps those
disagreements. Both emitted coverage (gated) and uncapped/generated coverage
(informational) are recorded so the cause of any gap stays legible.

Usage:
    python bench/hypotheses/eval.py
    python bench/hypotheses/eval.py --record-baseline
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from lise.hypotheses import CANDIDATE_ALGORITHM, generate_candidates  # noqa: E402
from lise.kernel import SqliteKernel  # noqa: E402
from lise.vocabulary import seed_conditions  # noqa: E402

BASELINE = Path(__file__).with_name("baseline.json")
BASELINE_COMMIT = "fa847e0"
GOLD = ROOT / "bench" / "conflict" / "ground_truth_pairs.json"
REBUILD = ROOT / "bench" / "conflict" / "rebuild_corpus.py"
KS = (1, 3, 5, 10)


def _build_fixture(db: Path) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, str(REBUILD), "--out", str(db)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def _gold_pairs(corpus: Any) -> tuple[list[tuple[str, str]], int]:
    raw = json.loads(GOLD.read_text(encoding="utf-8"))["pairs"]
    by_pmcid: dict[str, str] = {}
    for paper in corpus.page(kind="paper", limit=1000):
        pmcid = paper.payload.get("pmcid")
        if isinstance(pmcid, str):
            by_pmcid[pmcid.upper()] = paper.id
    pairs = []
    for row in raw:
        left = by_pmcid.get(str(row["a"]).upper())
        right = by_pmcid.get(str(row["b"]).upper())
        if left is not None and right is not None:
            pairs.append((left, right))
    return pairs, len(raw)


def _covers(candidate: Mapping[str, Any], pairs: list[tuple[str, str]]) -> bool:
    papers = set(candidate["support"]["papers"])
    return any(set(pair) <= papers for pair in pairs)


def measure(db: Path) -> dict[str, Any]:
    with SqliteKernel(db) as kernel:
        seed_conditions(kernel, session_id="hypotheses-bench")
        result = generate_candidates(kernel)
        generated_total = sum(result["counts"]["generated"].values())
        all_candidates = generate_candidates(kernel, max_candidates=generated_total)["candidates"]
        pairs, gold_count = _gold_pairs(kernel.corpus())
        candidates = result["candidates"]
        precision = {
            f"precision_at_{k}": round(
                sum(_covers(candidate, pairs) for candidate in candidates[:k]) / k, 4
            )
            for k in KS
        }
        coverage = round(
            sum(any(set(pair) <= set(c["support"]["papers"]) for c in candidates) for pair in pairs)
            / max(1, len(pairs)),
            4,
        )
        uncapped_coverage = round(
            sum(
                any(set(pair) <= set(c["support"]["papers"]) for c in all_candidates)
                for pair in pairs
            )
            / max(1, len(pairs)),
            4,
        )
        composition = {
            "emitted": result["counts"]["emitted"],
            "top_10": {
                kind: sum(1 for c in candidates[:10] if c["kind"] == kind)
                for kind in ("contradiction", "empty_cell", "negative_result")
            },
        }
        checks = {
            "ketogenic_tumour_burden_in_vivo_disagreement": any(
                c["kind"] == "contradiction"
                and c["subject"]["outcome"] == "tumor_burden"
                and c["subject"]["study_type"] == "in_vivo"
                and "hfkd" in c["subject"]["arm"].split()
                and _covers(c, pairs)
                for c in candidates
            ),
            "gold_pair_in_top_ten": any(_covers(c, pairs) for c in candidates[:10]),
        }
        return {
            **precision,
            "coverage": coverage,
            "uncapped_coverage": uncapped_coverage,
            "gold_pairs": gold_count,
            "mapped_pairs": len(pairs),
            "counts": result["counts"],
            "composition": composition,
            "expected_checks": checks,
            "algorithm": CANDIDATE_ALGORITHM,
        }


def gate(metrics: Mapping[str, Any], baseline: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    for key in ("precision_at_10", "coverage"):
        if float(metrics[key]) < float(baseline[key]):
            errors.append(f"{key} {metrics[key]} below baseline {baseline[key]}")
    for name, ok in metrics["expected_checks"].items():
        if not ok:
            errors.append(f"expected candidate check failed: {name}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-baseline", action="store_true")
    args = parser.parse_args(argv)
    started = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="lise-hypotheses-bench-") as directory:
        fixture = _build_fixture(Path(directory) / "conflict.db")
        metrics = measure(Path(directory) / "conflict.db")

    print(
        f"fixture papers={fixture['papers']} claims={fixture['claims']}"
        f" gold_pairs={metrics['gold_pairs']} mapped={metrics['mapped_pairs']}"
    )
    print(
        " ".join(f"precision_at_{k}={metrics.get('precision_at_' + str(k), 0):.4f}" for k in KS)
        + f" coverage={metrics['coverage']:.4f}"
        + f" uncapped_coverage={metrics['uncapped_coverage']:.4f}"
    )
    print(f"counts={json.dumps(metrics['counts'], sort_keys=True)}")
    print(f"composition={json.dumps(metrics['composition'], sort_keys=True)}")
    print(f"checks={json.dumps(metrics['expected_checks'], sort_keys=True)}")
    print(f"wall_s={time.perf_counter() - started:.2f}")

    if args.record_baseline:
        baseline = {
            "commit": BASELINE_COMMIT,
            "measured_on": "re-recorded at fa847e0 with review fixes uncommitted",
            "fixture": {"papers": fixture["papers"], "claims": fixture["claims"]},
            "algorithm": CANDIDATE_ALGORITHM,
            "precision_at_10": metrics["precision_at_10"],
            "coverage": metrics["coverage"],
            "uncapped_coverage": metrics["uncapped_coverage"],
            "precision_at_1": metrics["precision_at_1"],
            "precision_at_3": metrics["precision_at_3"],
            "precision_at_5": metrics["precision_at_5"],
            "counts": metrics["counts"],
            "composition": metrics["composition"],
            "expected_checks": metrics["expected_checks"],
        }
        BASELINE.write_text(
            json.dumps(baseline, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(baseline, indent=2, sort_keys=True))
        return 0

    if not BASELINE.exists():
        print(f"missing baseline: {BASELINE}; run --record-baseline", file=sys.stderr)
        return 1
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    errors = gate(metrics, baseline)
    for error in errors:
        print(f"hypotheses bench: {error}", file=sys.stderr)
    if errors:
        return 1
    print("hypotheses bench: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
