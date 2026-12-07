#!/usr/bin/env python3
"""Measure the lexical index: does BM25 put an answering claim in the top ten?

The retrieval is now CorpusStore.search_page: the same ranker /api/search
serves, so the eval measures the door users actually use. The corpus is one
extraction run over the eight golden papers (133 verified
claims), never the accumulated database: a question must find a claim in a pool
that was not inflated by repeating the same extraction. Two numbers are always
reported together, because they answer different questions:

- the quote rule (label-free): does the top ten hold a claim whose quote matches
  the labelled sentence? This is the same rule the scorer and WS3-a use, so it
  is comparable to 31/35, but it undercounts a fact that lives in several
  sentences of one article;
- labelled relevance: does the top ten hold any claim a judge marked as
  answering the question? The labels live in relevance.json and are model
  judgements, like the golden facets.

Usage:
  python relevance_eval.py --build /tmp/lise-real/real2.db \
      --db /tmp/lise-real/relevance.db --candidates relevance-candidates.json
  python relevance_eval.py --db /tmp/lise-real/relevance.db \
      --labels relevance.json --out ../../../results-relevance-2026-11-29.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore
from lise.extract import apply_extract_batch, load_extract_batch
from lise.kernel import SqliteKernel
from lise.score import _quotes_match, load_golden

ROOT = Path(__file__).parent
GOLDEN = ROOT / "facets.json"
QUESTIONS = ROOT / "questions.json"
RUNS = ROOT / "runs" / "deepseek-2026-11-29-b20"
_TOKENS = re.compile(r"\w+")
_LIMIT = 10


def quote_key(paper: str, quote: str) -> str:
    """A stable label key: the paper and the verbatim sentence, not a row id."""
    digest = hashlib.sha256(quote.strip().encode("utf-8")).hexdigest()
    return f"{paper}:{digest[:10]}"


def _paper_rows(
    source: Path,
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    conn = sqlite3.connect(source)
    conn.row_factory = sqlite3.Row
    try:
        papers = [
            tuple(row)
            for row in conn.execute(
                "SELECT id, kind, topic_id, session_id, created_at, payload,"
                " published_at, run_id, dedupe_key FROM corpus_entities"
                " WHERE kind = 'paper' ORDER BY rowid"
            )
        ]
        artifacts = [
            tuple(row)
            for row in conn.execute(
                "SELECT sha256, uri, chars, bytes, created_at FROM corpus_artifacts"
            )
        ]
        identifiers = [
            tuple(row)
            for row in conn.execute(
                "SELECT scheme, value, paper_id, created_at FROM paper_identifiers"
                " WHERE paper_id IN (SELECT id FROM corpus_entities WHERE kind = 'paper')"
            )
        ]
    finally:
        conn.close()
    return papers, artifacts, identifiers


def build(source: Path, target: Path, run: Path) -> None:
    """A fresh corpus: the eight papers of the run, then the claims of one run."""
    for suffix in ("", "-wal", "-shm"):
        Path(f"{target}{suffix}").unlink(missing_ok=True)
    shutil.rmtree(Path(f"{target}.artifacts"), ignore_errors=True)
    shutil.copytree(Path(f"{source}.artifacts"), Path(f"{target}.artifacts"))

    papers, artifacts, identifiers = _paper_rows(source)
    with SqliteKernel(target) as kernel:
        with kernel.write_transaction() as conn:
            conn.executemany(
                "INSERT INTO corpus_entities (id, kind, topic_id, session_id,"
                " created_at, payload, published_at, run_id, dedupe_key)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                papers,
            )
            conn.executemany(
                "INSERT INTO corpus_artifacts (sha256, uri, chars, bytes, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                artifacts,
            )
            conn.executemany(
                "INSERT INTO paper_identifiers (scheme, value, paper_id, created_at)"
                " VALUES (?, ?, ?, ?)",
                identifiers,
            )
        store = FileArtifactStore(Path(f"{target}.artifacts"))
        for path in sorted(run.glob("*.json")):
            batch = load_extract_batch(path)
            apply_extract_batch(kernel, batch, artifact_store=store)


def _row(entity: Any, paper: str) -> dict[str, str]:
    quote = str(entity.payload.get("quote") or "")
    return {
        "key": quote_key(paper, quote),
        "id": entity.id,
        "paper": paper,
        "text": str(entity.payload.get("text") or ""),
        "quote": quote,
    }


def _paper_of(entity: Any) -> str:
    return str(entity.payload.get("paper_id") or entity.id)


def collect(db: Path, limit: int) -> list[dict[str, Any]]:
    """Run every labelled question and freeze what the index returned."""
    cases = {case.name: case for case in load_golden(GOLDEN)}
    questions = json.loads(QUESTIONS.read_text("utf-8"))["questions"]
    rows: list[dict[str, Any]] = []
    with SqliteKernel(db) as kernel:
        corpus = kernel.corpus()
        for number, entry in enumerate(questions):
            paper = entry["paper"]
            paper_id = corpus.resolve_paper({"pmcid": paper.upper()})
            if paper_id is None:
                raise SystemExit(f"paper {paper} is not in {db}: build the corpus first")
            gold = cases[paper].claims[int(entry["claim"])]
            retrieved = []
            for hit in corpus.search_page(entry["question"], kind="claim", limit=limit).hits:
                entity = corpus.get(hit.id)
                if entity is not None:
                    retrieved.append(_row(entity, _paper_of(entity)))
            candidates = [_row(entity, paper_id) for entity in corpus.claims_of(paper_id)]
            candidates += [
                candidate
                for candidate in retrieved
                if candidate["key"] not in {item["key"] for item in candidates}
            ]
            rows.append(
                {
                    "n": number,
                    "paper": paper,
                    "paper_id": paper_id,
                    "claim": int(entry["claim"]),
                    "question": entry["question"],
                    "gold_quote": gold.quote.strip(),
                    "gold_key": quote_key(paper_id, gold.quote),
                    "retrieved": retrieved,
                    "candidates": candidates,
                }
            )
    return rows


def _tokens(text: str) -> set[str]:
    return {token.lower() for token in _TOKENS.findall(text)}


def measure(rows: list[dict[str, Any]], labels: dict[int, set[str]]) -> dict[str, Any]:
    """Score every row under the quote rule and, when present, the labels."""
    per_paper: dict[str, dict[str, int]] = {}
    exact = labelled = 0
    reciprocal = 0.0
    precision_total = 0
    paper_top1 = paper_top3 = 0
    low_overlap_rows = 0
    low_overlap_hits = 0
    detail: list[dict[str, Any]] = []
    for row in rows:
        keys = [claim["key"] for claim in row["retrieved"]]
        exact_hit = any(
            _quotes_match(row["gold_quote"], claim["quote"].strip(), "overlap")
            for claim in row["retrieved"]
        )
        relevant = labels.get(row["n"], {row["gold_key"]})
        hits = [key for key in keys if key in relevant]
        rank = next((index + 1 for index, key in enumerate(keys) if key in relevant), None)
        answered = rank is not None if labels else exact_hit
        papers = list(dict.fromkeys(claim["paper"] for claim in row["retrieved"]))
        asked = _tokens(row["question"])
        overlap = len(asked & _tokens(row["gold_quote"])) / max(len(asked), 1)
        exact += exact_hit
        labelled += answered
        reciprocal += 1.0 / rank if rank else 0.0
        if labels:
            precision_total += len(hits)
        paper_top1 += bool(papers) and papers[0] == row["paper_id"]
        paper_top3 += row["paper_id"] in papers[:3]
        if overlap < 0.25:
            low_overlap_rows += 1
            low_overlap_hits += answered
        bucket = per_paper.setdefault(row["paper"], {"questions": 0, "exact": 0, "labelled": 0})
        bucket["questions"] += 1
        bucket["exact"] += exact_hit
        bucket["labelled"] += answered
        detail.append(
            {
                "n": row["n"],
                "paper": row["paper"],
                "claim": row["claim"],
                "question": row["question"],
                "exact": exact_hit,
                "labelled": answered,
                "rank": rank,
                "hits": hits,
                "papers": papers,
                "overlap": round(overlap, 3),
            }
        )
    count = len(rows)
    return {
        "questions": count,
        "exact": exact,
        "exact_recall": round(exact / count, 4) if count else 0.0,
        "labelled": labelled,
        "labelled_recall": round(labelled / count, 4) if count else 0.0,
        "mrr_at_10": round(reciprocal / count, 4) if count else 0.0,
        "precision_at_10": round(precision_total / (count * _LIMIT), 4) if count else 0.0,
        "paper_top1": paper_top1,
        "paper_top3": paper_top3,
        "low_overlap": {
            "threshold": 0.25,
            "questions": low_overlap_rows,
            "hits": low_overlap_hits,
        },
        "per_paper": per_paper,
        "rows": detail,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", type=Path, required=True, help="built corpus, or target for --build"
    )
    parser.add_argument(
        "--build", type=Path, metavar="SOURCE", help="build the corpus from this database"
    )
    parser.add_argument("--run", type=Path, default=RUNS)
    parser.add_argument("--labels", type=Path, help="relevance.json with the judged keys")
    parser.add_argument("--candidates", type=Path, help="write the judging material here")
    parser.add_argument("--limit", type=int, default=_LIMIT)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    if args.build is not None:
        build(args.build, args.db, args.run)
    rows = collect(args.db, args.limit)
    if args.candidates is not None:
        payload = {
            "note": "Judge every candidate: does the claim answer the question? The same fact in another sentence counts.",
            "questions": [
                {
                    "n": row["n"],
                    "paper": row["paper"],
                    "question": row["question"],
                    "candidates": [
                        {
                            "key": candidate["key"],
                            "text": candidate["text"],
                            "quote": candidate["quote"][:400],
                        }
                        for candidate in row["candidates"]
                    ],
                }
                for row in rows
            ],
        }
        args.candidates.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    labels: dict[int, set[str]] = {}
    if args.labels is not None:
        raw = json.loads(args.labels.read_text("utf-8"))
        labels = {int(item["n"]): set(item["relevant"]) for item in raw["questions"]}
    report = measure(rows, labels)
    report["db"] = str(args.db)
    report["run"] = str(args.run)
    report["labelled_by"] = str(args.labels) if args.labels else ""
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    print(
        f"exact {report['exact']}/{report['questions']} = {report['exact_recall']}, "
        f"labelled {report['labelled']}/{report['questions']} = {report['labelled_recall']}, "
        f"mrr@10 {report['mrr_at_10']}, precision@10 {report['precision_at_10']}, "
        f"paper top1 {report['paper_top1']}/{report['questions']} "
        f"top3 {report['paper_top3']}/{report['questions']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
