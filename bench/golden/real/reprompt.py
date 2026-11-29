#!/usr/bin/env python3
"""Re-measure the golden set with the current extraction prompt.

The prompt changed twice since the published b20 numbers: five facets became
required and a facet value must name the system rather than its class. The golden
run is split like the M5 one, because the environment has no provider key:
`build` writes one prompt per golden paper, a harness subagent answers it, and
`apply` compiles the answer through the product seam (which now refuses a claim
without the five facets) and scores it with `lise.eval.arena`.

Usage:
  python bench/golden/real/reprompt.py --db DB --dir DIR build
  python bench/golden/real/reprompt.py --db DB --dir DIR apply --json OUT
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore
from lise.eval import arena
from lise.extractor import RawExtraction, build_extraction_prompt, compile_extract_batch
from lise.kernel import SqliteKernel
from lise.score import load_golden

MODEL = "hy4-flash (harness subagent, reasoning max)"
GOLDEN = Path(__file__).parent / "facets.json"


def _paper(kernel: SqliteKernel, case_name: str) -> str:
    pmcid = case_name.upper()
    paper_id = kernel.corpus().resolve_paper({"pmcid": pmcid})
    if paper_id is None:
        raise SystemExit(f"paper {pmcid} is not in this corpus")
    return str(paper_id)


def _prompt(kernel: SqliteKernel, store: FileArtifactStore, case_name: str):
    return build_extraction_prompt(kernel, _paper(kernel, case_name), artifact_store=store)


def build(db: Path, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        store = FileArtifactStore(Path(f"{db}.artifacts"))
        for case in load_golden(GOLDEN):
            prompt = _prompt(kernel, store, case.name)
            body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in prompt.messages)
            (out / f"{case.name}.prompt.md").write_text(body, encoding="utf-8")
            manifest.append(
                {
                    "name": case.name,
                    "paper_id": prompt.paper_id,
                    "prompt_version": prompt.prompt_version,
                    "truncated": prompt.truncated,
                    "text_chars": len(prompt.text),
                    "expected_claims": len(case.claims),
                }
            )
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps({"prompts": len(manifest), "truncated": sum(m["truncated"] for m in manifest)})
    )
    return 0


def apply(db: Path, out: Path, report_path: Path | None) -> int:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    produced: dict[str, list[dict[str, Any]]] = {}
    rejected: dict[str, int] = {}
    versions: set[str] = set()
    with SqliteKernel(db) as kernel:
        store = FileArtifactStore(Path(f"{db}.artifacts"))
        for item in manifest:
            prompt = _prompt(kernel, store, str(item["name"]))
            versions.add(prompt.prompt_version)
            answer = (out / f"{item['name']}.answer.json").read_text(encoding="utf-8")
            batch = compile_extract_batch(
                prompt,
                RawExtraction(raw_json=answer, model=MODEL),
                session_id="reprompt",
                run_id=str(item["name"]),
            )
            produced[str(item["name"])] = [dict(claim) for claim in batch.claims]
            rejected[str(item["name"])] = len(batch.rejected)
    cases = load_golden(GOLDEN)
    report = arena(
        cases,
        {"reprompt": produced},
        include_extra=False,
        match_quotes="contains",
    )
    run = report["runs"]["reprompt"]
    claims = run["claims"]
    summary = {
        "prompt_versions": sorted(versions),
        "model": MODEL,
        "claims": claims,
        "rejected_by_the_gate": rejected,
        "rejected_total": sum(rejected.values()),
        "per_case": run["case_claims"],
        "facets": run["facets"],
        "token_f1": run["token_f1"],
        "micro": run["micro"],
    }
    text = json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True)
    if report_path is not None:
        report_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    parser.add_argument("action", choices=("build", "apply"))
    args = parser.parse_args(argv)
    if args.action == "build":
        return build(args.db, args.dir)
    return apply(args.db, args.dir, args.json)


if __name__ == "__main__":
    sys.exit(main())
