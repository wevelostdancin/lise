#!/usr/bin/env python3
"""Judge the same claims with several models and combine the verdicts.

Human annotation is cancelled, so novelty is not measured against a person: each
model is asked independently, and combine_novelty reports agreement, a
corroborated prior or "unstable". A lone "known" is not knowledge; a split is not
a fact. This script only reads the corpus and calls models; nothing is written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel
from lise.llm import LlmConfig, OpenAiCompatibleClient
from lise.models import ValidationError
from lise.novelty import combine_novelty, judge_novelty, prepare_novelty


def _claims(manifest: Path, limit: int) -> list[str]:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("claims", [])
    ids = [str(item["claim_id"]) for item in items if item.get("claim_id")]
    return ids[:limit]


def _judge(db: Path, claim_id: str, model: str, timeout: float, effort: str) -> dict[str, Any]:
    with SqliteKernel(db) as store:
        client = OpenAiCompatibleClient(
            LlmConfig(
                model=model,
                base_url=os.environ.get("LISE_LLM_BASE_URL", ""),
                api_key=os.environ.get("LISE_LLM_API_KEY", ""),
                timeout=timeout,
                reasoning_effort=effort,
            )
        )
        report = judge_novelty(store, claim_id, client, variants=1)
    variant = report["variants"][0] if report["variants"] else {}
    return {
        "model": model,
        "status": report["status"],
        "prior": list(variant.get("prior") or []),
        "justification": str(variant.get("justification") or ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument(
        "--manifest", type=Path, default=Path(__file__).resolve().parent / "judge/manifest.json"
    )
    parser.add_argument(
        "--model",
        action="append",
        default=[],
        help="repeatable; at least two are needed to combine",
    )
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--reasoning-effort", default="max")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    models = args.model or ["tencent/hy4-flash", "xiaomi/mimo-v2.6-pro"]
    if len(models) < 2:
        print("cross-model novelty needs at least two --model values", file=sys.stderr)
        return 2
    if not os.environ.get("LISE_LLM_API_KEY"):
        print("LISE_LLM_API_KEY is not set", file=sys.stderr)
        return 2

    with SqliteKernel(args.db) as store:
        candidates = [
            claim_id
            for claim_id in _claims(args.manifest, args.limit * 4)
            if _has_priors(store, claim_id)
        ]
    claims = candidates[: args.limit]
    if not claims:
        print("no claims with prior art in this corpus", file=sys.stderr)
        return 1

    tasks = [(claim_id, model) for claim_id in claims for model in models]
    results: dict[tuple[str, str], dict[str, Any]] = {}
    errors: dict[tuple[str, str], str] = {}

    def run(task: tuple[str, str]) -> None:
        claim_id, model = task
        try:
            results[task] = _judge(args.db, claim_id, model, args.timeout, args.reasoning_effort)
        except (ValidationError, OSError, RuntimeError) as exc:
            errors[task] = str(exc)[:300]

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        list(pool.map(run, tasks))

    rows: list[dict[str, Any]] = []
    for claim_id in claims:
        verdicts = [results[(claim_id, model)] for model in models if (claim_id, model) in results]
        row: dict[str, Any] = {
            "claim_id": claim_id,
            "models": verdicts,
            "errors": {
                model: errors[(claim_id, model)] for model in models if (claim_id, model) in errors
            },
        }
        if len(verdicts) == len(models):
            row["combined"] = combine_novelty(verdicts)
        else:
            row["combined"] = {"status": "incomplete", "agreement": None}
        rows.append(row)

    usable = [row for row in rows if row["combined"]["status"] != "incomplete"]
    for row in rows:
        own, same, by_level = _same_direction_priors(args.db, row["claim_id"])
        row["claim_direction"] = own
        row["priors_with_same_direction"] = same
        row["same_direction_by_level"] = by_level
        row["false_novel"] = row["combined"]["status"] == "novel" and bool(same)
        row["novel_with_broader_prior"] = (
            row["combined"]["status"] == "novel"
            and bool(by_level.get("arm_endpoint") or by_level.get("broad"))
            and not row["false_novel"]
        )
    summary = {
        "claims": len(rows),
        "combined": len(usable),
        "statuses": {
            status: sum(1 for row in usable if row["combined"]["status"] == status)
            for status in ("known", "contested", "novel", "unstable")
        },
        "false_novel": sum(1 for row in rows if row.get("false_novel")),
        "novel_with_broader_prior": sum(1 for row in rows if row.get("novel_with_broader_prior")),
        "false_novel_denominator": sum(1 for row in usable if row["combined"]["status"] == "novel"),
        "false_novel_rate": round(
            sum(1 for row in rows if row.get("false_novel"))
            / max(1, sum(1 for row in usable if row["combined"]["status"] == "novel")),
            3,
        ),
        "mean_agreement": round(
            sum(float(row["combined"]["agreement"]) for row in usable) / len(usable), 3
        )
        if usable
        else None,
        "errors": len(errors),
    }
    report = {
        "db": str(args.db),
        "models": models,
        "note": "combined novelty is corroboration, not truth",
        "summary": summary,
        "rows": rows,
    }

    print(
        f"{'claim':<34}"
        + "".join(f"{model.split('/')[-1][:10]:>12}" for model in models)
        + f"{'combined':>12}{'agree':>7}"
    )
    for row in rows:
        cells = "".join(f"{item['status']:>12}" for item in row["models"])
        combined = row["combined"]["status"]
        agree = (
            "" if row["combined"]["agreement"] is None else f"{row['combined']['agreement']:.2f}"
        )
        print(f"{row['claim_id']:<34}{cells}{combined:>12}{agree:>7}")
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    if args.json is not None:
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return 0 if not errors else 1


def _same_direction_priors(db: Path, claim_id: str) -> tuple[str, list[str], dict[str, int]]:
    """The claim's direction, exact same-direction priors, and counts by level.

    A "novel" verdict is a false-novel only when an earlier claim at the exact
    combination-and-endpoint level already reports the same direction. A prior
    that matches only the arm or the broad class is reported separately: it is
    context broader than the claim, not the same finding.
    """
    with SqliteKernel(db) as store:
        call = prepare_novelty(store, claim_id, variants=1)[0]
        node = store.corpus().get(claim_id)
        own = str(((node.payload.get("facets") or {}) if node else {}).get("direction") or "")
        if own not in {"increase", "decrease", "no_effect"}:
            return own, [], {}
        ids = [prior.claim_id for prior in call.priors]
        nodes = store.corpus().get_many(ids)
        by_level: dict[str, int] = {}
        exact_same: list[str] = []
        for prior in call.priors:
            if prior.claim_id not in nodes:
                continue
            direction = str(
                (nodes[prior.claim_id].payload.get("facets") or {}).get("direction") or ""
            )
            if direction != own:
                continue
            by_level[prior.level] = by_level.get(prior.level, 0) + 1
            if prior.level == "exact":
                exact_same.append(prior.claim_id)
        return own, exact_same, by_level


def _has_priors(store: SqliteKernel, claim_id: str) -> bool:
    try:
        return bool(prepare_novelty(store, claim_id, variants=1)[0].priors)
    except ValidationError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
