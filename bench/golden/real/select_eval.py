"""Measure the selection gate: does a question pick the labelled claim?

For each question in questions.json the script sends one paper's extracted
claims (from a saved run) and asks the model which of them answer the question.
A question counts as answered when a selected claim's quote matches the labelled
quote under the scorer's own overlap rule — the same rule the product reports.

Usage:
  python bench/golden/real/select_eval.py --run bench/golden/real/runs/<run> \
      --model deepseek/deepseek-v4.1-flash-1017 --out bench/results-select.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from lise.llm import LlmCache, LlmConfig, OpenAiCompatibleClient
from lise.score import _quotes_match, load_golden
from lise.select import PROMPT_VERSION, build_selection_prompt, parse_selection

GOLDEN = Path(__file__).with_name("facets.json")
QUESTIONS = Path(__file__).with_name("questions.json")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--model", default="deepseek/deepseek-v4.1-flash-1017")
    parser.add_argument("--base-url", default="https://polza.ai/api/v1/")
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    key = os.environ.get("LISE_LLM_API_KEY", "")
    if not key:
        print("select_eval: LISE_LLM_API_KEY is empty", file=sys.stderr)
        return 2
    case_claims = {}
    for case in load_golden(GOLDEN):
        batch = json.loads((args.run / f"{case.name}.json").read_text())
        case_claims[case.name] = (case, batch["claims"])
    questions = json.loads(QUESTIONS.read_text())["questions"]

    cache_path = args.cache or args.run.parent / "select-cache.db"
    cache = LlmCache(cache_path)
    config = LlmConfig(
        model=args.model,
        base_url=args.base_url,
        api_key=key,
        temperature=0.0,
        timeout=args.timeout,
    )
    client = OpenAiCompatibleClient(config, cache=cache)
    rows = []
    try:
        for entry in questions:
            case, produced = case_claims[entry["paper"]]
            claims = [
                {
                    "id": str(claim.get("citation_token") or f"#{index}"),
                    "text": claim.get("text", ""),
                    "quote": claim.get("quote", ""),
                    "facets": claim.get("facets") or {},
                }
                for index, claim in enumerate(produced)
            ]
            expected = case.claims[entry["claim"]]
            prompt = build_selection_prompt(entry["paper"], entry["question"], claims)
            raw = client.complete(prompt)
            selected = parse_selection(raw.raw_json, claims)
            by_id = {item["id"]: item for item in claims}
            hit = any(
                _quotes_match(
                    expected.quote.strip(), by_id[item.claim_id]["quote"].strip(), "overlap"
                )
                for item in selected
            )
            rows.append(
                {
                    "paper": entry["paper"],
                    "claim": entry["claim"],
                    "question": entry["question"],
                    "selected": [
                        {
                            "id": item.claim_id,
                            "relation": item.relation,
                            "justification": item.justification,
                        }
                        for item in selected
                    ],
                    "hit": hit,
                    "prompt_tokens": raw.prompt_tokens,
                    "completion_tokens": raw.completion_tokens,
                    "cached": raw.cached,
                }
            )
            print(
                f"{entry['paper']}[{entry['claim']}] "
                f"{'hit ' if hit else 'MISS'} selected={len(selected)}"
            )
    finally:
        cache.close()

    hits = sum(row["hit"] for row in rows)
    selected_total = sum(len(row["selected"]) for row in rows)
    report = {
        "date": "2026-11-29",
        "run": str(args.run),
        "model": args.model,
        "prompt_version": PROMPT_VERSION,
        "questions": len(rows),
        "answered": hits,
        "recall": round(hits / len(rows), 4) if rows else 0.0,
        "selected_total": selected_total,
        "selected_mean": round(selected_total / len(rows), 2) if rows else 0.0,
        "prompt_tokens": sum(row["prompt_tokens"] for row in rows),
        "completion_tokens": sum(row["completion_tokens"] for row in rows),
        "rows": rows,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(
        f"recall {hits}/{len(rows)} = {report['recall']}, "
        f"selected mean {report['selected_mean']}, "
        f"tokens {report['prompt_tokens']}/{report['completion_tokens']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
