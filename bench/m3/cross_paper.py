#!/usr/bin/env python3
"""Apply one cross-paper extraction: verified claims, then judged evidence edges.

The corpus must already hold the paper (lise ingest) and its artifact. Quotes
are located by lise in the stored text, never by the extractor, and the batch is
verified against the artifact like any other extraction. Evidence is matched to
claims by text and written with the run id that produced it.

Usage:
  python bench/m3/cross_paper.py --db DB --pmcid PMC7619560 \
      --claims bench/m3/cross-paper/claims-breast.json \
      --judged bench/m3/cross-paper/judged-breast.json \
      --hypothesis "Does a ketogenic diet slow tumour growth in mice?" \
      --run m3-select-breast
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from lise import service
from lise.artifacts import FileArtifactStore, normalize_text
from lise.extract import apply_extract_batch, parse_extract_batch
from lise.kernel import SqliteKernel

MODEL = "deepseek-v4.1-flash-1017"
PROMPT = "subagent-extract-2026-11-29"


def _locate(text: str, quote: str) -> tuple[int, int] | None:
    start = text.find(quote)
    if start >= 0:
        return start, start + len(quote)
    folded = " ".join(unicodedata.normalize("NFKC", quote).split())
    start = text.find(folded)
    return (start, start + len(folded)) if start >= 0 else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--pmcid", required=True)
    parser.add_argument("--claims", type=Path, required=True)
    parser.add_argument("--judged", type=Path, required=True)
    parser.add_argument("--hypothesis", required=True)
    parser.add_argument("--run", required=True)
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as kernel:
        corpus = kernel.corpus()
        paper_id = corpus.resolve_paper({"pmcid": args.pmcid})
        if paper_id is None:
            raise SystemExit(f"paper {args.pmcid} is not in this corpus")
        entity = corpus.get(paper_id)
        if entity is None:
            raise SystemExit(f"paper {args.pmcid} vanished")
        store = FileArtifactStore(Path(f"{args.db}.artifacts"))
        sha = str(entity.payload.get("artifact_sha256") or "")
        text = normalize_text(store.get(sha))

        raw = json.loads(args.claims.read_text("utf-8"))["claims"]
        bodies: list[dict[str, Any]] = []
        dropped: list[str] = []
        for item in raw:
            span = _locate(text, str(item.get("quote") or ""))
            if span is None:
                dropped.append(str(item.get("quote") or "")[:60])
                continue
            bodies.append(
                {
                    "text": item["text"],
                    "paper_id": paper_id,
                    "locator": item.get("locator") or "section:Results",
                    "quote": text[span[0] : span[1]],
                    "quote_offsets": [span[0], span[1]],
                    "facets": item.get("facets") or {},
                }
            )
        batch = parse_extract_batch(
            {
                "version": 1,
                "session_id": "m3",
                "run_id": args.run,
                "lineage": {
                    "agent": "agent",
                    "model": MODEL,
                    "tool": "dsh-subagent",
                    "prompt_version": PROMPT,
                },
                "claims": bodies,
                "entities": [],
                "mentions": [],
            }
        )
        report = apply_extract_batch(kernel, batch, artifact_store=store)

        hypothesis_id = next(
            (
                node.id
                for node in corpus.page(kind="hypothesis", limit=500)
                if str(node.payload.get("text") or "").strip() == args.hypothesis.strip()
            ),
            None,
        )
        if hypothesis_id is None:
            raise SystemExit("hypothesis not found in this corpus")

        by_text = {
            str(node.payload.get("text") or "").strip(): node.id
            for node in corpus.claims_of(paper_id)
        }
        judged = json.loads(args.judged.read_text("utf-8"))["selections"]
        evidence = 0
        for item in judged:
            claim_id = by_text.get(str(item["text"]).strip())
            if claim_id is None:
                raise SystemExit(f"claim not found: {str(item['text'])[:60]}")
            service.add_evidence(
                kernel,
                hypothesis_id,
                claim_id,
                relation=item["relation"],
                justification=item["justification"],
                session_id="m3",
                run_id=args.run,
            )
            evidence += 1
        kernel.add_run(
            args.run,
            model=MODEL,
            prompt_version=PROMPT,
            payload={
                "kind": "extraction+selection",
                "paper_id": paper_id,
                "hypothesis_id": hypothesis_id,
                "tool": "dsh-subagent",
            },
        )
        print(
            json.dumps(
                {"claims": list(report.claims), "dropped": dropped, "evidence": evidence},
                ensure_ascii=False,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
