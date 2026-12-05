#!/usr/bin/env python3
"""Acceptance probe for the divergence axes on the reproducible conflict corpus.

The probe no longer depends on the lost /tmp/lise-real/m6.db or on the random
uuid4 prefixes that database happened to assign.  It rebuilds conflict_v1 from
the checked-in extraction artifacts via bench.corpora.loader, finds the target
claims by (pmcid, quote prefix) and asserts the verdicts:

  * the endpoint claim against the two course claims in PMC2408928 becomes
    conditional_divergence(axes=["timepoint"]) once timepoint is filled;
  * the endpoint claim against the day-20 claim stays insufficient_scope,
    because that claim has direction "mixed" and an unknown direction cannot
    be reported as a disagreement;

The HDL, co-intervention and insulin checks from the m6.db era are not
reproducible here: their claims lived in that database only.  They remain
covered by the unit tests of resolve/novelty, and re-entering them on a real
corpus is part of Заход 1, where the HDL paper is re-extracted with scopes.

Usage:
  uv run python bench/m3/accept_v8.py
  uv run python bench/m3/accept_v8.py --keep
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
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from lise import service  # noqa: E402
from lise.kernel import SqliteKernel  # noqa: E402
from lise.models import canonical_payload  # noqa: E402
from lise.resolve import contradiction_matrix  # noqa: E402

KETO = "PMC2408928"

#: name -> (pmcid, quote prefix, facets the reader assigns from the quote).
#: The prefix is stable text from the checked-in extraction artifacts; a claim
#: id would change with every rebuild.
PLAN = {
    "day20": (KETO, "After day 20", {"timepoint": "day 20"}),
    "endpoint": (KETO, "At the endpoint", {"timepoint": "endpoint"}),
    "course1": (KETO, "In the ketogenic-diet group, five tumours", {"timepoint": "experiment course"}),
    "course2": (KETO, "Tumour growth was significantly delayed", {"timepoint": "experiment course"}),
}

EXPECTED = {
    "endpoint/course1": ("conditional_divergence", ["timepoint"]),
    "endpoint/course2": ("conditional_divergence", ["timepoint"]),
    "endpoint/day20": ("insufficient_scope", []),
}


def build_corpus() -> Path:
    from bench.corpora.loader import ensure_corpus

    return ensure_corpus("conflict_v1", ROOT / ".bench-cache") / "conflict.db"


def claim_rows(db: Path) -> tuple[dict[str, str], list[tuple[str, dict, str | None]]]:
    conn = sqlite3.connect(db)
    try:
        papers = {
            pid: json.loads(payload).get("pmcid")
            for pid, payload in conn.execute(
                "SELECT id, payload FROM corpus_entities WHERE kind = 'paper'"
            )
        }
        claims = []
        for cid, payload in conn.execute(
            "SELECT id, payload FROM corpus_entities WHERE kind = 'claim'"
        ):
            data = json.loads(payload)
            claims.append((cid, data, papers.get(data.get("paper_id"))))
    finally:
        conn.close()
    return papers, claims


def select(claims: list[tuple[str, dict, str | None]], pmcid: str, prefix: str) -> tuple[str, dict]:
    for cid, data, paper in claims:
        text = " ".join(str(data.get("text") or "").split())
        if paper == pmcid and text.startswith(prefix):
            return cid, data
    raise SystemExit(f"no claim of {pmcid} starts with {prefix!r}; rebuild conflict_v1")


def patch(db: Path, ids: dict[str, tuple[str, dict]]) -> None:
    conn = sqlite3.connect(db)
    try:
        for name, (cid, data) in ids.items():
            payload = json.loads(json.dumps(data))
            payload.setdefault("facets", {}).update(PLAN[name][2])
            clean = canonical_payload("claim", payload)
            conn.execute(
                "UPDATE corpus_entities SET payload = ? WHERE id = ?",
                (json.dumps(clean, ensure_ascii=False, sort_keys=True), cid),
            )
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--keep", action="store_true", help="keep the patched copy")
    args = parser.parse_args()

    source = Path(args.db) if args.db else build_corpus()
    if not source.exists():
        raise SystemExit(f"corpus {source} is missing")

    cache_root = ROOT / ".bench-cache"
    cache_root.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="lise-v8-", dir=cache_root))
    try:
        target = workdir / "accept.db"
        shutil.copy2(source, target)
        _papers, claims = claim_rows(target)
        ids = {name: select(claims, pmcid, prefix) for name, (pmcid, prefix, _f) in PLAN.items()}
        patch(target, ids)

        store = SqliteKernel(target)
        try:
            hypothesis = service.create_hypothesis(
                store,
                "Does a ketogenic diet slow tumour growth in mice?",
                session_id="accept-v8",
                run_id="accept-v8",
            )
            for _cid, data, paper in claims:
                if paper == KETO:
                    service.add_evidence(
                        store,
                        hypothesis,
                        _cid,
                        justification="PMC2408928 claim",
                        session_id="accept-v8",
                        run_id="accept-v8",
                    )
            matrix = contradiction_matrix(store, hypothesis)
        finally:
            store.close()

        found = {}
        for pair in matrix.get("pairs", []):
            a, b = pair["a"], pair["b"]
            ia = a if isinstance(a, str) else a.get("claim_id")
            ib = b if isinstance(b, str) else b.get("claim_id")
            found[frozenset((ia, ib))] = pair

        failures = []
        print("| pair | verdict | axes | reason |")
        print("|---|---|---|---|")
        for name, (verdict, axes) in EXPECTED.items():
            left, right = name.split("/")
            pair = found.get(frozenset((ids[left][0], ids[right][0])))
            if pair is None:
                failures.append(f"{name}: pair is absent from the matrix")
                print(f"| {name} | - | - | pair absent |")
                continue
            print(
                f"| {name} | {pair['verdict']} | {pair.get('axes')} |"
                f" {str(pair.get('reason', ''))[:80]} |"
            )
            if pair["verdict"] != verdict or list(pair.get("axes") or []) != axes:
                failures.append(
                    f"{name}: {pair['verdict']} {pair.get('axes')}, expected {verdict} {axes}"
                )
        print()
        if failures:
            for failure in failures:
                print(f"FAIL: {failure}")
            print(f"copy: {target}" if args.keep else "rerun with --keep for the copy")
            return 1
        print("OK: timepoint resolves the two course pairs; the mixed day-20 claim stays insufficient_scope")
        return 0
    finally:
        if not args.keep:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
