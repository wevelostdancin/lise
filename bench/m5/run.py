#!/usr/bin/env python3
"""Run the M5 falsification pass with a harness subagent as the model.

The environment has no provider key, so the two halves are split: `build`
writes one prompt per hypothesis (the deterministic pool of evidence plus
lexical candidates), a subagent answers each prompt with the JSON the product
parser expects, and `apply` validates the answer through the same code the CLI
uses and prints the report. Nothing is written to the corpus.

Usage:
  python bench/m5/run.py --db DB --dir DIR build
  python bench/m5/run.py --db DB --dir DIR apply [--json PATH]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lise.artifacts import FileArtifactStore
from lise.extractor import RawExtraction
from lise.falsify import prepare_falsification, record_falsification, report_falsification
from lise.kernel import SqliteKernel

MODEL = "hy4-flash (harness subagent, reasoning max)"


def _hypotheses(store: SqliteKernel) -> list[tuple[str, str]]:
    return [
        (str(node.id), str(node.payload.get("text") or ""))
        for node in store.corpus().page(kind="hypothesis", limit=1000)
    ]


def build(db: Path, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, object]] = []
    with SqliteKernel(db) as store:
        for index, (hypothesis_id, text) in enumerate(_hypotheses(store)):
            call = prepare_falsification(store, hypothesis_id)
            body = "\n\n".join(f"### {m['role']}\n{m['content']}" for m in call.prompt.messages)
            (out / f"{index}.prompt.md").write_text(body, encoding="utf-8")
            manifest.append(
                {
                    "index": index,
                    "hypothesis_id": hypothesis_id,
                    "hypothesis": text,
                    "claims": call.claims,
                }
            )
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps({"prompts": len(manifest)}, ensure_ascii=False))
    return 0


def apply(db: Path, out: Path, report_path: Path | None) -> int:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    reports: list[dict[str, object]] = []
    with SqliteKernel(db) as store:
        for item in manifest:
            call = prepare_falsification(store, str(item["hypothesis_id"]))
            answer = (out / f"{item['index']}.answer.json").read_text(encoding="utf-8")
            reports.append(report_falsification(call, RawExtraction(raw_json=answer, model=MODEL)))
    summary = {
        "hypotheses": len(reports),
        "with_counterexample": sum(bool(item["counterexamples"]) for item in reports),
        "with_limitation": sum(item["limitation"] is not None for item in reports),
        "with_either": sum(
            bool(item["counterexamples"]) or item["limitation"] is not None for item in reports
        ),
    }
    payload = {"summary": summary, "reports": reports}
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    if report_path is not None:
        report_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


def record(db: Path, out: Path, artifacts_dir: Path | None) -> int:
    """Persist every validated answer as an attempt; a second run records nothing.

    The report stays a report: no edge and no hypothesis version is written. The
    content address makes the repeat idempotent, so running this after a new
    answer adds only the answers that changed.
    """
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    artifacts = FileArtifactStore(artifacts_dir or Path(f"{db}.artifacts"))
    results: list[dict[str, object]] = []
    with SqliteKernel(db) as store:
        for item in manifest:
            call = prepare_falsification(store, str(item["hypothesis_id"]))
            answer = (out / f"{item['index']}.answer.json").read_text(encoding="utf-8")
            report = report_falsification(call, RawExtraction(raw_json=answer, model=MODEL))
            results.append(
                record_falsification(
                    store,
                    artifacts,
                    report,
                    session_id="m5-record",
                    run_id=f"m5-{item['index']}",
                )
            )
    payload = {
        "attempts": len(results),
        "new": sum(bool(item["recorded"]) for item in results),
        "results": results,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--artifacts", type=Path, help="record: artifact directory")
    parser.add_argument("action", choices=("build", "apply", "record"))
    args = parser.parse_args(argv)
    if args.action == "build":
        return build(args.db, args.dir)
    if args.action == "record":
        return record(args.db, args.dir, args.artifacts)
    return apply(args.db, args.dir, args.json)


if __name__ == "__main__":
    sys.exit(main())
