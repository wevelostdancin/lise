#!/usr/bin/env python3
"""Rebuild the M3 live contradiction matrices and their controls.

The corpus must already hold the eight golden papers and their claims (the
relevance fixture, or a copy of the real corpus): nothing here reads a paper.
For each case the script attaches a curated entity vocabulary, runs the
deterministic mention extractor, opens the hypothesis and writes the evidence
relations a selector produced, then prints the matrix. The HDL case also runs
two controls:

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
abbreviated forms the papers actually define were kept). The relation
judgements came from a harness subagent; each run is recorded as a manifest
with payload.kind = "selection".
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
ALIAS = "hdl-cholesterol levels"

CASES: tuple[dict[str, Any], ...] = (
    {
        "name": "hdl",
        "pmcid": "PMC11547919",
        "entities": "entities.json",
        "relations": "relations.json",
        "run": "m3-select-hdl",
        "controls": True,
    },
    {
        "name": "probiotic",
        "pmcid": "PMC13656753",
        "entities": "entities-probio.json",
        "relations": "relations-probio.json",
        "run": "m3-select-probio",
    },
    {
        "name": "keto",
        "pmcid": "PMC13773271",
        "entities": "entities-keto.json",
        "relations": "relations-keto.json",
        "run": "m3-select-keto",
    },
)


def _paper(corpus: Any, pmcid: str) -> str:
    paper_id = corpus.resolve_paper({"pmcid": pmcid})
    if paper_id is None:
        raise SystemExit(f"paper {pmcid} is not in this corpus")
    return str(paper_id)


def _attach_entities(kernel: SqliteKernel, filename: str) -> None:
    records = json.loads((ROOT / filename).read_text("utf-8"))["entities"]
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


def _hypothesis(kernel: SqliteKernel, text: str, run_id: str) -> str:
    corpus = kernel.corpus()
    for entity in corpus.page(kind="hypothesis", limit=500):
        if str(entity.payload.get("text") or "").strip() == text:
            return entity.id
    return service.create_hypothesis(kernel, text, session_id="m3", run_id=run_id)


def _evidence(
    kernel: SqliteKernel, hypothesis_id: str, paper_id: str, filename: str, run_id: str
) -> int:
    doc = json.loads((ROOT / filename).read_text("utf-8"))
    corpus = kernel.corpus()
    claims = {
        str(entity.payload.get("text") or "").strip(): entity.id
        for entity in corpus.claims_of(paper_id)
    }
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
            run_id=run_id,
        )
    return len(doc["selections"])


def _copy(source: Path, target: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(f"{target}{suffix}")
    shutil.copy(source, target)


def _summary(path: Path, hypothesis_id: str) -> dict[str, Any]:
    with SqliteKernel(path) as kernel:
        matrix = contradiction_matrix(kernel, hypothesis_id)
    notable = [
        {"verdict": pair["verdict"], "differs": pair["differs"], "reason": pair["reason"]}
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


def _controls(db: Path, hypothesis_id: str) -> dict[str, Any]:
    baseline = Path(f"{db}.no-alias.db")
    _copy(db, baseline)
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

    ambiguous = Path(f"{db}.ambiguous.db")
    _copy(db, ambiguous)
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
    return {
        "no_alias": _summary(baseline, hypothesis_id),
        "ambiguous": _summary(ambiguous, hypothesis_id),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    results: list[dict[str, Any]] = []
    controls: dict[str, Any] = {}
    for case in CASES:
        with SqliteKernel(args.db) as kernel:
            corpus = kernel.corpus()
            paper_id = _paper(corpus, case["pmcid"])
            _attach_entities(kernel, case["entities"])
            mentions = extract_mentions(
                kernel, MentionScope(paper_id=paper_id), run_id=f"m3-mentions-{case['name']}"
            )
            hypothesis_id = None
            edges = 0
            if case["relations"] is not None:
                doc = json.loads((ROOT / case["relations"]).read_text("utf-8"))
                hypothesis_id = _hypothesis(kernel, doc["hypothesis"], case["run"])
                edges = _evidence(kernel, hypothesis_id, paper_id, case["relations"], case["run"])
        entry = {
            "name": case["name"],
            "pmcid": case["pmcid"],
            "paper_id": paper_id,
            "mentions_written": mentions.mentions_written,
            "mentions_existing": mentions.mentions_existing,
            "evidence_edges": edges,
        }
        if hypothesis_id is not None:
            entry["hypothesis"] = hypothesis_id
            entry.update(_summary(args.db, hypothesis_id))
            if case.get("controls"):
                controls = _controls(args.db, hypothesis_id)
        results.append(entry)

    with SqliteKernel(args.db) as kernel, kernel.locked() as conn:
        corpus_counts = {
            "entities": conn.execute(
                "SELECT COUNT(*) FROM corpus_entities WHERE kind = 'entity'"
            ).fetchone()[0],
            "claims": conn.execute(
                "SELECT COUNT(*) FROM corpus_entities WHERE kind = 'claim'"
            ).fetchone()[0],
            "mentions": conn.execute(
                "SELECT COUNT(*) FROM corpus_links WHERE rel = 'mentions'"
            ).fetchone()[0],
            "refutes": conn.execute(
                "SELECT COUNT(*) FROM corpus_links WHERE rel = 'refutes'"
            ).fetchone()[0],
            "supports": conn.execute(
                "SELECT COUNT(*) FROM corpus_links WHERE rel = 'supports'"
            ).fetchone()[0],
        }

    result = {"corpus": corpus_counts, "cases": results, "controls": controls}
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
