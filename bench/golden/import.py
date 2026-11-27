#!/usr/bin/env python3
"""Import the golden set as local papers and verify every labelled quote.

This is a regression check of the local import path: every case becomes a
local-only paper with a real artifact, and every golden quote is looked up in
the text the corpus actually stores.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from lise.artifacts import FileArtifactStore, check_quote, normalize_text
from lise.ingest.pipeline import Ingestor, LocalText
from lise.kernel import SqliteKernel
from lise.score import load_golden


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    cases = load_golden(Path(__file__).with_name("facets.json"))
    artifacts = FileArtifactStore(args.artifacts or Path(f"{args.db}.artifacts"))
    rows: list[dict[str, object]] = []
    verified_total = 0
    expected_total = 0
    failures = 0
    with SqliteKernel(args.db) as kernel:
        ingestor = Ingestor(kernel, artifacts, client=None)
        for case in cases:
            report = ingestor.ingest_local(
                [
                    LocalText(
                        identifier=f"local:{case.name}",
                        text=case.paper,
                        title=case.name,
                        authors=("Gemini 4 Argon",),
                        year=2024,
                    )
                ],
                session_id=args.session,
            )
            item = report.items[0]
            problems: list[str] = []
            verified = 0
            status = item.status
            if item.paper_id is None or status not in ("attached", "known"):
                problems.append(f"import refused: {item.problem or status}")
            else:
                entity = kernel.corpus().get(item.paper_id)
                digest = entity.payload.get("artifact_sha256") if entity else None
                if not isinstance(digest, str) or not artifacts.has(digest):
                    problems.append("the paper has no stored artifact")
                else:
                    stored = normalize_text(artifacts.get(digest))
                    start = -1
                    for claim in case.claims:
                        start = stored.find(claim.quote)
                        problem = (
                            "quote is not a substring of the stored artifact"
                            if start < 0
                            else check_quote(stored, (start, start + len(claim.quote)), claim.quote)
                        )
                        if problem is None:
                            verified += 1
                        else:
                            problems.append(f"{claim.quote[:60]!r}: {problem}")
            if problems:
                failures += 1
            verified_total += verified
            expected_total += len(case.claims)
            rows.append(
                {
                    "case": case.name,
                    "status": status,
                    "verified": verified,
                    "expected": len(case.claims),
                    "problems": problems,
                }
            )
    if args.json:
        print(
            json.dumps(
                {
                    "cases": len(cases),
                    "verified": verified_total,
                    "expected": expected_total,
                    "failures": failures,
                    "rows": rows,
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for row in rows:
            suffix = "" if not row["problems"] else f"  {'; '.join(row['problems'])}"
            print(
                f"{row['case']}: {row['status']}, {row['verified']}/{row['expected']}"
                f" quotes verified{suffix}"
            )
        print(f"{len(cases)} cases, {verified_total}/{expected_total} quotes verified")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
