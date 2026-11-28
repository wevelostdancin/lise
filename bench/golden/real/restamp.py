#!/usr/bin/env python3
"""Re-stamp the real golden set against a corpus built by the current code.

papers.json records the digest and length of the canonical text each case was
labelled on, and facets.json records the quotes verbatim. The JATS parser and
the excerpt budget change what the canonical text is, so a set stamped by an
older parser fails verify.py for a reason that is not a lost quote. This script
writes the current digests and lengths back, and canonicalises a quote the same
way the parser canonicalises an article: a thin space a publisher used is a
plain space here.

It refuses to write while any quote is still missing from its artifact, so the
set can be re-stamped but never quietly trimmed.

    uv run python bench/golden/real/restamp.py --db /tmp/real.db --write
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lise.artifacts import FileArtifactStore, normalize_text
from lise.extractor import PROMPT_VERSION, build_extraction_prompt
from lise.kernel import SqliteKernel

#: Characters the JATS parser collapses into a plain space, so a quote copied
#: from the raw article and the text in the corpus agree character for character.
_CANONICAL_SPACES = tuple(chr(code) for code in (0x00A0, 0x2007, 0x2009, 0x202F))


def canonical_quote(quote: str) -> str:
    """The quote as the parser would have left it."""
    for space in _CANONICAL_SPACES:
        quote = quote.replace(space, " ")
    return quote


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="corpus holding the golden papers")
    parser.add_argument("--artifacts", type=Path, help="defaults to <db>.artifacts")
    parser.add_argument("--write", action="store_true", help="rewrite papers.json and facets.json")
    args = parser.parse_args(argv)

    root = Path(__file__).parent
    golden = json.loads((root / "facets.json").read_text("utf-8"))
    papers_doc = json.loads((root / "papers.json").read_text("utf-8"))
    papers = {item["case"]: item for item in papers_doc["papers"]}
    artifacts = FileArtifactStore(args.artifacts or Path(f"{args.db}.artifacts"))

    missing = 0
    changed_quotes = 0
    with SqliteKernel(args.db) as kernel:
        # The raw JSON, not load_golden: the golden records are frozen, and the
        # point of this script is to rewrite them.
        for case in golden["cases"]:
            name = str(case["name"])
            claims = case["claims"]
            meta = papers[name]
            paper_id = kernel.corpus().resolve_paper({"pmcid": str(meta["pmcid"])})
            if paper_id is None:
                print(f"{name}: paper {meta['pmcid']} is not in this corpus")
                missing += 1
                continue
            entity = kernel.corpus().get(str(paper_id))
            sha = str(entity.payload.get("artifact_sha256") or "") if entity else ""
            if not sha or not artifacts.has(sha):
                print(f"{name}: no artifact in the store")
                missing += 1
                continue
            text = normalize_text(artifacts.get(sha))
            prompt = build_extraction_prompt(kernel, str(paper_id), artifact_store=artifacts)
            problems: list[str] = []
            for index, claim in enumerate(claims):
                quote = canonical_quote(str(claim["quote"]).strip())
                if quote != claim["quote"]:
                    claim["quote"] = quote
                    changed_quotes += 1
                if quote not in text:
                    problems.append(f"claims[{index}]: quote is not in the artifact")
                elif quote not in prompt.text:
                    problems.append(f"claims[{index}]: quote is outside the prompt prefix")
            meta["artifact_sha256"] = sha
            meta["text_chars"] = len(text)
            meta["prompt_chars"] = len(prompt.text)
            meta["prompt_truncated"] = prompt.truncated
            suffix = "" if not problems else "  " + "; ".join(problems)
            print(
                f"{name}: {len(claims) - len(problems)}/{len(claims)} quotes verified"
                f"  text_chars={len(text)} prompt_chars={len(prompt.text)}{suffix}"
            )
            missing += len(problems)

    if missing:
        print(f"{missing} problem(s): nothing written")
        return 1
    if args.write:
        papers_doc["prompt_version"] = PROMPT_VERSION
        papers_doc["restamped_at"] = "2026-11-28"
        (root / "papers.json").write_text(
            json.dumps(papers_doc, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        (root / "facets.json").write_text(
            json.dumps(golden, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        print(f"written: papers.json, facets.json ({changed_quotes} quote(s) canonicalised)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
