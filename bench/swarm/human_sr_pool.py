"""Offline pool measurement of the swarm on human_sr_v1.

Builds a corpus from the frozen review texts, runs the real retriever and the
offline part of ResearchSwarm (no extractor, no network) and measures how many
of the human ground-truth studies reach the pool. It is a Contour A measurement:
it says nothing about extraction quality, only about retrieval and PRISMA
bookkeeping, and that limit is written into the report.

Usage:
    UV_CACHE_DIR="$PWD/.uv-cache" uv run python -m bench.swarm.human_sr_pool
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from bench.corpora.loader import ensure_corpus
from lise.artifacts import FileArtifactStore
from lise.ingest.jats import parse_jats
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery

ROOT = Path(__file__).resolve().parents[2]
TRUTH_PATH = ROOT / "bench" / "corpora" / "human_sr" / "human_ground_truth.json"
QUERY = "ketogenic diet tumour growth survival mice"

__all__ = ["measure_pool", "run"]


def measure_pool(pool: Sequence[str], truth: Sequence[str]) -> dict[str, Any]:
    """Recall of the human study list inside the retrieved pool."""
    pool_set = {str(item) for item in pool}
    truth_set = {str(item) for item in truth}
    hit = pool_set & truth_set
    return {
        "pool": len(pool_set),
        "truth": len(truth_set),
        "hit": len(hit),
        "recall": round(len(hit) / len(truth_set), 4) if truth_set else 0.0,
    }


def _year(published: str) -> int:
    head = published[:4]
    return int(head) if head.isdigit() else 0


def run(*, abstract_chars: int = 1_500) -> dict[str, Any]:
    corpus_dir = ensure_corpus("human_sr_v1")
    truth = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
    rows = truth.get("rows") or []
    with_file = [str(row["pmcid"]) for row in rows if row.get("pmcid")]
    work_dir = Path(".bench-cache/swarm-human-sr")
    work_dir.mkdir(parents=True, exist_ok=True)
    db_path = work_dir / "human_sr.db"
    lake_path = work_dir / "lake.db"
    for leftover in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), lake_path):
        leftover.unlink(missing_ok=True)
    artifacts = FileArtifactStore(work_dir / "artifacts")
    lake = LakeStore(lake_path)
    with SqliteKernel(db_path) as kernel:
        text_files = sorted(path for path in (corpus_dir / "texts").iterdir() if path.is_file())
        for text_file in text_files:
            raw = text_file.read_bytes()
            parsed = parse_jats(raw)
            meta = parsed.metadata
            year = _year(meta.published_at)
            attach_paper(
                kernel,
                Paper(
                    title=meta.title or text_file.stem,
                    authors=meta.authors or (),
                    year=year,
                    pmcid=meta.pmcid or text_file.stem,
                    doi=meta.doi or None,
                    published_at=f"{year:04d}-01-01" if year else "",
                    allowed_use="open",
                    license="cc-by",
                ),
                session_id="human-sr",
                artifact_store=artifacts,
                artifact_text=parsed.text,
            )
        papers = kernel.corpus().page(kind="paper", limit=10_000)
        lake.upsert_works(
            [
                {
                    "work_id": f"pmcid:{paper.payload.get('pmcid') or paper.id}",
                    "pmcid": str(paper.payload.get("pmcid") or ""),
                    "doi": str(paper.payload.get("doi") or ""),
                    "title": str(paper.payload.get("title") or ""),
                    "abstract": str(paper.payload.get("abstract") or "")[:abstract_chars],
                    "year": paper.payload.get("year"),
                    "is_oa": True,
                    "license": "cc-by",
                }
                for paper in papers
            ]
        )
        retriever = LakeRetriever(lake)
        hits = retriever.search(QUERY, limit=2_000)
        pool = [
            str(candidate.identifiers["pmcid"])
            for candidate in hits.candidates
            if candidate.identifiers.get("pmcid")
        ]
        engine = ResearchSwarm(kernel, artifacts, retriever=retriever, session_id="human-sr")
        result = asyncio.run(engine.run(ResearchQuery(QUERY, max_abstracts=0, max_fulltexts=0)))
        replayed = engine.replay(result.run_id)
    lake.close()
    metrics = measure_pool(pool, with_file)
    metrics["pool_recall_all_rows"] = round(metrics["hit"] / len(rows), 4) if rows else 0.0
    metrics["rows_with_pmcid"] = len(with_file)
    metrics["rows_total"] = len(rows)
    return {
        "corpus_id": "human_sr_v1",
        "query": QUERY,
        "pool_metrics": metrics,
        "retrieval_stats": dict(hits.stats),
        "prisma": dict(result.prisma_summary),
        "run_id": result.run_id,
        "manifest_sha256": result.manifest_sha256,
        "replay_matches": replayed.as_dict() == result.as_dict(),
        "extractor_calls": result.spend_summary.extractor_calls,
        "db": str(db_path),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.parse_args(argv)
    report = run()
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
