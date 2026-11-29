#!/usr/bin/env python3
"""Measure the claim verifier on known-good and deliberately corrupted pairs.

A clean run that accepts everything proves nothing. This benchmark pairs each
claim with another claim's quote from the same paper: the claim no longer follows
by construction, and a verifier that still says "follows" is blind. The clean
pairs give the false-alarm side: a verifier that rejects intact claims is useless
in the other direction.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from lise.llm import LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.claimcheck import build_claim_check_prompt, parse_claim_check
from lise.kernel import SqliteKernel


def _entry(claim: Any) -> dict[str, Any]:
    payload = claim.payload
    return {
        "id": claim.id,
        "paper_id": str(payload.get("paper_id") or ""),
        "text": str(payload.get("text") or ""),
        "quote": str(payload.get("quote") or ""),
        "citation_token": str(payload.get("citation_token") or ""),
        "facets": payload.get("facets") or {},
    }


def _judge(client: Any, claim: dict[str, Any]) -> dict[str, Any]:
    prompt = build_claim_check_prompt(claim)
    answer = parse_claim_check(client.complete(prompt).raw_json)
    return {"verdict": answer.verdict, "reason": answer.reason}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--paper", required=True)
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--model", default="tencent/hy4-flash")
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--cache", type=Path, help="LLM cache; clean pairs may already be there")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    if not os.environ.get("LISE_LLM_API_KEY"):
        print("LISE_LLM_API_KEY is not set", file=sys.stderr)
        return 2

    with SqliteKernel(args.db) as store:
        claims = [_entry(claim) for claim in store.corpus().claims_of(args.paper, limit=args.limit)]
    if len(claims) < 2:
        print("the paper needs at least two claims to corrupt", file=sys.stderr)
        return 1

    local = threading.local()

    def client_for_thread() -> OpenAiCompatibleClient:
        if not hasattr(local, "client"):
            local.client = OpenAiCompatibleClient(
                LlmConfig(
                    model=args.model,
                    base_url=os.environ.get("LISE_LLM_BASE_URL", ""),
                    api_key=os.environ.get("LISE_LLM_API_KEY", ""),
                    timeout=args.timeout,
                ),
                cache=LlmCache(args.cache) if args.cache is not None else None,
            )
        return local.client

    pairs: list[tuple[str, str, dict[str, Any]]] = []
    for index, claim in enumerate(claims):
        pairs.append(("clean", claim["id"], claim))
        swapped = dict(claim)
        swapped["quote"] = claims[(index + 1) % len(claims)]["quote"]
        pairs.append(("corrupt", claim["id"], swapped))

    results: dict[tuple[str, str], dict[str, Any]] = {}
    errors: dict[tuple[str, str], str] = {}

    def run(pair: tuple[str, str, dict[str, Any]]) -> None:
        kind, claim_id, claim = pair
        try:
            results[(kind, claim_id)] = _judge(client_for_thread(), claim)
        except (OSError, RuntimeError) as exc:
            errors[(kind, claim_id)] = str(exc)[:300]

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        list(pool.map(run, pairs))

    clean_results = [item for (kind, _cid), item in results.items() if kind == "clean"]
    corrupt_results = [item for (kind, _cid), item in results.items() if kind == "corrupt"]
    clean_follows = sum(item["verdict"] == "follows" for item in clean_results)
    corrupt_rejected = sum(item["verdict"] != "follows" for item in corrupt_results)
    report = {
        "db": str(args.db),
        "paper": args.paper,
        "model": args.model,
        "clean": {"total": len(clean_results), "follows": clean_follows},
        "corrupt": {"total": len(corrupt_results), "rejected": corrupt_rejected},
        "errors": len(errors),
        "detail": [
            {"kind": kind, "claim_id": claim_id, **results[(kind, claim_id)]}
            for kind, claim_id, _ in pairs
            if (kind, claim_id) in results
        ],
    }
    print(
        f"clean follows {clean_follows}/{len(clean_results)}  "
        f"corrupt rejected {corrupt_rejected}/{len(corrupt_results)}  errors {len(errors)}"
    )
    if args.json is not None:
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
