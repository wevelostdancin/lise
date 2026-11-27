#!/usr/bin/env python3
"""Check every real golden quote against the corpus artifact and the prompt.

The synthetic set keeps its papers inline in facets.json; this set does not,
because a 40k-character publisher text belongs in an artifact, not in git. The
guard the format would otherwise give (every quote is a substring of its paper)
is done here instead, against the text the corpus actually stores and against
the prompt prefix the extractor actually saw.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lise.artifacts import FileArtifactStore, normalize_text
from lise.extractor import build_extraction_prompt
from lise.kernel import SqliteKernel
from lise.score import load_golden


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="corpus holding the eight papers")
    parser.add_argument("--artifacts", type=Path, help="defaults to <db>.artifacts")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    root = Path(__file__).parent
    cases = load_golden(root / "facets.json")
    papers = {
        item["case"]: item
        for item in json.loads((root / "papers.json").read_text("utf-8"))["papers"]
    }
    artifacts = FileArtifactStore(args.artifacts or Path(f"{args.db}.artifacts"))

    rows: list[dict[str, object]] = []
    failures = 0
    with SqliteKernel(args.db) as kernel:
        corpus = kernel.corpus()
        for case in cases:
            meta = papers.get(case.name)
            problems: list[str] = []
            verified = 0
            if meta is None:
                problems.append("no provenance row in papers.json")
            else:
                paper_id = corpus.resolve_paper({"pmcid": str(meta["pmcid"])})
                if paper_id is None:
                    problems.append(f"paper {meta['pmcid']} is not in this corpus")
                else:
                    entity = corpus.get(str(paper_id))
                    sha = entity.payload.get("artifact_sha256") if entity else None
                    if sha != meta["artifact_sha256"]:
                        problems.append(f"artifact changed: {sha} != {meta['artifact_sha256']}")
                    elif not artifacts.has(str(sha)):
                        problems.append(f"artifact {sha} is missing from the store")
                    else:
                        text = normalize_text(artifacts.get(str(sha)))
                        prompt = build_extraction_prompt(
                            kernel, str(paper_id), artifact_store=artifacts
                        )
                        for index, claim in enumerate(case.claims):
                            quote = claim.quote.strip()
                            if quote not in text:
                                problems.append(f"claims[{index}]: quote is not in the artifact")
                            elif quote not in prompt.text:
                                problems.append(
                                    f"claims[{index}]: quote is outside the prompt prefix"
                                )
                            else:
                                verified += 1
            if problems:
                failures += 1
            rows.append(
                {
                    "case": case.name,
                    "verified": verified,
                    "expected": len(case.claims),
                    "problems": problems,
                }
            )

    if args.json:
        print(
            json.dumps(
                {"cases": len(cases), "failures": failures, "rows": rows},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for row in rows:
            suffix = "" if not row["problems"] else "  " + "; ".join(row["problems"])  # type: ignore[arg-type]
            print(f"{row['case']}: {row['verified']}/{row['expected']} quotes verified{suffix}")
        print(
            f"{len(cases)} cases, {sum(int(row['verified']) for row in rows)}"
            f"/{sum(int(row['expected']) for row in rows)} quotes verified"
        )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
