#!/usr/bin/env python3
"""Re-judge novelty with ranked priors, one model, mass work on hy4 max.

The product seam changed: prepare_novelty now shows exact priors first and tags
each one with its level. This script asks the same question again and records
the levels, so the effect of the new order on verdicts is visible without a
cross-model combine.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from lise.kernel import SqliteKernel
from lise.llm import LlmConfig, OpenAiCompatibleClient
from lise.novelty import prepare_novelty, report_novelty

_SAME = frozenset({"increase", "decrease", "no_effect"})


def _ids(manifest: Path, limit: int) -> list[str]:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("claims", [])
    return [str(item["claim_id"]) for item in items if item.get("claim_id")][:limit]


def _judge(db: Path, claim_id: str, model: str, effort: str, timeout: float) -> dict[str, Any]:
    with SqliteKernel(db) as store:
        calls = prepare_novelty(store, claim_id, variants=1)
        call = calls[0]
        node = store.corpus().get(claim_id)
        own = str(((node.payload.get("facets") or {}) if node else {}).get("direction") or "")
        prior_nodes = store.corpus().get_many([prior.claim_id for prior in call.priors])
        by_level: dict[str, int] = {}
        exact_same: list[str] = []
        for prior in call.priors:
            other = prior_nodes.get(prior.claim_id)
            if other is None:
                continue
            direction = str((other.payload.get("facets") or {}).get("direction") or "")
            if direction == own and own in _SAME:
                by_level[prior.level] = by_level.get(prior.level, 0) + 1
                if prior.level == "exact":
                    exact_same.append(prior.claim_id)
        if not call.priors:
            return {
                "claim_id": claim_id,
                "status": "novel",
                "stability": 1.0,
                "priors": 0,
                "prior_levels": [],
                "direction": own,
                "same_direction_by_level": by_level,
                "exact_false_novel": False,
                "novel_with_broader_prior": False,
                "variants": [],
            }
        client = OpenAiCompatibleClient(
            LlmConfig(
                model=model,
                base_url=os.environ.get("LISE_LLM_BASE_URL", ""),
                api_key=os.environ.get("LISE_LLM_API_KEY", ""),
                timeout=timeout,
                reasoning_effort=effort,
            )
        )
        report = report_novelty(calls, [client.complete(call.prompt)])
    status = str(report["status"])
    return {
        "claim_id": claim_id,
        **{
            key: report[key]
            for key in ("claim", "status", "stability", "variants")
            if key in report
        },
        "priors": len(call.priors),
        "prior_levels": [prior.level for prior in call.priors],
        "direction": own,
        "same_direction_by_level": by_level,
        "exact_false_novel": status == "novel" and bool(exact_same),
        "novel_with_broader_prior": status == "novel"
        and bool(by_level.get("arm_endpoint") or by_level.get("broad"))
        and not exact_same,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--model", default="tencent/hy4-flash")
    parser.add_argument("--reasoning-effort", default="max")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--limit", type=int, default=24)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--jsonl", type=Path, help="append each finished claim here")
    args = parser.parse_args(argv)
    if not os.environ.get("LISE_LLM_API_KEY"):
        print("LISE_LLM_API_KEY is not set")
        return 2
    ids = _ids(args.manifest, args.limit)
    rows: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    lock = threading.Lock()
    if args.jsonl is not None:
        args.jsonl.write_text("", encoding="utf-8")

    def run(claim_id: str) -> None:
        try:
            row = _judge(args.db, claim_id, args.model, args.reasoning_effort, args.timeout)
            with lock:
                rows[claim_id] = row
                if args.jsonl is not None:
                    with args.jsonl.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        except (ValueError, OSError, RuntimeError) as exc:
            with lock:
                errors[claim_id] = str(exc)[:300]

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        list(pool.map(run, ids))
    ordered = [rows[cid] for cid in ids if cid in rows]
    statuses = {status: 0 for status in ("known", "contested", "novel")}
    for row in ordered:
        statuses[row["status"]] += 1
    payload = {
        "db": str(args.db),
        "manifest": str(args.manifest),
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "summary": {
            "claims": len(ids),
            "judged": len(ordered),
            "errors": len(errors),
            "statuses": statuses,
            "exact_false_novel": sum(1 for row in ordered if row["exact_false_novel"]),
            "novel_with_broader_prior": sum(
                1 for row in ordered if row["novel_with_broader_prior"]
            ),
        },
        "rows": ordered,
        "errors": errors,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(json.dumps(payload["summary"], ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
