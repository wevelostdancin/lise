#!/usr/bin/env python3
"""Batch-check exactly the claims of a recorded per-claim sample.

A full twenty-claim batch at reasoning max can outlive the provider's latency,
so the agreement measurement uses the same seven claims per article as the
per-claim run: one call, the same pairs, a like-for-like comparison. Read-only.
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
    CLAIM_CHECK_BATCH_PROMPT_VERSION,
    VERDICTS,
    build_claim_batch_prompt,
    parse_claim_batch,
)
from lise.kernel import SqliteKernel
from lise.llm import LlmCache, LlmConfig, OpenAiCompatibleClient


def _entry(kernel: SqliteKernel, claim_id: str) -> dict[str, Any]:
    claim = kernel.corpus().get(claim_id)
    if claim is None:
        raise SystemExit(f"claim {claim_id} is not in the corpus")
    payload = claim.payload
    return {
        "id": claim.id,
        "paper_id": str(payload.get("paper_id") or ""),
        "text": str(payload.get("text") or ""),
        "quote": str(payload.get("quote") or ""),
        "citation_token": str(payload.get("citation_token") or ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--single", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--model", default="tencent/hy4-flash")
    parser.add_argument("--reasoning-effort", default="max")
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--cache", type=Path)
    args = parser.parse_args(argv)

    if not os.environ.get("LISE_LLM_API_KEY"):
        print("LISE_LLM_API_KEY is not set", file=sys.stderr)
        return 2
    sample = json.loads(args.single.read_text(encoding="utf-8"))
    args.dir.mkdir(parents=True, exist_ok=True)
    cache = LlmCache(args.cache or Path(f"{args.db}.llm-cache.db"))
    started = time.monotonic()
    try:
        client = OpenAiCompatibleClient(
            LlmConfig(
                model=args.model,
                base_url=os.environ.get("LISE_LLM_BASE_URL", ""),
                api_key=os.environ.get("LISE_LLM_API_KEY", ""),
                timeout=args.timeout,
                reasoning_effort=args.reasoning_effort,
            ),
            cache=cache,
        )
        with SqliteKernel(args.db) as kernel:
            for paper in sample["papers"]:
                out_path = args.dir / f"{paper['paper_id']}.json"
                if out_path.exists() and out_path.stat().st_size > 0:
                    print(f"{paper['pmcid']}: already done, skipped")
                    continue
                entries = [_entry(kernel, str(claim["claim_id"])) for claim in paper["claims"]]
                prompt = build_claim_batch_prompt(entries)
                raw = client.complete(prompt)
                answers = parse_claim_batch(raw.raw_json, len(entries))
                verdicts = {verdict: 0 for verdict in VERDICTS}
                results = []
                for entry, answer in zip(entries, answers, strict=True):
                    verdicts[answer.verdict] += 1
                    results.append(
                        {
                            "claim_id": entry["id"],
                            "paper_id": entry["paper_id"],
                            "citation_token": entry["citation_token"],
                            "verdict": answer.verdict,
                            "reason": answer.reason,
                        }
                    )
                payload = {
                    "paper_id": paper["paper_id"],
                    "mode": "batch",
                    "model": args.model,
                    "prompt_version": CLAIM_CHECK_BATCH_PROMPT_VERSION,
                    "claims": len(results),
                    "verdicts": verdicts,
                    "rejected": verdicts["overstates"] + verdicts["unsupported"],
                    "results": results,
                    "usage": {
                        "prompt_tokens": raw.prompt_tokens,
                        "completion_tokens": raw.completion_tokens,
                        "cached": raw.cached,
                    },
                }
                out_path.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                print(
                    f"{paper['pmcid']}: "
                    + ", ".join(f"{key} {value}" for key, value in verdicts.items())
                    + f" (n={len(results)})"
                )
    finally:
        cache.close()
    print(json.dumps({"elapsed_seconds": round(time.monotonic() - started, 1)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
