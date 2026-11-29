#!/usr/bin/env python3
"""Rebuild the M3 live contradiction matrix and its controls.

The corpus must already hold the eight golden papers and their claims (the
relevance fixture, or a copy of the real corpus): nothing here reads a paper.
The script attaches a small curated entity vocabulary, runs the deterministic
mention extractor, opens the HDL hypothesis and writes the evidence relations a
selector produced -- then prints the matrix and two controls:

  live           the corpus as it is;
  no-alias       a copy where the "HDL-cholesterol levels" alias is removed, so
                 the outcome cannot be canonicalized and the pairs fall back to
                 text ("scope_difference", not "contradiction");
  ambiguous      a copy where a second node of another type owns the same
                 spelling: the matrix must refuse to guess.

Usage:
  python bench/m3/run.py --db /tmp/lise-real/relevance.db [--json PATH]

Entity provenance: candidate records were proposed by Hy4 Flash from title,
abstract and facet values and curated by hand before any matrix was run (long
descriptions that name conditions rather than synonyms were dropped, and the
abbreviated forms the papers actually define were kept).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from lise import service
from lise.extract import MentionScope, extract_mentions
from lise.kernel import SqliteKernel
from lise.models import EntityNode, canonical_payload
from lise.resolve import contradiction_matrix

ROOT = Path(__file__).parent
PMCID = "PMC11547919"
ALIAS = "hdl-cholesterol levels"


def _paper(corpus: Any) -> str:
    paper_id = corpus.resolve_paper({"pmcid": PMCID})
    if paper_id is None:
        raise SystemExit(f"paper {PMCID} is not in this corpus")
    return str(paper_id)


def _attach_entities(kernel: SqliteKernel) -> None:
    records = json.loads((ROOT / "entities.json").read_text("utf-8"))["entities"]
    for record in records:
        service.attach_entity(
            kernel,
            EntityNode(
                type=record["type"],
                label=record["label"],
                aliases=tuple(record.get("aliases") or ()),
                source="hy4-flash+curation",
            ),
            session_id="m3",
            run_id="m3-entities",
        )


def _hypothesis(kernel: SqliteKernel, text: str) -> str:
    corpus = kernel.corpus()
    for entity in corpus.page(kind="hypothesis", limit=500):
        if str(entity.payload.get("text") or "").strip() == text:
            return entity.id
    return service.create_hypothesis(kernel, text, session_id="m3", run_id="m3-select")


def _evidence(kernel: SqliteKernel, hypothesis_id: str, paper_id: str) -> int:
    doc = json.loads((ROOT / "relations.json").read_text("utf-8"))
    corpus = kernel.corpus()
    claims = {
        str(entity.payload.get("text") or "").strip(): entity.id
        for entity in corpus.claims_of(paper_id)
    }
    written = 0
    for item in doc["selections"]:
        claim_id = claims.get(item["text"].strip())
        if claim_id is None:
            raise SystemExit(f"claim not found in this corpus: {item['text'][:60]}")
        service.add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation=item["relation"],
            justification=item["justification"],
            session_id="m3",
            run_id="m3-select",
        )
        written += 1
    return written


def _copy(source: Path, target: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{target}{suffix}")
    shutil.copy(source, target)


def _summary(path: Path, hypothesis_id: str) -> dict[str, Any]:
    with SqliteKernel(path) as kernel:
        matrix = contradiction_matrix(kernel, hypothesis_id)
    notable = [
        {
            "verdict": pair["verdict"],
            "differs": pair["differs"],
            "reason": pair["reason"],
        }
        for pair in matrix["pairs"]
        if pair["verdict"] != "agree"
    ]
    return {
        "summary": matrix["summary"],
        "notable_pairs": notable,
        "claims": len(matrix["claims"]),
        "mentions": sum(len(claim["mentions"]) for claim in matrix["claims"]),
        "claims_with_mentions": sum(1 for claim in matrix["claims"] if claim["mentions"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    with SqliteKernel(args.db) as kernel:
        paper_id = _paper(kernel.corpus())
        _attach_entities(kernel)
        report = extract_mentions(kernel, MentionScope(paper_id=paper_id), run_id="m3-mentions")
        doc = json.loads((ROOT / "relations.json").read_text("utf-8"))
        hypothesis_id = _hypothesis(kernel, doc["hypothesis"])
        edges = _evidence(kernel, hypothesis_id, paper_id)

    live = _summary(args.db, hypothesis_id)

    baseline = Path(f"{args.db}.no-alias.db")
    _copy(args.db, baseline)
    with SqliteKernel(baseline) as kernel:
        corpus = kernel.corpus()
        node = next(
            entity
            for entity in corpus.page(kind="entity", limit=500)
            if str(entity.payload.get("label") or "").lower() == "hdl-cholesterol"
        )
        payload = dict(node.payload)
        payload["aliases"] = [
            alias for alias in payload.get("aliases", []) if alias.strip().lower() != ALIAS
        ]
        corpus.update_payload(node.id, payload)
    no_alias = _summary(baseline, hypothesis_id)

    ambiguous = Path(f"{args.db}.ambiguous.db")
    _copy(args.db, ambiguous)
    with SqliteKernel(ambiguous) as kernel:
        corpus = kernel.corpus()
        twice = corpus.add_entity(
            "entity",
            canonical_payload("entity", {"type": "phenotype", "label": "HDL-cholesterol levels"}),
            session_id="m3",
        )
        supports = corpus.links_of(hypothesis_id, rel="supports")
        if len(supports) == 1:
            service.link_mention(
                kernel, supports[0].dst_id, twice, resolve_method="manual", session_id="m3"
            )
    ambiguous_report = _summary(ambiguous, hypothesis_id)

    result = {
        "hypothesis": doc["hypothesis"],
        "hypothesis_id": hypothesis_id,
        "paper": PMCID,
        "evidence_edges": edges,
        "mentions_written": report.mentions_written,
        "mentions_existing": report.mentions_existing,
        "live": live,
        "no_alias": no_alias,
        "ambiguous": ambiguous_report,
    }
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
