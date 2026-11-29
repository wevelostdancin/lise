#!/usr/bin/env python3
"""Judge every claim of one cluster and count the false-novel share.

The product seam (lise.novelty) builds the questions and parses the answers; this
script only moves the text across the missing provider key and adds the check the
seam cannot make for itself: a verdict of "novel" is a claim about the prior art,
so it can be tested against the prior art. If an earlier claim of the same
cluster reports the same direction of effect, the finding is not new and the
verdict is a false-novel.

  build  write one prompt per variant for every claim of the named cluster
  apply  parse the answers, report status and stability, count false-novel

Usage:
  python bench/m7/novelty.py --db /tmp/lise-real/v9.db --dir bench/m7/judge build
  python bench/m7/novelty.py --db /tmp/lise-real/v9.db --dir bench/m7/judge apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lise.extractor import RawExtraction
from lise.kernel import SqliteKernel
from lise.novelty import cluster_key, prepare_novelty, report_novelty

MODEL = "hy4-flash (harness subagent, reasoning max)"
ARM_LABEL = "ketogenic diet"
OUTCOME_CLASS = "tumor_burden"
#: A direction that makes two claims the same finding. "unclear" and "mixed" do
#: not say which way the outcome went, so they cannot carry the check.
_SAME_FINDING = frozenset({"increase", "decrease", "no_effect"})


def _arm_node(kernel: SqliteKernel) -> str:
    for node in kernel.corpus().page(kind="entity", limit=100000):
        names = [str(node.payload.get("label") or "")] + [
            str(alias) for alias in node.payload.get("aliases") or ()
        ]
        if any(name.casefold() == ARM_LABEL for name in names):
            return node.id
    raise SystemExit(f"no entity is labelled {ARM_LABEL!r}")


def _targets(kernel: SqliteKernel) -> list[str]:
    arm = _arm_node(kernel)
    wanted = (f"intervention:{arm}", f"outcome_class:{OUTCOME_CLASS}")
    claims = kernel.corpus().page(kind="claim", limit=100000)
    return sorted(claim.id for claim in claims if cluster_key(kernel, claim.id) == wanted)


def build(db: Path, out: Path, variants: int, limit: int) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        for claim_id in _targets(kernel):
            calls = prepare_novelty(kernel, claim_id, variants=variants, limit=limit)
            for call in calls:
                body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in call.prompt.messages)
                (out / f"{claim_id}.{call.variant}.prompt.md").write_text(body, encoding="utf-8")
            manifest.append(
                {
                    "claim_id": claim_id,
                    "claim": calls[0].claim,
                    "priors": len(calls[0].priors),
                    "variants": [call.variant for call in calls],
                }
            )
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "claims": len(manifest),
                "with_priors": sum(1 for item in manifest if item["priors"]),
                "prompts": sum(len(item["variants"]) for item in manifest),
            }
        )
    )
    return 0


def _directions(kernel: SqliteKernel, claim_ids: list[str]) -> dict[str, str]:
    nodes = kernel.corpus().get_many(claim_ids)
    return {
        claim_id: str((node.payload.get("facets") or {}).get("direction") or "")
        for claim_id, node in nodes.items()
    }


def apply(db: Path, out: Path, report_path: Path | None, limit: int) -> int:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    reports: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        for item in manifest:
            claim_id = str(item["claim_id"])
            calls = prepare_novelty(kernel, claim_id, variants=len(item["variants"]), limit=limit)
            if not calls[0].priors:
                reports.append(
                    {
                        "claim_id": claim_id,
                        "claim": item["claim"],
                        "priors": 0,
                        "status": "novel",
                        "stability": 1.0,
                        "false_novel": False,
                        "variants": [],
                    }
                )
                continue
            raws = [
                RawExtraction(
                    raw_json=(out / f"{claim_id}.{call.variant}.answer.json").read_text(
                        encoding="utf-8"
                    ),
                    model=MODEL,
                )
                for call in calls
            ]
            report = report_novelty(calls, raws)
            prior_ids = [prior.claim_id for prior in calls[0].priors]
            node = kernel.corpus().get(claim_id)
            if node is None:  # pragma: no cover - the manifest came from this corpus
                raise SystemExit(f"claim {claim_id} vanished from the corpus")
            own = str((node.payload.get("facets") or {}).get("direction") or "")
            seen = _directions(kernel, prior_ids)
            same = sorted(
                prior_id
                for prior_id, direction in seen.items()
                if own in _SAME_FINDING and direction == own
            )
            report["claim_direction"] = own
            report["priors_with_same_direction"] = same
            report["false_novel"] = bool(report["status"] == "novel" and same)
            reports.append(report)

    novel = [row for row in reports if row["status"] == "novel"]
    judged = [row for row in reports if row["priors"]]
    false_novel = [row for row in reports if row.get("false_novel")]
    payload = {
        "model": MODEL,
        "cluster": f"{ARM_LABEL} | {OUTCOME_CLASS}",
        "claims": len(reports),
        "judged": len(judged),
        "mean_stability": round(sum(float(row["stability"]) for row in judged) / len(judged), 3)
        if judged
        else 0.0,
        "known": sum(1 for row in reports if row["status"] == "known"),
        "contested": sum(1 for row in reports if row["status"] == "contested"),
        "novel": len(novel),
        "novel_without_priors": sum(1 for row in novel if not row["priors"]),
        "false_novel": len(false_novel),
        "false_novel_denominator": len(novel),
        "false_novel_rate": round(len(false_novel) / len(novel), 3) if novel else None,
        "reports": reports,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True)
    if report_path is not None:
        report_path.write_text(text + "\n", encoding="utf-8")
    print(
        json.dumps(
            {key: value for key, value in payload.items() if key != "reports"},
            ensure_ascii=False,
            indent=1,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--variants", type=int, default=3)
    #: How many earlier claims the judge sees. The product default is 20; a
    #: measurement that asks "is novel a window artefact" has to show them all.
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--json", type=Path)
    parser.add_argument("action", choices=("build", "apply"))
    args = parser.parse_args(argv)
    args.dir.mkdir(parents=True, exist_ok=True)
    if args.action == "build":
        return build(args.db, args.dir, args.variants, args.limit)
    return apply(args.db, args.dir, args.json, args.limit)


if __name__ == "__main__":
    sys.exit(main())
