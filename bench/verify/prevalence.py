#!/usr/bin/env python3
"""Measure how often a stored claim does not follow from its own quote.

Step 1 of the quality plan: sample a few articles, a few claims per article,
and ask a second model whether each claim follows from the verbatim quote. The
sample is explicit: claims are spaced evenly through the paper's insertion
order, so the estimate is not the model's top findings only. A non-follows
verdict is re-asked of a second model; that is an adjudication, not truth.

Read-only: nothing is written to the corpus. Calls go through the same
lise.claimcheck seam as the "lise verify-claims" door.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from lise.claimcheck import (
    CLAIM_CHECK_PROMPT_VERSION,
    ClaimCheck,
    parse_claim_check,
    prepare_claim_check,
)
from lise.kernel import SqliteKernel
from lise.llm import LlmCache, LlmConfig, OpenAiCompatibleClient

_VERDICTS = ("follows", "overstates", "unsupported", "summary")


def _spaced(claims: list[Any], count: int) -> list[Any]:
    """Take count claims at even positions, endpoints included."""
    if count <= 0:
        return []
    if len(claims) <= count:
        return list(claims)
    if count == 1:
        return [claims[0]]
    step = (len(claims) - 1) / (count - 1)
    indexes = sorted({round(i * step) for i in range(count)})
    return [claims[index] for index in indexes]


def _client(model: str, timeout: float, effort: str, cache: LlmCache) -> OpenAiCompatibleClient:
    return OpenAiCompatibleClient(
        LlmConfig(
            model=model,
            base_url=os.environ.get("LISE_LLM_BASE_URL", ""),
            api_key=os.environ.get("LISE_LLM_API_KEY", ""),
            timeout=timeout,
            reasoning_effort=effort,
        ),
        cache=cache,
    )


def _ask(
    kernel: SqliteKernel,
    claim_id: str,
    client: OpenAiCompatibleClient,
    model: str,
) -> tuple[ClaimCheck, dict[str, Any]]:
    call = prepare_claim_check(kernel, claim_id)
    raw = client.complete(call.prompt)
    answer = parse_claim_check(raw.raw_json)
    usage = {
        "prompt_tokens": raw.prompt_tokens,
        "completion_tokens": raw.completion_tokens,
        "cached": raw.cached,
        "model": raw.model or model,
    }
    return answer, usage


def _paper_meta(kernel: SqliteKernel, paper_id: str) -> dict[str, str]:
    paper = kernel.corpus().get(paper_id)
    payload = paper.payload if paper is not None else {}
    return {
        "paper_id": paper_id,
        "pmcid": str(payload.get("pmcid") or ""),
        "title": str(payload.get("title") or ""),
        "year": str(payload.get("year") or ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--paper", action="append", default=[], help="repeatable paper id")
    parser.add_argument("--per-paper", type=int, default=7)
    parser.add_argument("--model", default="tencent/hy4-flash")
    parser.add_argument("--reasoning-effort", default="max")
    parser.add_argument("--adjudicator", default="xiaomi/mimo-v2.6-pro")
    parser.add_argument("--adjudicator-effort", default="max")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    if not args.paper:
        print("at least one --paper is required", file=sys.stderr)
        return 2
    if not os.environ.get("LISE_LLM_API_KEY"):
        print("LISE_LLM_API_KEY is not set", file=sys.stderr)
        return 2

    cache_path = args.cache or Path(f"{args.db}.llm-cache.db")
    started = time.monotonic()
    reports: list[dict[str, Any]] = []
    adjudication: list[dict[str, Any]] = []
    usage_totals = {"prompt_tokens": 0, "completion_tokens": 0, "calls": 0, "cached": 0}
    cache = LlmCache(cache_path)
    try:
        with SqliteKernel(args.db) as kernel:
            primary = _client(args.model, args.timeout, args.reasoning_effort, cache)
            adjudicator = (
                _client(args.adjudicator, args.timeout, args.adjudicator_effort, cache)
                if args.adjudicator
                else None
            )
            for paper_id in args.paper:
                meta = _paper_meta(kernel, paper_id)
                claims = _spaced(kernel.corpus().claims_of(paper_id), args.per_paper)
                rows: list[dict[str, Any]] = []
                for claim in claims:
                    answer, usage = _ask(kernel, claim.id, primary, args.model)
                    usage_totals["prompt_tokens"] += usage["prompt_tokens"]
                    usage_totals["completion_tokens"] += usage["completion_tokens"]
                    usage_totals["calls"] += 1
                    usage_totals["cached"] += int(bool(usage["cached"]))
                    row: dict[str, Any] = {
                        "claim_id": claim.id,
                        "text": str(claim.payload.get("text") or ""),
                        "quote": str(claim.payload.get("quote") or ""),
                        "verdict": answer.verdict,
                        "reason": answer.reason,
                        "usage": usage,
                    }
                    if adjudicator is not None and answer.verdict != "follows":
                        second, second_usage = _ask(kernel, claim.id, adjudicator, args.adjudicator)
                        row["adjudication"] = {
                            "model": args.adjudicator,
                            "verdict": second.verdict,
                            "reason": second.reason,
                            "usage": second_usage,
                        }
                        usage_totals["prompt_tokens"] += second_usage["prompt_tokens"]
                        usage_totals["completion_tokens"] += second_usage["completion_tokens"]
                        usage_totals["calls"] += 1
                        usage_totals["cached"] += int(bool(second_usage["cached"]))
                        adjudication.append(
                            {
                                "claim_id": claim.id,
                                "paper_id": paper_id,
                                "primary": answer.verdict,
                                "adjudicator": second.verdict,
                                "agree": answer.verdict == second.verdict,
                            }
                        )
                    rows.append(row)
                counts = {verdict: 0 for verdict in _VERDICTS}
                for row in rows:
                    counts[row["verdict"]] += 1
                reports.append({**meta, "claims": rows, "verdicts": counts})
                print(
                    f"{meta['pmcid'] or paper_id}: "
                    + ", ".join(f"{key} {value}" for key, value in counts.items())
                    + f" (n={len(rows)})"
                )
    finally:
        cache.close()

    overall = {verdict: 0 for verdict in _VERDICTS}
    for report in reports:
        for verdict, count in report["verdicts"].items():
            overall[verdict] += count
    total = sum(overall.values())
    rejected = overall["overstates"] + overall["unsupported"]
    agreed = sum(1 for item in adjudication if item["agree"])
    payload = {
        "db": str(args.db),
        "prompt_version": CLAIM_CHECK_PROMPT_VERSION,
        "models": {
            "primary": args.model,
            "primary_reasoning_effort": args.reasoning_effort,
            "adjudicator": args.adjudicator,
            "adjudicator_reasoning_effort": args.adjudicator_effort,
        },
        "sample": {"papers": args.paper, "per_paper": args.per_paper},
        "summary": {
            "claims": total,
            "verdicts": overall,
            "rejected": rejected,
            "rejected_share": round(rejected / total, 3) if total else None,
            "adjudicated": len(adjudication),
            "adjudicator_agree": agreed,
            "adjudicator_agree_share": round(agreed / len(adjudication), 3)
            if adjudication
            else None,
        },
        "usage": {
            **usage_totals,
            "elapsed_seconds": round(time.monotonic() - started, 1),
        },
        "papers": reports,
        "adjudication": adjudication,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json is not None:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(
        f"overall: {total} claims, rejected {rejected} "
        f"({payload['summary']['rejected_share']}), adjudicator agreement "
        f"{payload['summary']['adjudicator_agree_share']}"
    )
    print(json.dumps(payload["usage"], ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
