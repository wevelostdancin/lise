"""Benchmark the lake at 100k works: BM25 + dense + snowball + RRF, 5 runs.

Builds a deterministic synthetic lake once, then times the full retrieval cycle
the platform promises to keep under 200 ms. Exits non-zero when it is slower.

The corpus is selective on purpose: 1 000 themes with disjoint vocabularies, so
a query matches a realistic few hundred works instead of every row (a query
that matches the whole lake measures the sorter, not the retriever).

Run directly for an honest number (no uv overhead):
    .venv/bin/python bench/platform/lake_bench.py
    .venv/bin/python bench/platform/lake_bench.py --works 5000 --runs 5
"""

from __future__ import annotations

import argparse
import hashlib
import statistics
import sys
import tempfile
import time
from pathlib import Path

from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore

WORKS = 100_000
DIMS = 384
THEMES = 1_000
CITATIONS_PER_WORK = 3
RUNS = 5
LIMIT = 2_000
BROAD_TERMS = 300
BUDGET_MS = 200.0


def _positive_int(value: str) -> int:
    """Argparse type for a strictly positive integer (no bool-ish shortcuts)."""
    if not isinstance(value, str):
        raise argparse.ArgumentTypeError(f"must be a positive integer: {value!r}")
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be a positive integer: {value!r}") from None
    if number <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive integer: {value!r}")
    return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI flags; defaults keep the direct 100k / 5-run benchmark."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--works", type=_positive_int, default=WORKS)
    parser.add_argument("--runs", type=_positive_int, default=RUNS)
    return parser.parse_args(argv)


def _digest_int(text: str, modulus: int) -> int:
    return int(hashlib.sha256(text.encode()).hexdigest()[:16], 16) % modulus


def _theme_of(index: int) -> int:
    return _digest_int(f"theme:{index}", THEMES)


def _theme_words(theme: int) -> list[str]:
    return [f"term{theme}x{slot}" for slot in range(8)]


def _work_row(index: int) -> dict[str, object]:
    words = _theme_words(_theme_of(index))
    title = " ".join(words[_digest_int(f"t:{index}:{slot}", len(words))] for slot in range(6))
    abstract = " ".join(
        [
            *(words[_digest_int(f"a:{index}:{slot}", len(words))] for slot in range(12)),
            *(f"common{_digest_int(f'c:{index}:{slot}', 5000)}" for slot in range(18)),
        ]
    )
    return {
        "work_id": f"W{index}",
        "doi": f"10.1000/bench-{index}",
        "title": title,
        "abstract": abstract,
        "year": 1960 + _digest_int(f"y:{index}", 64),
        "published_day": f"{1960 + _digest_int(f'y:{index}', 64)}-01-01",
        "is_oa": True,
        "license": "cc-by",
        "is_retracted": _digest_int(f"r:{index}", 500) == 0,
        "cited_by_count": _digest_int(f"c:{index}", 500),
    }


def _vector(index: int) -> list[float]:
    raw = hashlib.shake_256(f"v:{index}".encode()).digest(DIMS // 8)
    value = int.from_bytes(raw, "little")
    return [1.0 if (value >> slot) & 1 else -1.0 for slot in range(DIMS)]


def _vector_bits(index: int) -> int:
    raw = hashlib.shake_256(f"v:{index}".encode()).digest(DIMS // 8)
    return int.from_bytes(raw, "little")


def build(path: Path, works: int) -> LakeStore:
    store = LakeStore(path)
    batch: list[dict[str, object]] = []
    for index in range(works):
        batch.append(_work_row(index))
        if len(batch) >= 2_000:
            store.upsert_works(batch)
            batch.clear()
    if batch:
        store.upsert_works(batch)
    store.upsert_vectors(
        (f"W{index}", [float(bit) for bit in _bits_to_floats(_vector_bits(index))])
        for index in range(works)
    )
    edges: list[tuple[str, str]] = []
    for index in range(works):
        for slot in range(CITATIONS_PER_WORK):
            cited = _digest_int(f"edge:{index}:{slot}", index) if index else 0
            if cited != index:
                edges.append((f"W{index}", f"W{cited}"))
    store.add_citations(edges)
    return store


def _bits_to_floats(bits: int) -> list[int]:
    return [1 if (bits >> slot) & 1 else -1 for slot in range(DIMS)]


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    query = " ".join(_theme_words(0)[:3])
    broad_query = " ".join(_theme_words(theme)[0] for theme in range(BROAD_TERMS))
    with tempfile.TemporaryDirectory() as tmp:
        started = time.perf_counter()
        store = build(Path(tmp) / "lake.db", args.works)
        built = time.perf_counter() - started
        counts = store.counts()
        retriever = LakeRetriever(store)
        query_vector = _vector(0)
        # The first search pays for the lazy vector load; a median alone would
        # hide that a cold process is slower than a warm one.
        started = time.perf_counter()
        cold = retriever.search(query, limit=LIMIT, query_vector=query_vector)
        cold_ms = (time.perf_counter() - started) * 1_000
        durations: list[float] = []
        for _ in range(args.runs):
            started = time.perf_counter()
            result = retriever.search(
                query, limit=LIMIT, year_from=1960, snowball_hops=1, query_vector=query_vector
            )
            durations.append((time.perf_counter() - started) * 1_000)
        started = time.perf_counter()
        broad = retriever.search(
            broad_query, limit=LIMIT, snowball_hops=1, query_vector=query_vector
        )
        broad_ms = (time.perf_counter() - started) * 1_000
        store.close()
    durations.sort()
    median = statistics.median(durations)
    worst = max(median, cold_ms, broad_ms)
    print(
        f"works={counts['works']} citations={counts['citations']} vectors={counts['vectors']}"
        f" build_s={built:.1f}"
    )
    print(
        f"candidates={len(result.candidates)} excluded_retracted={len(result.excluded_retracted)}"
        f" stats={dict(result.stats)} cold_candidates={len(cold.candidates)}"
        f" broad_candidates={len(broad.candidates)} broad_stats={dict(broad.stats)}"
    )
    print(
        f"median {median:.1f} ms [{durations[0]:.1f}..{durations[-1]:.1f}] over {args.runs} runs;"
        f" cold {cold_ms:.1f} ms; broad({BROAD_TERMS} terms) {broad_ms:.1f} ms;"
        f" budget {BUDGET_MS:.0f} ms"
    )
    return 0 if worst < BUDGET_MS else 1


if __name__ == "__main__":
    sys.exit(main())
