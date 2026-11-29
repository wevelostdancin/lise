#!/usr/bin/env python3
"""Stability of novelty verdicts on the claims that are still open.

Per the mimo review, three variants are asked only of claims whose combined
status is novel or contested, not of every claim: known verdicts are not the
open question, and variants=3 on the whole set triples the calls for little.

The source JSON is a cross-model or single-model novelty report; claims are
picked in file order. Each claim is judged by one model on three variants
(order, reversed, swapped) and stability is the share of variants agreeing with
the majority.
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
from lise.novelty import judge_novelty


def _status(row: dict[str, Any]) -> str:
    return str(row.get("status") or (row.get("combined") or {}).get("status") or "")


def _pick(source: Path, statuses: set[str], limit: int) -> list[str]:
    data = json.loads(source.read_text(encoding="utf-8"))
    picked = [str(row["claim_id"]) for row in data.get("rows", []) if _status(row) in statuses]
    return picked[:limit]


def _judge(db: Path, claim_id: str, model: str, effort: str, timeout: float) -> dict[str, Any]:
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
        report = judge_novelty(store, claim_id, client, variants=3)
    return {
        "claim_id": claim_id,
        "claim": report.get("claim"),
        "status": report["status"],
        "stability": report["stability"],
        "variants": report.get("variants", []),
        "priors": report.get("priors", 0),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--statuses", default="novel,contested")
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--model", default="tencent/hy4-flash")
    parser.add_argument("--reasoning-effort", default="max")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--jsonl", type=Path)
    args = parser.parse_args(argv)
    if not os.environ.get("LISE_LLM_API_KEY"):
        print("LISE_LLM_API_KEY is not set")
        return 2
    statuses = {item.strip() for item in args.statuses.split(",") if item.strip()}
    ids = _pick(args.source, statuses, args.limit)
    if not ids:
        print("no claims with the requested statuses")
        return 1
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
    mean = (
        round(sum(float(row["stability"]) for row in ordered) / len(ordered), 3)
        if ordered
        else None
    )
    payload = {
        "db": str(args.db),
        "source": str(args.source),
        "model": args.model,
        "reasoning_effort": args.reasoning_effort,
        "variants": 3,
        "summary": {
            "picked": len(ids),
            "judged": len(ordered),
            "errors": len(errors),
            "mean_stability": mean,
            "unstable_below_one": sum(1 for row in ordered if float(row["stability"]) < 1.0),
            "statuses": {
                status: sum(1 for row in ordered if row["status"] == status)
                for status in ("known", "contested", "novel")
            },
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
