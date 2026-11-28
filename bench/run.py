"""Reproducible benchmarks for lise: core writes, reads, L0, cache, memory.

Run:  uv run python bench/run.py --quick
      uv run python bench/run.py --full --json bench/last.json
      uv run python bench/run.py --only jats --profile jats

Everything is standard library only and network-free: the L0 scenarios use a
fake transport that answers with realistic response shapes, so numbers measure
lise, not the internet. Results are medians of repeated runs, with p95 when a
scenario has enough samples; the machine and commit are recorded with them.
"""

from __future__ import annotations

import argparse
import cProfile
import hashlib
import io
import json
import os
import platform
import pstats
import random
import sqlite3
import statistics
import tempfile
import threading
import time
import tracemalloc
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from lise.artifacts import FileArtifactStore
from lise.bibtex import export_bibtex
from lise.ingest.cache import CacheEntry, HttpCache
from lise.ingest.http import DEFAULT_POLICIES, HttpClient, HttpRequest, RawResponse
from lise.ingest.jats import parse_jats
from lise.ingest.offsets import OffsetMap
from lise.ingest.pipeline import Ingestor, IngestPolicy
from lise.ingest.retraction import RetractionWatcher
from lise.ingest.sources import SOURCE_NAMES, build_adapter
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, payload_size
from lise.service import (
    add_evidence,
    attach_claim,
    attach_paper,
    citecheck,
    create_hypothesis,
    list_entities,
    update_hypothesis,
)
from lise.store import _TOPIC_SUMMARIES, SqliteCorpusStore
from lise.topics import create_topic, list_topics

ROOT = Path(__file__).resolve().parents[1]

WORDS = [
    "rock",
    "inhibition",
    "phagocytosis",
    "retinal",
    "pigment",
    "epithelium",
    "dose",
    "dependent",
    "signalling",
    "pathway",
    "receptor",
    "expression",
    "mouse",
    "human",
    "organoid",
    "cohort",
    "trial",
    "measurement",
    "analysis",
    "model",
    "evidence",
    "result",
    "control",
    "treatment",
    "effect",
]


# -- harness ------------------------------------------------------------


@dataclass
class Result:
    scenario: str
    name: str
    unit: str
    samples: list[float]
    meta: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        values = self.samples
        return {
            "scenario": self.scenario,
            "name": self.name,
            "unit": self.unit,
            "n": len(values),
            "min": min(values),
            "median": statistics.median(values),
            "mean": statistics.fmean(values),
            "p95": _percentile(values, 95),
            "max": max(values),
            **self.meta,
        }


def _percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = min(len(ordered) - 1, max(0, round(percent / 100 * (len(ordered) - 1))))
    return ordered[index]


def measure(
    scenario: str,
    name: str,
    fn: Callable[[], Any],
    *,
    repeat: int = 5,
    warmup: int = 1,
    unit: str = "ms",
    scale: float = 1.0,
    meta: dict[str, Any] | None = None,
) -> Result:
    """Time a callable; each sample is one invocation divided by scale."""
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(repeat):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000 / scale)
    return Result(scenario, name, unit, samples, meta or {})


def measure_batch(
    scenario: str,
    name: str,
    fn: Callable[[], Any],
    operations: int,
    *,
    repeat: int = 3,
    unit: str = "us/op",
) -> Result:
    """Time a batch and report per-operation microseconds."""
    fn()  # warmup
    samples: list[float] = []
    for _ in range(repeat):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1_000_000 / max(1, operations))
    return Result(scenario, name, unit, samples, {"operations": operations})


def peak_memory(fn: Callable[[], Any]) -> tuple[Any, int]:
    """Run a callable under tracemalloc and return its peak in bytes."""
    tracemalloc.start()
    try:
        value = fn()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return value, peak


def make_text(chars: int, seed: int = 7) -> str:
    rng = random.Random(seed)
    parts: list[str] = []
    size = 0
    while size < chars:
        sentence = " ".join(rng.choice(WORDS) for _ in range(18)).capitalize() + ". "
        parts.append(sentence)
        size += len(sentence)
    return "".join(parts)[:chars]


def make_paper(index: int, *, topic_id: str | None = None) -> Paper:
    return Paper(
        title=f"Benchmark study {index}: ROCK inhibition and phagocytosis",
        authors=("Doe J", "Roe A"),
        year=2020 + index % 6,
        abstract=make_text(900, seed=index),
        doi=f"10.5555/bench.{index}",
        source="openalex",
        published_at=f"202{index % 6}-01-01",
        license="cc-by",
        allowed_use="open",
    )


def make_claim(paper_id: str, text: str, start: int) -> Claim:
    quote = text[start : start + 60]
    return Claim(
        text="ROCK inhibition raises phagocytosis in RPE cells",
        paper_id=paper_id,
        locator=f"sec:results/p:{start % 50 + 1}",
        quote=quote,
        quote_offsets=(start, start + len(quote)),
    )


def fresh_kernel(tmp: Path, name: str = "corpus.db") -> SqliteKernel:
    return SqliteKernel(tmp / name)


def scenario_meta() -> dict[str, Any]:
    return {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "commit": _git_commit(),
    }


def _git_commit() -> str:
    try:
        import subprocess

        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    except Exception:
        return "unknown"


# -- shared builders ----------------------------------------------------


def measure_build(
    scenario: str,
    name: str,
    tmp: Path,
    builder: Callable[[SqliteKernel], None],
    operations: int,
    *,
    repeat: int = 2,
) -> Result:
    """Time a builder on a fresh database per sample; report per operation."""
    samples: list[float] = []
    for index in range(repeat):
        db = tmp / f"{scenario}-{name.replace(' ', '_').replace('/', '_')}-{index}.db"
        with SqliteKernel(db) as store:
            started = time.perf_counter()
            builder(store)
            samples.append((time.perf_counter() - started) * 1_000_000 / max(1, operations))
    return Result(scenario, name, "us/op", samples, {"operations": operations})


def measure_phase(
    scenario: str,
    name: str,
    tmp: Path,
    setup: Callable[[SqliteKernel, FileArtifactStore], Any],
    phase: Callable[[SqliteKernel, FileArtifactStore, Any], None],
    operations: int,
    *,
    repeat: int = 3,
) -> Result:
    """Build a base corpus untimed, then time only the phase under test."""
    samples: list[float] = []
    for index in range(repeat):
        db = tmp / f"{scenario}-{name.replace(' ', '_').replace('/', '_')}-{index}.db"
        artifacts = FileArtifactStore(tmp / f"{scenario}-artifacts-{index}")
        with SqliteKernel(db) as store:
            context = setup(store, artifacts)
            started = time.perf_counter()
            phase(store, artifacts, context)
            samples.append((time.perf_counter() - started) * 1_000_000 / max(1, operations))
    return Result(scenario, name, "us/op", samples, {"operations": operations})


def attach_many(
    store: SqliteKernel, papers: list[Paper], *, session_id: str = "bench"
) -> list[str]:
    return [attach_paper(store, paper, session_id=session_id) for paper in papers]


# -- scenario: core writes ----------------------------------------------


def scenario_core_writes(tmp: Path, quick: bool) -> list[Result]:
    papers_count = 1000 if quick else 20000
    claims_count = 5000 if quick else 100000
    repeat = 2 if quick else 1
    papers = [make_paper(index) for index in range(papers_count)]
    results: list[Result] = []

    results.append(
        measure_build(
            "core",
            "attach_paper (one tx per entity)",
            tmp,
            lambda store: attach_many(store, papers),
            papers_count,
            repeat=repeat,
        )
    )

    def attach_in_one_tx(store: SqliteKernel) -> None:
        with store.write_transaction():
            for paper in papers:
                attach_paper(store, paper, session_id="bench")

    results.append(
        measure_build(
            "core",
            "attach_paper (one outer tx)",
            tmp,
            attach_in_one_tx,
            papers_count,
            repeat=repeat,
        )
    )

    def setup_claims(store: SqliteKernel, artifacts: FileArtifactStore) -> list[Claim]:
        ids = attach_many(store, papers)
        # Build the claims outside the timed phase: generating text is not what
        # the corpus costs, and counting it would inflate the write number.
        return [
            make_claim(ids[index % len(ids)], make_text(200, index), 0)
            for index in range(claims_count)
        ]

    def phase_claims(
        store: SqliteKernel, artifacts: FileArtifactStore, claims: list[Claim]
    ) -> None:
        for claim in claims:
            attach_claim(store, claim, session_id="bench")

    results.append(
        measure_phase(
            "core",
            "attach_claim (one tx per claim)",
            tmp,
            setup_claims,
            phase_claims,
            claims_count,
            repeat=1 if not quick else 2,
        )
    )

    def phase_claims_batch(
        store: SqliteKernel, artifacts: FileArtifactStore, claims: list[Claim]
    ) -> None:
        with store.write_transaction():
            for claim in claims:
                attach_claim(store, claim, session_id="bench")

    results.append(
        measure_phase(
            "core",
            "attach_claim (one outer tx)",
            tmp,
            setup_claims,
            phase_claims_batch,
            claims_count,
            repeat=1 if not quick else 2,
        )
    )

    text = make_text(48000, seed=99)
    claims_per_paper = 10
    paper_count_artifact = 50 if quick else 500
    artifact_claims = paper_count_artifact * claims_per_paper

    def setup_artifact(store: SqliteKernel, artifacts: FileArtifactStore) -> list[Claim]:
        ids: list[str] = []
        for index in range(paper_count_artifact):
            paper = Paper(
                title=f"Artifact paper {index}",
                authors=("Doe J",),
                year=2024,
                doi=f"10.5555/artifact.{index}",
                source="openalex",
            )
            ids.append(
                attach_paper(
                    store,
                    paper,
                    session_id="bench",
                    artifact_store=artifacts,
                    artifact_text=text,
                )
            )
        return [
            make_claim(ids[index % len(ids)], text, (index * 37) % (len(text) - 60))
            for index in range(artifact_claims)
        ]

    def phase_artifact_claims(
        store: SqliteKernel, artifacts: FileArtifactStore, claims: list[Claim]
    ) -> None:
        for claim in claims:
            attach_claim(store, claim, session_id="bench", artifact_store=artifacts)

    results.append(
        measure_phase(
            "core",
            "attach_claim (verified against 48k artifact)",
            tmp,
            setup_artifact,
            phase_artifact_claims,
            artifact_claims,
            repeat=1 if not quick else 2,
        )
    )

    hypothesis_count = 50 if quick else 200
    evidence_per_hypothesis = 20 if quick else 50

    def setup_evidence(
        store: SqliteKernel, artifacts: FileArtifactStore
    ) -> tuple[list[str], list[str]]:
        ids = attach_many(store, papers[:200] if not quick else papers[:100])
        claims = [
            attach_claim(
                store,
                make_claim(ids[index % len(ids)], make_text(200, index), 0),
                session_id="bench",
            )
            for index in range(hypothesis_count * evidence_per_hypothesis)
        ]
        return ids, claims

    def phase_evidence(
        store: SqliteKernel, artifacts: FileArtifactStore, context: tuple[list[str], list[str]]
    ) -> None:
        _, claims = context
        cursor = 0
        for index in range(hypothesis_count):
            hypothesis = create_hypothesis(store, f"Hypothesis {index}", session_id="bench")
            for _ in range(evidence_per_hypothesis):
                add_evidence(
                    store,
                    hypothesis,
                    claims[cursor],
                    relation="supports",
                    justification="benchmark fixture",
                    session_id="bench",
                )
                cursor += 1
            update_hypothesis(store, hypothesis, status="supported", session_id="bench")

    results.append(
        measure_phase(
            "core",
            "hypothesis + evidence + close",
            tmp,
            setup_evidence,
            phase_evidence,
            hypothesis_count,
            repeat=1 if not quick else 2,
        )
    )
    return results


# -- scenario: reads and SQLite plans -----------------------------------


def scenario_read_paths(tmp: Path, quick: bool) -> list[Result]:
    papers_count = 5000 if quick else 50000
    topics_count = 50 if quick else 200
    topics = [f"topic-{index}" for index in range(topics_count)]
    db = tmp / "reads.db"
    results: list[Result] = []
    with SqliteKernel(db) as store:
        for index, _topic in enumerate(topics):
            create_topic(store, f"Topic {index}", question="")
            # topic ids are generated; use the stored one
        stored_topics = [row["id"] for row in store.corpus().topic_summaries()]
        papers = []
        for index in range(papers_count):
            paper = make_paper(index)
            attach_paper(
                store,
                paper,
                session_id=f"session-{index % 50}",
                topic_id=stored_topics[index % len(stored_topics)],
            )
            papers.append(paper)
        corpus = SqliteCorpusStore(store)
        ids = [row.id for row in corpus.page(kind="paper", limit=100, offset=0)]
        corpus.search("study", limit=20)  # warm FTS
        hypothesis = create_hypothesis(store, "Bench hypothesis", session_id="bench")
        claims = [
            attach_claim(store, make_claim(ids[0], make_text(200, index), 0), session_id="bench")
            for index in range(50)
        ]
        for claim in claims:
            add_evidence(
                store,
                hypothesis,
                claim,
                relation="supports",
                justification="benchmark fixture",
                session_id="bench",
            )

        results.append(
            measure("read", "page(50, offset 0)", lambda: corpus.page(limit=50, offset=0))
        )
        results.append(
            measure("read", "links_of (50 versioned links)", lambda: corpus.links_of(hypothesis))
        )
        results.append(
            measure(
                "read",
                "count(papers, published_before 2023)",
                lambda: corpus.count(kind="paper", published_before="2023-01-01"),
            )
        )
        results.append(
            measure(
                "read",
                "page(50, published_before 2023)",
                lambda: corpus.page(kind="paper", limit=50, published_before="2023-01-01"),
            )
        )
        page_sql = (
            "SELECT e.id FROM corpus_entities AS e ORDER BY e.rowid DESC LIMIT 50 OFFSET "
            + str(max(0, papers_count - 100))
        )
        with store.locked() as connection:
            page_plan = " | ".join(
                str(row["detail"]) for row in connection.execute("EXPLAIN QUERY PLAN " + page_sql)
            )
        results.append(
            measure(
                "read",
                f"page(50, offset {papers_count - 100})",
                lambda: corpus.page(limit=50, offset=max(0, papers_count - 100)),
                meta={"plan": page_plan},
            )
        )
        results.append(measure("read", "count(papers)", lambda: corpus.count(kind="paper")))
        results.append(
            measure(
                "read",
                "search selective token",
                lambda: corpus.search("49999" if not quick else "4999", limit=20),
            )
        )
        results.append(
            measure("read", "search match-all token", lambda: corpus.search("study", limit=20))
        )
        results.append(
            measure(
                "read", "list_entities(50)", lambda: list_entities(store, kind="paper", limit=50)
            )
        )
        results.append(measure("read", "get_many(100)", lambda: corpus.get_many(ids)))
        results.append(
            measure(
                "read",
                "by_topic (before any new index)",
                lambda: corpus.by_topic(stored_topics[0]),
                meta={"rows": corpus.count(topic_id=stored_topics[0])},
            )
        )
        with store.locked() as connection:
            topic_plan_before = " | ".join(
                str(row["detail"])
                for row in connection.execute("EXPLAIN QUERY PLAN " + _TOPIC_SUMMARIES)
            )
        results.append(
            measure(
                "read",
                f"list_topics ({topics_count} topics)",
                lambda: list_topics(store),
                meta={"plan": topic_plan_before},
            )
        )

        cursor = ids[-1]
        with store.locked() as connection:
            cursor_rowid = int(
                connection.execute(
                    "SELECT rowid FROM corpus_entities WHERE id = ?", (cursor,)
                ).fetchone()[0]
            )

        def keyset_page() -> Any:
            return corpus.page(limit=50, before_id=cursor)

        def keyset_ids() -> Any:
            with store.locked() as connection:
                return connection.execute(
                    "SELECT id FROM corpus_entities WHERE rowid < ? ORDER BY rowid DESC LIMIT 50",
                    (cursor_rowid,),
                ).fetchall()

        def offset_ids() -> Any:
            with store.locked() as connection:
                return connection.execute(
                    "SELECT id FROM corpus_entities ORDER BY rowid DESC LIMIT 50 OFFSET ?",
                    (max(0, papers_count - 100),),
                ).fetchall()

        results.append(
            measure(
                "read",
                "page(50) keyset by rowid cursor",
                keyset_page,
                repeat=5,
                meta={"cursor": cursor},
            )
        )
        results.append(measure("read", "raw SELECT id keyset, no payload", keyset_ids, repeat=5))
        results.append(
            measure("read", "raw SELECT id offset 49900, no payload", offset_ids, repeat=5)
        )
        with store.locked() as connection:
            connection.execute(
                "CREATE INDEX IF NOT EXISTS bench_topic_partial"
                " ON corpus_entities (topic_id) WHERE topic_id IS NOT NULL"
            )
            connection.execute("ANALYZE")
        results.append(
            measure(
                "read",
                "list_topics after partial index (topic_id) + ANALYZE",
                lambda: list_topics(store),
                repeat=3,
            )
        )
        results.append(
            measure(
                "read",
                "by_topic after partial index (topic_id) + ANALYZE",
                lambda: corpus.by_topic(stored_topics[0]),
                meta={"rows": corpus.count(topic_id=stored_topics[0])},
            )
        )
        with store.locked() as connection:
            connection.execute(
                "CREATE INDEX IF NOT EXISTS bench_topic_covering"
                " ON corpus_entities (topic_id, kind) WHERE topic_id IS NOT NULL"
            )
            connection.execute("ANALYZE")
        results.append(
            measure(
                "read",
                "list_topics after covering partial index (topic_id, kind) + ANALYZE",
                lambda: list_topics(store),
                repeat=3,
            )
        )
        sample_rows = corpus.page(kind="paper", limit=1000)
        average_payload = sum(payload_size(row.payload) for row in sample_rows) / max(
            1, len(sample_rows)
        )
        results.append(
            Result(
                "read",
                "avg paper payload bytes",
                "bytes",
                [average_payload],
                {"sample": len(sample_rows)},
            )
        )
        results.append(
            measure(
                "read",
                "export_bibtex (topic, 200 papers)",
                lambda: export_bibtex(corpus, topic_id=stored_topics[0], limit=200),
            )
        )
        by_topic_count = corpus.count(topic_id=stored_topics[0])
        results.append(
            measure(
                "read",
                "by_topic (all rows of a topic)",
                lambda: corpus.by_topic(stored_topics[0]),
                meta={"rows": by_topic_count},
            )
        )
        db_size = db.stat().st_size if db.exists() else 0
        wal = Path(str(db) + "-wal")
        results.append(
            Result(
                "read",
                "storage: corpus db bytes",
                "bytes",
                [float(db_size + (wal.stat().st_size if wal.exists() else 0))],
                {"rows": papers_count, "per_row": (db_size / papers_count)},
            )
        )
    return results


# -- scenario: JATS normalisation --------------------------------------


def synthetic_jats(target_bytes: int) -> bytes:
    chunks: list[str] = []
    total = 0
    index = 0
    while total < target_bytes:
        index += 1
        paragraphs = "".join(
            f"<p>{make_text(900, seed=index * 10 + paragraph)}</p>" for paragraph in range(6)
        )
        chunk = (
            f'<sec sec-type="section{index % 12}"><title>Section {index}</title>{paragraphs}</sec>'
        )
        chunks.append(chunk)
        total += len(chunk)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><article><front><article-meta>'
        "<title-group><article-title>Benchmark JATS article</article-title></title-group>"
        "<abstract><p>Abstract text for the benchmark.</p></abstract></article-meta></front>"
        f"<body>{''.join(chunks)}</body>"
        "<back><ref-list><ref><mixed-citation>Reference.</mixed-citation></ref></ref-list></back>"
        "</article>"
    )
    return xml.encode("utf-8")


def scenario_jats(tmp: Path, quick: bool, real_jats: Path | None = None) -> list[Result]:
    sizes = [128 * 1024, 512 * 1024] if quick else [128 * 1024, 512 * 1024, 2 * 1024 * 1024]
    results: list[Result] = []
    for size in sizes:
        if size == 128 * 1024 and real_jats is not None and real_jats.exists():
            raw = real_jats.read_bytes()
            label = f"parse real EPMC JATS ({len(raw) // 1024} KiB)"
        else:
            raw = synthetic_jats(size)
            label = f"parse synthetic JATS ({len(raw) // 1024} KiB)"
        holder: dict[str, Any] = {}

        def parse_once(holder: dict[str, Any] = holder, raw: bytes = raw) -> None:
            holder["doc"] = parse_jats(raw)

        result = measure("jats", label, parse_once, repeat=5 if quick else 3)
        document = holder["doc"]
        map_json = document.offset_map.to_json()
        result.meta.update(
            {
                "chars": len(document.text),
                "blocks": len(document.offset_map.blocks),
                "runs": len(document.offset_map.runs),
                "map_bytes": len(map_json.encode("utf-8")),
            }
        )
        results.append(result)

        rng = random.Random(1)
        spans: list[tuple[int, int]] = []
        for _ in range(10000):
            if not document.offset_map.blocks:
                break
            block = rng.choice(document.offset_map.blocks)
            start = rng.randrange(block.start, block.end + 1)
            spans.append((start, min(block.end, start + 40)))

        results.append(
            measure(
                "jats",
                f"raw_span 10k lookups ({len(raw) // 1024} KiB)",
                lambda document=document, spans=spans: [
                    document.offset_map.raw_span(start, end) for start, end in spans
                ],
                repeat=3,
            )
        )
        results.append(
            measure(
                "jats",
                f"OffsetMap.to_json ({len(raw) // 1024} KiB)",
                document.offset_map.to_json,
                repeat=3,
            )
        )
        results.append(
            measure(
                "jats",
                f"OffsetMap.from_json ({len(raw) // 1024} KiB)",
                lambda map_json=map_json: OffsetMap.from_json(map_json),
                repeat=3,
            )
        )
        if size == max(sizes):
            _, peak = peak_memory(lambda raw=raw: parse_jats(raw))
            results.append(
                Result(
                    "jats",
                    f"peak memory of parse ({len(raw) // 1024} KiB)",
                    "bytes",
                    [float(peak)],
                    {"chars": len(document.text), "map_bytes": len(map_json)},
                )
            )
    return results


# -- scenario: persistent HTTP cache -----------------------------------


def make_cache_entry(index: int) -> CacheEntry:

    body = json.dumps({"id": f"W{index}", "title": f"Benchmark work {index}"}).encode()
    return CacheEntry(
        source="openalex",
        item_key=f"doi:10.5555/{index}",
        status="ok",
        http_status=200,
        body=body,
        sha256=hashlib.sha256(body).hexdigest(),
        content_type="application/json",
        url=f"https://api.openalex.org/works/{index}",
        fetched_at="2026-01-01T00:00:00+00:00",
        expires_at="2027-01-01T00:00:00+00:00",
    )


def scenario_cache(tmp: Path, quick: bool) -> list[Result]:
    entries_count = 10000 if quick else 50000
    entries = [make_cache_entry(index) for index in range(entries_count)]
    results: list[Result] = []
    per_item_path = tmp / "cache-per-item.db"
    batch_path = tmp / "cache-batch.db"

    started = time.perf_counter()
    with HttpCache(per_item_path) as cache:
        for entry in entries:
            cache.put(entry)
    results.append(
        Result(
            "cache",
            "fill per item (one commit each)",
            "us/entry",
            [(time.perf_counter() - started) * 1_000_000 / entries_count],
            {"entries": entries_count},
        )
    )

    def fill_batch() -> None:
        with HttpCache(batch_path) as cache:
            for start in range(0, len(entries), 500):
                cache.put_many(entries[start : start + 500])

    results.append(
        measure_batch("cache", "fill put_many (500/batch)", fill_batch, entries_count, repeat=1)
    )

    with HttpCache(batch_path) as cache:
        keys = [entry.item_key for entry in entries]
        results.append(
            measure("cache", "get hit", lambda: cache.get("openalex", keys[0]), repeat=5)
        )
        results.append(
            measure("cache", "get miss", lambda: cache.get("openalex", "doi:missing"), repeat=5)
        )
        sample = keys[:500]
        results.append(
            measure(
                "cache",
                "get_many(500) hits",
                lambda: cache.get_many("openalex", sample),
                repeat=5,
            )
        )
        results.append(measure("cache", "stats", lambda: cache.stats(), repeat=5))
        results.append(
            measure(
                "cache",
                "purge_expired (nothing expired)",
                lambda: cache.purge_expired(now=datetime(2026, 6, 1, tzinfo=UTC)),
                repeat=3,
            )
        )
        size = per_item_path.stat().st_size if per_item_path.exists() else 0
        results.append(
            Result(
                "cache",
                "storage: cache db bytes",
                "bytes",
                [float(size)],
                {"entries": entries_count, "bytes_per_entry": size / entries_count},
            )
        )
    return results


# -- scenario: L0 pipeline with a fake network -------------------------


def _pubmed_xml(ids: list[str], *, retracted: bool = False) -> bytes:
    articles = []
    for pmid in ids:
        if not pmid:
            continue
        comments = (
            '<CommentsCorrectionsList><CommentsCorrections RefType="RetractionIn">'
            "<PMID>900000</PMID></CommentsCorrections></CommentsCorrectionsList>"
            if retracted
            else ""
        )
        articles.append(
            "<PubmedArticle><MedlineCitation>"
            f"<PMID>{pmid}</PMID><Article>"
            f"<ArticleTitle>Benchmark paper {pmid}</ArticleTitle>"
            '<Abstract><AbstractText Label="BACKGROUND">Background text.</AbstractText></Abstract>'
            "<AuthorList><Author><LastName>Doe</LastName><Initials>J</Initials></Author></AuthorList>"
            "<PublicationTypeList><PublicationType>Journal Article</PublicationType></PublicationTypeList>"
            "<Journal><JournalIssue><PubDate><Year>2024</Year><Month>01</Month><Day>01</Day></PubDate>"
            "</JournalIssue></Journal></Article>"
            f"{comments}"
            "</MedlineCitation><PubmedData><ArticleIdList>"
            f'<ArticleId IdType="doi">10.5555/{pmid}</ArticleId>'
            "</ArticleIdList></PubmedData></PubmedArticle>"
        )
    return f'<?xml version="1.0"?><PubmedArticleSet>{"".join(articles)}</PubmedArticleSet>'.encode()


def _openalex_work(doi: str) -> dict[str, Any]:
    return {
        "id": "https://openalex.org/W" + doi.replace("/", "").replace(".", ""),
        "doi": f"https://doi.org/{doi}",
        "title": f"Benchmark work {doi}",
        "publication_year": 2024,
        "publication_date": "2024-01-01",
        "ids": {"doi": f"https://doi.org/{doi}"},
        "authorships": [{"author": {"display_name": "Doe J"}}],
        "abstract_inverted_index": {"Benchmark": [0], "abstract": [1]},
        "primary_location": {"license": "cc-by"},
        "is_retracted": False,
        "referenced_works": [],
    }


class FakeNetwork:
    """A transport that answers with real response shapes and counts calls."""

    def __init__(
        self,
        jats: bytes,
        *,
        retracted: bool = False,
        missing: frozenset[str] = frozenset(),
    ) -> None:
        self.jats = jats
        self.retracted = retracted
        #: Identifiers the batched sources do not know; Crossref still does.
        self.missing = missing
        self.calls: Counter[str] = Counter()

    def __call__(self, request: HttpRequest) -> RawResponse:
        parts = urlsplit(request.url)
        host = parts.hostname or ""
        path = parts.path
        query = parse_qs(parts.query, keep_blank_values=True)
        self.calls[host] += 1
        if host == "eutils.ncbi.nlm.nih.gov":
            ids = [value for value in (query.get("id") or [""])[0].split(",") if value]
            ids = [value for value in ids if value not in self.missing]
            return RawResponse(
                200,
                {"Content-Type": "text/xml"},
                _pubmed_xml(ids, retracted=self.retracted),
                request.url,
            )
        if host == "www.ebi.ac.uk" and path.endswith("/search"):
            search = (query.get("query") or [""])[0]
            hits: list[dict[str, Any]] = []
            import re

            for pmid in re.findall(r"EXT_ID:(\d+)", search):
                hits.append(self._epmc_hit(pmid=pmid))
            for pmcid in re.findall(r"PMCID:(PMC\d+)", search):
                hits.append(self._epmc_hit(pmcid=pmcid))
            for doi in re.findall(r'DOI:"([^"]+)"', search):
                hits.append(self._epmc_hit(doi=doi))
            hits = [
                hit
                for hit in hits
                if not {hit.get("id"), hit.get("doi"), hit.get("pmid")} & self.missing
            ]
            body = json.dumps({"hitCount": len(hits), "resultList": {"result": hits}}).encode()
            return RawResponse(200, {"Content-Type": "application/json"}, body, request.url)
        if host == "www.ebi.ac.uk" and path.endswith("/fullTextXML"):
            return RawResponse(200, {"Content-Type": "application/xml"}, self.jats, request.url)
        if host == "api.openalex.org":
            filter_value = (query.get("filter") or [""])[0]
            values = filter_value.split(":", 1)[-1].split("|") if filter_value else []
            works = [
                _openalex_work(value)
                for value in values
                if value.startswith("10.") and value not in self.missing
            ]
            body = json.dumps({"meta": {"count": len(works)}, "results": works}).encode()
            return RawResponse(200, {"Content-Type": "application/json"}, body, request.url)
        if host == "api.crossref.org":
            doi = unquote(path.rsplit("/", 1)[-1])
            body = json.dumps({"message": {"DOI": doi, "title": [f"Benchmark {doi}"]}}).encode()
            return RawResponse(200, {"Content-Type": "application/json"}, body, request.url)
        return RawResponse(404, {}, b"", request.url)

    @staticmethod
    def _epmc_hit(*, pmid: str = "", pmcid: str = "", doi: str = "") -> dict[str, Any]:
        identifier = pmcid or pmid or doi
        return {
            "id": identifier,
            "source": "PMC" if pmcid else "MED",
            "pmid": pmid or None,
            "pmcid": pmcid or None,
            "doi": doi or None,
            "title": f"Benchmark EPMC paper {identifier}",
            "authorList": {"author": [{"fullName": "Doe J"}]},
            "pubYear": "2024",
            "firstPublicationDate": "2024-01-01",
            "abstractText": "<p>Abstract.</p>",
            "license": "cc by",
            "isOpenAccess": "Y",
            "inEPMC": "Y",
            "inPMC": "Y",
            "fullTextUrlList": {"fullTextUrl": []},
            "commentCorrectionList": {"commentCorrection": []},
        }


def scenario_pipeline(tmp: Path, quick: bool) -> list[Result]:
    papers_count = 100 if quick else 400
    half = papers_count // 2
    identifiers = [f"pmid:{1000 + index}" for index in range(half)] + [
        f"pmcid:PMC{2000 + index}" for index in range(papers_count - half)
    ]
    jats = synthetic_jats(48000)
    configs = [
        ("metadata only", IngestPolicy(full_text=False, retraction_check=False)),
        ("metadata + JATS", IngestPolicy(full_text=True, retraction_check=False)),
        ("metadata + JATS + retraction", IngestPolicy(full_text=True, retraction_check=True)),
    ]
    results: list[Result] = []
    for label, policy in configs:
        samples: list[float] = []
        report: Any = None
        calls: dict[str, int] = {}
        for repeat_index in range(2 if quick else 1):
            network = FakeNetwork(jats)
            policies = [replace(item, min_interval=0.0, timeout=10.0) for item in DEFAULT_POLICIES]
            client = HttpClient(policies=policies, transport=network, contact="bench@example.org")
            cache = HttpCache(tmp / f"pipeline-{label.replace(' ', '_')}-{repeat_index}.db.cache")
            try:
                with SqliteKernel(
                    tmp / f"pipeline-{label.replace(' ', '_')}-{repeat_index}.db"
                ) as store:
                    adapters = {name: build_adapter(name, client, cache) for name in SOURCE_NAMES}
                    ingestor = Ingestor(
                        store,
                        FileArtifactStore(tmp / f"pipeline-artifacts-{repeat_index}"),
                        client=client,
                        cache=cache,
                        adapters=adapters,
                    )
                    started = time.perf_counter()
                    report = ingestor.ingest(identifiers, session_id="bench", policy=policy)
                    samples.append((time.perf_counter() - started) * 1_000_000 / papers_count)
                    calls = dict(network.calls)
            finally:
                cache.close()
        meta: dict[str, Any] = {
            "papers": papers_count,
            "full_texts": report.full_texts,
            "attached": report.counts().get("attached", 0),
            "requests": sum(calls.values()),
            "requests_by_host": calls,
        }
        if label == "metadata + JATS":
            _, peak = peak_memory(
                lambda policy=policy: _run_pipeline_once(
                    tmp / "pipeline-mem.db",
                    tmp / "pipeline-mem-artifacts",
                    identifiers,
                    jats,
                    policy=policy,
                )
            )
            meta["peak_bytes"] = peak
        results.append(
            Result("pipeline", f"ingest {papers_count} papers ({label})", "us/paper", samples, meta)
        )
    return results


def _run_pipeline_once(
    db: Path,
    artifacts_path: Path,
    identifiers: list[str],
    jats: bytes,
    policy: IngestPolicy,
) -> None:
    network = FakeNetwork(jats)
    policies = [replace(policy, min_interval=0.0, timeout=10.0) for policy in DEFAULT_POLICIES]
    client = HttpClient(policies=policies, transport=network, contact="bench@example.org")
    artifacts = FileArtifactStore(artifacts_path)
    cache = HttpCache(Path(str(db) + ".cache"))
    try:
        with SqliteKernel(db) as store:
            adapters = {name: build_adapter(name, client, cache) for name in SOURCE_NAMES}
            Ingestor(store, artifacts, client=client, cache=cache, adapters=adapters).ingest(
                identifiers, session_id="bench", policy=policy
            )
    finally:
        cache.close()


# -- scenario: retraction watcher --------------------------------------


def scenario_retraction(tmp: Path, quick: bool) -> list[Result]:
    papers_count = 200 if quick else 500
    jats = synthetic_jats(4096)
    network = FakeNetwork(jats)
    policies = [replace(policy, min_interval=0.0, timeout=10.0) for policy in DEFAULT_POLICIES]
    client = HttpClient(policies=policies, transport=network, contact="bench@example.org")
    cache = HttpCache(tmp / "retraction-cache.db")
    db = tmp / "retraction.db"
    try:
        with SqliteKernel(db) as store:
            identifiers: list[dict[str, str]] = []
            for index in range(papers_count):
                paper = Paper(
                    title=f"Retraction benchmark {index}",
                    authors=("Doe J",),
                    year=2024,
                    doi=f"10.5555/retract.{index}",
                    pmid=str(500000 + index),
                    source="openalex",
                )
                attach_paper(store, paper, session_id="bench")
                identifiers.append({"pmid": str(500000 + index), "doi": f"10.5555/retract.{index}"})
            adapters = {name: build_adapter(name, client, cache) for name in SOURCE_NAMES}
            watcher = RetractionWatcher(adapters)
            cold_started = time.perf_counter()
            cold = watcher.check_many(identifiers)
            cold_ms = (time.perf_counter() - cold_started) * 1000
            warm_started = time.perf_counter()
            watcher.check_many(identifiers)
            warm_ms = (time.perf_counter() - warm_started) * 1000
    finally:
        cache.close()
    gap_indexes = list(range(0, papers_count, 5))
    missing = frozenset(
        [f"10.5555/retract.{index}" for index in gap_indexes]
        + [str(500000 + index) for index in gap_indexes]
    )
    gap_network = FakeNetwork(jats, missing=missing)
    gap_client = HttpClient(policies=policies, transport=gap_network, contact="bench@example.org")
    gap_cache = HttpCache(tmp / "retraction-gap-cache.db")
    try:
        adapters = {name: build_adapter(name, gap_client, gap_cache) for name in SOURCE_NAMES}
        gap_started = time.perf_counter()
        gap_verdicts = RetractionWatcher(adapters).check_many(identifiers)
        gap_ms = (time.perf_counter() - gap_started) * 1000
    finally:
        gap_cache.close()
    gap_result = Result(
        "retraction",
        f"check_many {papers_count} papers, {len(gap_indexes)} gaps (cold cache)",
        "ms",
        [gap_ms],
        {
            "per_paper_us": gap_ms * 1000 / papers_count,
            "requests": sum(gap_network.calls.values()),
            "by_host": dict(gap_network.calls),
            "statuses": dict(Counter(verdict.status for verdict in gap_verdicts)),
            "crossref_checked": sum(
                1 for verdict in gap_verdicts if "crossref" in verdict.sources_checked
            ),
        },
    )
    return [
        gap_result,
        Result(
            "retraction",
            f"check_many {papers_count} papers (cold cache)",
            "ms",
            [cold_ms],
            {
                "per_paper_us": cold_ms * 1000 / papers_count,
                "requests": sum(network.calls.values()),
                "by_host": dict(network.calls),
            },
        ),
        Result(
            "retraction",
            f"check_many {papers_count} papers (warm cache)",
            "ms",
            [warm_ms],
            {
                "per_paper_us": warm_ms * 1000 / papers_count,
                "statuses": dict(Counter(v.status for v in cold)),
            },
        ),
    ]


# -- scenario: concurrency ---------------------------------------------


def scenario_concurrency(tmp: Path, quick: bool) -> list[Result]:
    per_thread = 100 if quick else 250
    thread_count = 4
    total = per_thread * thread_count
    papers = [make_paper(index) for index in range(total)]
    results: list[Result] = []

    db = tmp / "concurrency-serial.db"
    started = time.perf_counter()
    with SqliteKernel(db) as store:
        for paper in papers:
            attach_paper(store, paper, session_id="serial")
    serial_ms = (time.perf_counter() - started) * 1000
    results.append(
        Result(
            "concurrency",
            "serial attach (baseline)",
            "us/op",
            [serial_ms * 1000 / total],
            {"ops": total, "wall_ms": serial_ms},
        )
    )

    db = tmp / "concurrency-shared.db"
    errors: list[str] = []
    barrier = threading.Barrier(thread_count)
    with SqliteKernel(db) as store:

        def worker(thread_id: int) -> None:
            barrier.wait()
            try:
                for index in range(per_thread):
                    attach_paper(
                        store,
                        make_paper(thread_id * per_thread + index),
                        session_id=f"t{thread_id}",
                    )
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=worker, args=(index,)) for index in range(thread_count)]
        started = time.perf_counter()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        shared_ms = (time.perf_counter() - started) * 1000
    results.append(
        Result(
            "concurrency",
            "4 threads, one shared kernel",
            "us/op",
            [shared_ms * 1000 / total],
            {
                "ops": total,
                "wall_ms": shared_ms,
                "errors": len(errors),
                "error_samples": errors[:3],
                "speedup_vs_serial": serial_ms / shared_ms if shared_ms else 0,
            },
        )
    )

    db = tmp / "concurrency-separate.db"
    separate_errors: list[str] = []
    barrier = threading.Barrier(thread_count)
    started = time.perf_counter()

    def separate_worker(thread_id: int) -> None:
        barrier.wait()
        try:
            with SqliteKernel(db) as store:
                for index in range(per_thread):
                    attach_paper(
                        store,
                        make_paper(thread_id * per_thread + index),
                        session_id=f"s{thread_id}",
                    )
        except Exception as exc:
            separate_errors.append(f"{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=separate_worker, args=(index,)) for index in range(thread_count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    separate_ms = (time.perf_counter() - started) * 1000
    results.append(
        Result(
            "concurrency",
            "4 threads, separate kernels (WAL)",
            "us/op",
            [separate_ms * 1000 / total],
            {
                "ops": total,
                "wall_ms": separate_ms,
                "errors": len(separate_errors),
                "error_samples": separate_errors[:3],
                "speedup_vs_serial": serial_ms / separate_ms if separate_ms else 0,
            },
        )
    )

    prewarmed_db = tmp / "concurrency-prewarmed.db"
    with SqliteKernel(prewarmed_db):
        pass
    prewarmed_errors: list[str] = []
    barrier = threading.Barrier(thread_count)
    started = time.perf_counter()

    def prewarmed_worker(thread_id: int) -> None:
        barrier.wait()
        try:
            with SqliteKernel(prewarmed_db) as store:
                for index in range(per_thread):
                    attach_paper(
                        store,
                        make_paper(thread_id * per_thread + index),
                        session_id=f"p{thread_id}",
                    )
        except Exception as exc:
            prewarmed_errors.append(f"{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=prewarmed_worker, args=(index,)) for index in range(thread_count)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    prewarmed_ms = (time.perf_counter() - started) * 1000
    results.append(
        Result(
            "concurrency",
            "4 threads, separate kernels (pre-warmed DB)",
            "us/op",
            [prewarmed_ms * 1000 / total],
            {
                "ops": total,
                "wall_ms": prewarmed_ms,
                "errors": len(prewarmed_errors),
                "error_samples": prewarmed_errors[:3],
                "speedup_vs_serial": serial_ms / prewarmed_ms if prewarmed_ms else 0,
            },
        )
    )
    return results


# -- scenario: optimisation prototypes ---------------------------------


class MemoArtifactStore:
    """A prototype: cache artifact text per digest inside one process."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self._texts: dict[str, str] = {}

    def put(self, text: str) -> Any:
        return self._inner.put(text)

    def get(self, sha256: str) -> str:
        if sha256 not in self._texts:
            self._texts[sha256] = self._inner.get(sha256)
        return self._texts[sha256]

    def has(self, sha256: str) -> bool:
        return self._inner.has(sha256)


def scenario_prototypes(tmp: Path, quick: bool) -> list[Result]:
    results: list[Result] = []
    durability_papers = [make_paper(index) for index in range(1000)]

    def attach_default(store: SqliteKernel) -> None:
        for paper in durability_papers:
            attach_paper(store, paper, session_id="bench")

    def attach_normal(store: SqliteKernel) -> None:
        with store.locked() as connection:
            connection.execute("PRAGMA synchronous=NORMAL")
        for paper in durability_papers:
            attach_paper(store, paper, session_id="bench")

    results.append(
        measure_build(
            "prototype",
            "attach 1000 papers (synchronous=FULL, default)",
            tmp,
            attach_default,
            len(durability_papers),
            repeat=2,
        )
    )
    results.append(
        measure_build(
            "prototype",
            "attach 1000 papers (synchronous=NORMAL)",
            tmp,
            attach_normal,
            len(durability_papers),
            repeat=2,
        )
    )

    entries = [make_cache_entry(index) for index in range(5000)]

    def fill_per_item() -> None:
        path = tmp / "proto-cache-per-item.db"
        if path.exists():
            path.unlink()
        with HttpCache(path) as cache:
            for entry in entries:
                cache.put(entry)

    def fill_batch() -> None:
        path = tmp / "proto-cache-batch.db"
        if path.exists():
            path.unlink()
        with HttpCache(path) as cache:
            for start in range(0, len(entries), 500):
                cache.put_many(entries[start : start + 500])

    results.append(
        measure_batch("prototype", "cache fill per item", fill_per_item, len(entries), repeat=2)
    )
    results.append(
        measure_batch(
            "prototype", "cache fill put_many (500/batch)", fill_batch, len(entries), repeat=2
        )
    )

    text = make_text(48000, seed=123)
    papers_for_cite = 50 if quick else 100
    claims_per_paper = 10
    artifacts = FileArtifactStore(tmp / "prototype-cite-artifacts")
    db = tmp / "prototype-cite.db"
    with SqliteKernel(db) as store:
        paper_ids: list[str] = []
        for index in range(papers_for_cite):
            paper_ids.append(
                attach_paper(
                    store,
                    Paper(
                        title=f"Cite paper {index}",
                        authors=("Doe J",),
                        year=2024,
                        doi=f"10.5555/cite.{index}",
                        source="openalex",
                    ),
                    session_id="bench",
                    artifact_store=artifacts,
                    artifact_text=text,
                )
            )
        claim_ids: list[str] = []
        for index in range(papers_for_cite * claims_per_paper):
            start = (index * 53) % (len(text) - 60)
            claim_ids.append(
                attach_claim(
                    store,
                    make_claim(paper_ids[index % len(paper_ids)], text, start),
                    session_id="bench",
                    artifact_store=artifacts,
                )
            )
        hypothesis = create_hypothesis(store, "Citecheck prototype", session_id="bench")
        for claim_id in claim_ids:
            add_evidence(
                store,
                hypothesis,
                claim_id,
                relation="supports",
                justification="benchmark fixture",
                session_id="bench",
            )

        results.append(
            measure(
                "prototype",
                f"citecheck {len(claim_ids)} edges (no artifact store)",
                lambda: citecheck(store, hypothesis),
                repeat=3,
            )
        )
        results.append(
            measure(
                "prototype",
                f"citecheck {len(claim_ids)} edges (file artifact store)",
                lambda: citecheck(store, hypothesis, artifact_store=artifacts),
                repeat=3,
            )
        )
        memo = MemoArtifactStore(artifacts)
        results.append(
            measure(
                "prototype",
                f"citecheck {len(claim_ids)} edges (memoized artifacts, warm)",
                lambda: citecheck(store, hypothesis, artifact_store=memo),
                repeat=3,
            )
        )
    return results


# -- runner ------------------------------------------------------------


SCENARIOS: dict[str, Callable[[Path, bool], list[Result]]] = {
    "core": scenario_core_writes,
    "read": scenario_read_paths,
    "jats": scenario_jats,
    "cache": scenario_cache,
    "pipeline": scenario_pipeline,
    "retraction": scenario_retraction,
    "concurrency": scenario_concurrency,
    "prototypes": scenario_prototypes,
}


def print_results(results: list[Result]) -> None:
    current = None
    for result in results:
        if result.scenario != current:
            current = result.scenario
            print(f"\n## {current}")
            print(f"{'metric':<48} {'median':>12} {'p95':>12} {'n':>3}  meta")
        summary = result.summary()
        meta = {
            key: value
            for key, value in summary.items()
            if key not in {"scenario", "name", "unit", "n", "min", "median", "mean", "p95", "max"}
        }
        meta_text = " ".join(f"{key}={value}" for key, value in meta.items())
        print(
            f"{summary['name']:<48} {summary['median']:>12.3f} {summary['p95']:>12.3f}"
            f" {summary['n']:>3}  {meta_text}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproducible lise benchmarks")
    scale = parser.add_mutually_exclusive_group()
    scale.add_argument("--quick", action="store_true", help="small datasets (default)")
    scale.add_argument("--full", action="store_true", help="corpus-scale datasets")
    parser.add_argument(
        "--only", action="append", choices=sorted(SCENARIOS), help="run one scenario"
    )
    parser.add_argument("--json", type=Path, help="write raw results as JSON")
    parser.add_argument("--profile", choices=sorted(SCENARIOS), help="cProfile one scenario")
    parser.add_argument("--real-jats", type=Path, help="real EPMC JATS file to parse")
    args = parser.parse_args(argv)
    quick = not args.full
    selected = args.only or list(SCENARIOS)
    meta = scenario_meta()
    print("lise benchmark")
    for key, value in meta.items():
        print(f"  {key}: {value}")
    print(f"  mode: {'quick' if quick else 'full'}")

    with tempfile.TemporaryDirectory(prefix="lise-bench-") as directory:
        tmp = Path(directory)
        if args.profile:
            scenario = SCENARIOS[args.profile]
            profiler = cProfile.Profile()
            profiler.enable()
            if args.profile == "jats":
                scenario(tmp, quick, args.real_jats)  # type: ignore[call-arg]
            else:
                scenario(tmp, quick)
            profiler.disable()
            stream = io.StringIO()
            pstats.Stats(profiler, stream=stream).sort_stats("cumulative").print_stats(25)
            print(stream.getvalue())
            return 0
        results: list[Result] = []
        for name in selected:
            scenario = SCENARIOS[name]
            print(f"\nrunning {name} ...")
            if name == "jats":
                results.extend(scenario(tmp, quick, args.real_jats))  # type: ignore[call-arg]
            else:
                results.extend(scenario(tmp, quick))
    print_results(results)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "env": meta,
                    "mode": "quick" if quick else "full",
                    "results": [result.summary() for result in results],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\nwrote {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
