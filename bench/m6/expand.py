#!/usr/bin/env python3
"""Expand the corpus in four split steps, because the environment has no provider key.

  build        write one extraction prompt per newly ingested paper
  apply        compile each answer through the product seam and write the claims
  select-build write one selection prompt per paper for one hypothesis
  select-apply parse the answers and write the evidence edges

Usage:
  python bench/m6/expand.py --db DB --dir DIR build
  python bench/m6/expand.py --db DB --dir DIR apply
  python bench/m6/expand.py --db DB --dir DIR select-build --hypothesis H
  python bench/m6/expand.py --db DB --dir DIR select-apply --hypothesis H
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore
from lise.extract import apply_extract_batch
from lise.extractor import RawExtraction, build_extraction_prompt, compile_extract_batch
from lise.kernel import SqliteKernel
from lise.select import apply_selection, build_selection_prompt, parse_selection

MODEL = "hy4-flash (harness subagent, reasoning max)"


def _store(db: Path) -> FileArtifactStore:
    return FileArtifactStore(Path(f"{db}.artifacts"))


def _papers(kernel: SqliteKernel, pmcids: list[str] | None) -> list[tuple[str, dict[str, Any]]]:
    rows = [
        (str(node.id), node.payload) for node in kernel.corpus().page(kind="paper", limit=10000)
    ]
    if pmcids:
        wanted = {value.upper() for value in pmcids}
        rows = [(pid, p) for pid, p in rows if str(p.get("pmcid") or "").upper() in wanted]
    return rows


def _claims(kernel: SqliteKernel, paper_id: str) -> list[dict[str, Any]]:
    return [
        {
            "id": entity.id,
            "text": entity.payload.get("text", ""),
            "quote": entity.payload.get("quote", ""),
            "facets": entity.payload.get("facets") or {},
        }
        for entity in kernel.corpus().claims_of(paper_id)
    ]


def build(db: Path, out: Path, pmcids: list[str] | None) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        for paper_id, payload in _papers(kernel, pmcids):
            prompt = build_extraction_prompt(kernel, paper_id, artifact_store=_store(db))
            body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in prompt.messages)
            pmcid = str(payload.get("pmcid"))
            (out / f"{pmcid}.prompt.md").write_text(body, encoding="utf-8")
            manifest.append(
                {
                    "pmcid": pmcid,
                    "paper_id": paper_id,
                    "title": str(payload.get("title") or ""),
                    "published_at": str(payload.get("published_at") or ""),
                    "prompt_version": prompt.prompt_version,
                    "truncated": prompt.truncated,
                }
            )
    (out / "extract-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps({"prompts": len(manifest)}))
    return 0


def apply(db: Path, out: Path) -> int:
    manifest = json.loads((out / "extract-manifest.json").read_text(encoding="utf-8"))
    report: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        for item in manifest:
            pmcid = str(item["pmcid"])
            prompt = build_extraction_prompt(
                kernel, str(item["paper_id"]), artifact_store=_store(db)
            )
            answer = (out / f"{pmcid}.answer.json").read_text(encoding="utf-8")
            batch = compile_extract_batch(
                prompt,
                RawExtraction(raw_json=answer, model=MODEL),
                session_id="expand",
                run_id=f"expand-{pmcid}",
            )
            written = apply_extract_batch(kernel, batch, artifact_store=_store(db))
            report.append(
                {
                    "pmcid": pmcid,
                    "claims": len(written.claims),
                    "rejected": [
                        {"index": r.index, "reason": r.reason[:120]} for r in batch.rejected
                    ],
                }
            )
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


def select_build(db: Path, out: Path, hypothesis: str, pmcids: list[str] | None) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        node = kernel.corpus().get(hypothesis)
        if node is None or node.kind != "hypothesis":
            raise SystemExit("unknown hypothesis")
        question = str(node.payload.get("text") or "")
        for paper_id, payload in _papers(kernel, pmcids):
            claims = _claims(kernel, paper_id)
            if not claims:
                continue
            prompt = build_selection_prompt(paper_id, question, claims)
            pmcid = str(payload.get("pmcid"))
            body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in prompt.messages)
            (out / f"{pmcid}.select.prompt.md").write_text(body, encoding="utf-8")
            manifest.append({"pmcid": pmcid, "paper_id": paper_id, "claims": len(claims)})
    (out / "select-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps({"prompts": len(manifest)}))
    return 0


def select_apply(db: Path, out: Path, hypothesis: str) -> int:
    manifest = json.loads((out / "select-manifest.json").read_text(encoding="utf-8"))
    with SqliteKernel(db) as kernel:
        node = kernel.corpus().get(hypothesis)
        if node is None or node.kind != "hypothesis":
            raise SystemExit("unknown hypothesis")
        question = str(node.payload.get("text") or "")
        written_total = 0
        summary: list[dict[str, Any]] = []
        for item in manifest:
            paper_id = str(item["paper_id"])
            pmcid = str(item["pmcid"])
            claims = _claims(kernel, paper_id)
            answer = (out / f"{pmcid}.select.answer.json").read_text(encoding="utf-8")
            # parse_selection resolves the shown index back to the claim id.
            prompt_claims = claims
            selections = parse_selection(answer, prompt_claims)
            written = apply_selection(
                kernel,
                hypothesis,
                selections,
                session_id="expand",
                run_id=f"select-{pmcid}",
            )
            written_total += len(written)
            summary.append(
                {
                    "pmcid": pmcid,
                    "selected": len(selections),
                    "relations": sorted({s.relation for s in selections}),
                    "question": question[:40],
                }
            )
    print(json.dumps({"written": written_total, "papers": summary}, ensure_ascii=False, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--pmcid", action="append", default=None)
    parser.add_argument("--hypothesis")
    parser.add_argument("action", choices=("build", "apply", "select-build", "select-apply"))
    args = parser.parse_args(argv)
    if args.action == "build":
        return build(args.db, args.dir, args.pmcid)
    if args.action == "apply":
        return apply(args.db, args.dir)
    if args.action == "select-build":
        if not args.hypothesis:
            raise SystemExit("select-build needs --hypothesis")
        return select_build(args.db, args.dir, args.hypothesis, args.pmcid)
    if not args.hypothesis:
        raise SystemExit("select-apply needs --hypothesis")
    return select_apply(args.db, args.dir, args.hypothesis)


if __name__ == "__main__":
    sys.exit(main())
