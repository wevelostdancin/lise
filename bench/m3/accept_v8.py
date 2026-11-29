#!/usr/bin/env python3
"""Acceptance probe for schema v8: axes, class split and co-intervention.

The live corpus is the ketogenic one from the M6 leap (m6.db).  The probe copies
it, backfills the facets the extraction did not ask for yet (timepoint and
analysis_scope) on the named claims, splits the insulin pair into the classes
introduced by I2c, and checks:

  * the three PMC2408928 pairs become conditional_divergence(axes=[timepoint]);
  * two HDL pairs become conditional_divergence(axes=[analysis_scope]);
  * the beta-hydroxybutyrate pair is conditional_divergence(axes=[co_intervention])
    both before and after the patch: that axis is code, not data.

There is no corpus-level positive control in m6.db: every within-paper pair has
an explanatory axis.  The bare contradiction is covered by unit tests
(test_the_bare_contradiction_stays_the_positive_control); a real cross-paper
control arrives with the conflict corpus.

Known limitation: two different subgroups (dose tier vs duration) share
analysis_scope="subgroup" and stay a contradiction until subgroup identity is a
facet of its own.

Usage:
  uv run python bench/m3/accept_v8.py [--db PATH] [--keep]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from lise.kernel import SqliteKernel  # noqa: E402
from lise.models import canonical_payload  # noqa: E402
from lise.resolve import contradiction_matrix  # noqa: E402

KETO = "a95e1a1189db4911a537684e99ada4fd"
HDL = "e66ef00f"

#: Facet values a reader assigns from the quotes themselves.  "experiment
#: course" covers "growth was delayed" and "five tumours did not grow": both
#: statements are about the trajectory, not about one measurement day.
PATCHES: dict[str, dict[str, str]] = {
    "2fbe2d48": {"timepoint": "day 20"},
    "3d77d62d": {"timepoint": "endpoint"},
    "71012b98": {"timepoint": "experiment course"},
    "9db68d98": {"timepoint": "experiment course"},
    "656aed94": {"analysis_scope": "primary"},
    "04f26692": {"analysis_scope": "subgroup"},
    "6da5eb70": {"analysis_scope": "sensitivity"},
    "c70ddd32": {"analysis_scope": "subgroup"},
    "24833f76": {"outcome_class": "insulin_sensitivity"},
    "37f3a8f6": {"outcome_class": "insulin_level"},
}

TIME_PAIRS = {
    frozenset(("2fbe2d48", "3d77d62d")),
    frozenset(("3d77d62d", "71012b98")),
    frozenset(("3d77d62d", "9db68d98")),
}
SCOPE_PAIRS = {
    frozenset(("04f26692", "6da5eb70")),
    frozenset(("656aed94", "6da5eb70")),
}
CO_PAIR = frozenset(("4e8fe6fb", "8dd17e0b"))
INSULIN = frozenset(("24833f76", "37f3a8f6"))
SAME_SUBGROUP = frozenset(("04f26692", "c70ddd32"))


def patch(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        for prefix, facets in PATCHES.items():
            rows = conn.execute(
                "SELECT id, payload FROM corpus_entities WHERE id LIKE ? AND kind = 'claim'",
                (prefix + "%",),
            ).fetchall()
            if len(rows) != 1:
                raise SystemExit(f"claim prefix {prefix} matches {len(rows)} rows")
            payload = json.loads(rows[0][1])
            payload.setdefault("facets", {}).update(facets)
            clean = canonical_payload("claim", payload)
            conn.execute(
                "UPDATE corpus_entities SET payload = ? WHERE id = ?",
                (json.dumps(clean, ensure_ascii=False, sort_keys=True), rows[0][0]),
            )
        conn.commit()
    finally:
        conn.close()


def verdicts(db_path: Path, prefix: str) -> dict[frozenset[str], dict]:
    store = SqliteKernel(str(db_path))
    try:
        matches = [
            node.id
            for node in store.corpus().page(kind="hypothesis", limit=100)
            if node.id.startswith(prefix)
        ]
        if len(matches) != 1:
            raise SystemExit(f"hypothesis prefix {prefix} matches {len(matches)} nodes")
        matrix = contradiction_matrix(store, matches[0])
    finally:
        store.close()
    return {frozenset((p["a"][:8], p["b"][:8])): p for p in matrix["pairs"]}


def check(before_keto: dict, before_hdl: dict, after_keto: dict, after_hdl: dict) -> list[str]:
    failures: list[str] = []
    for pair in TIME_PAIRS:
        new = after_keto[pair]
        if new["verdict"] != "conditional_divergence" or new["axes"] != ["timepoint"]:
            failures.append(
                f"{sorted(pair)}: expected divergence/timepoint,"
                f" got {new.get('verdict')}/{(new.get('axes'))}"
            )
    for pair in SCOPE_PAIRS:
        new = after_hdl[pair]
        if new["verdict"] != "conditional_divergence" or new["axes"] != ["analysis_scope"]:
            failures.append(
                f"{sorted(pair)}: expected divergence/analysis_scope,"
                f" got {new.get('verdict')}/{(new.get('axes'))}"
            )
    for label, matrix in (("before", before_keto), ("after", after_keto)):
        co = matrix[CO_PAIR]
        if co["verdict"] != "conditional_divergence" or co["axes"] != ["co_intervention"]:
            failures.append(
                f"co-intervention {label} {sorted(CO_PAIR)}:"
                f" got {co.get('verdict')}/{(co.get('axes'))}"
            )
    insulin = after_hdl[INSULIN]
    if (
        insulin["verdict"] != "scope_difference"
        or insulin["differs"] != ["outcome"]
        or insulin["basis"] != "outcome_class"
        or "insulin_sensitivity" not in insulin["reason"]
        or "insulin_level" not in insulin["reason"]
    ):
        failures.append(
            f"insulin pair {sorted(INSULIN)}: classes are not driving the verdict: {insulin}"
        )
    subgroup = after_hdl[SAME_SUBGROUP]
    if subgroup["verdict"] != "contradiction":
        failures.append(
            f"same-scope subgroup {sorted(SAME_SUBGROUP)}: expected a known contradiction,"
            f" got {subgroup.get('verdict')}"
        )
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="/tmp/lise-real/m6.db")
    parser.add_argument("--keep", action="store_true", help="keep the patched copy")
    args = parser.parse_args()

    source = Path(args.db)
    if not source.exists():
        raise SystemExit(f"corpus {source} is missing")

    workdir = Path(tempfile.mkdtemp(prefix="lise-v8-"))
    try:
        target = workdir / "accept.db"
        shutil.copy2(source, target)

        before_keto = verdicts(target, KETO)
        before_hdl = verdicts(target, HDL)
        patch(target)
        after_keto = verdicts(target, KETO)
        after_hdl = verdicts(target, HDL)

        print(f"copy: {target}")
        print()
        print("| pair | before | after | axes |")
        print("|---|---|---|---|")
        for pair in sorted(
            TIME_PAIRS | SCOPE_PAIRS | {CO_PAIR, INSULIN, SAME_SUBGROUP}, key=sorted
        ):
            old = before_keto.get(pair) or before_hdl.get(pair) or {}
            new = after_keto.get(pair) or after_hdl.get(pair) or {}
            print(
                f"| {'/'.join(sorted(pair))} | {old.get('verdict', '-')} |"
                f" {new.get('verdict', '-')} | {new.get('axes', '-')} |"
            )

        failures = check(before_keto, before_hdl, after_keto, after_hdl)
        print()
        if failures:
            print("FAIL")
            for line in failures:
                print(" -", line)
            return 1
        print(
            "OK: 3 timepoint, 2 analysis_scope, 1 co_intervention, insulin split, "
            "subgroup limitation visible"
        )
        return 0
    finally:
        if not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
