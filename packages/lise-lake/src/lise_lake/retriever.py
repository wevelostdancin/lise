"""Hybrid retrieval over the local lake: BM25, binary dense, snowball, RRF."""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lise.models import ValidationError
from lise_lake.embedder import QueryEmbedder
from lise_lake.snowball import co_citation_snowball
from lise_lake.store import LakeStore, quantize
from lise_ontology.grounder import OntologyGrounder

__all__ = ["RRF_K", "CandidateWork", "LakeRetrievalResult", "LakeRetriever"]

#: Reciprocal Rank Fusion constant from the platform spec.
RRF_K = 60
#: How many top hits become the seed set of one snowballing step.
SEED_SIZE = 20
#: How many fused ids one hydration round fetches.
_HYDRATE_CHUNK = 1_000

_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_RRF_WEIGHTS: Mapping[str, float] = {"bm25": 1.0, "dense": 1.0, "snowball": 0.5}


@dataclass(frozen=True)
class CandidateWork:
    """One retrieved work with the provenance of why it was retrieved."""

    work_id: str
    identifiers: Mapping[str, str]
    title: str
    abstract: str
    year: int | None
    published_day: str
    is_oa: bool
    license: str
    is_retracted: bool
    cited_by_count: int
    best_quartile_rank: str
    oa_body_uri: str
    retrieval_sources: tuple[str, ...]
    rrf_score: float


@dataclass(frozen=True)
class LakeRetrievalResult:
    """Candidates, the retracted works pulled out of them, and per-source stats."""

    candidates: tuple[CandidateWork, ...]
    excluded_retracted: tuple[CandidateWork, ...]
    stats: Mapping[str, int]


def _candidate(row: Mapping[str, Any], sources: Iterable[str], score: float) -> CandidateWork:
    identifiers = {
        scheme: str(row[column])
        for scheme, column in (
            ("doi", "doi"),
            ("pmid", "pmid"),
            ("pmcid", "pmcid"),
            ("arxiv", "arxiv_id"),
        )
        if row.get(column)
    }
    return CandidateWork(
        work_id=str(row["work_id"]),
        identifiers=identifiers,
        title=str(row.get("title") or ""),
        abstract=str(row.get("abstract") or ""),
        year=None if row.get("year") is None else int(row["year"]),
        published_day=str(row.get("published_day") or ""),
        is_oa=bool(row.get("is_oa")),
        license=str(row.get("license") or ""),
        is_retracted=bool(row.get("is_retracted")),
        cited_by_count=int(row.get("cited_by_count") or 0),
        best_quartile_rank=str(row.get("best_quartile_rank") or ""),
        oa_body_uri=str(row.get("oa_body_uri") or ""),
        retrieval_sources=tuple(sorted(sources)),
        rrf_score=score,
    )


class LakeRetriever:
    """Answer one query from the local lake; never touches the network."""

    def __init__(
        self,
        store: LakeStore,
        *,
        grounder: OntologyGrounder | None = None,
        embedder: QueryEmbedder | None = None,
    ) -> None:
        self._store = store
        self._grounder = grounder
        self._embedder = embedder

    def search(
        self,
        query: str,
        *,
        limit: int = 2000,
        year_from: int | None = None,
        year_to: int | None = None,
        snowball_hops: int = 1,
        query_vector: Sequence[float] | None = None,
    ) -> LakeRetrievalResult:
        """Run BM25 + dense + snowball and fuse the rankings with RRF.

        Args:
            query: The researcher's words; tokens are OR-joined and expanded
                through the ontology grounder when one was supplied.
            limit: How many candidates to return.
            year_from: Earliest publication year, inclusive.
            year_to: Latest publication year, inclusive.
            snowball_hops: Citation-graph hops from the seed set; 0 disables it.
            query_vector: A dense query embedding. It is sign-quantized like
                the stored vectors; without it the dense ranker is skipped.
                When it is omitted and an embedder was supplied, the embedder
                computes it from the query text, so a caller never has to know
                the index's dimensions or model.
        """
        if not query.strip():
            raise ValidationError(f"query {query!r} has no searchable term")
        if limit <= 0:
            raise ValidationError("limit must be positive")
        if query_vector is None and self._embedder is not None:
            query_vector = self._embedder.embed_query(query)
        terms = self._expanded_terms(query)
        pool = max(limit * 2, 100)
        lexical = self._store.search_terms(
            terms,
            require_all=False,
            limit=pool,
            year_from=year_from,
            year_to=year_to,
        )
        # The dense ranker scans every vector, so it only has to keep as many
        # ids as the answer can hold; the lexical pool stays wider for snowball.
        dense = self._dense_ranking(query_vector, limit) if query_vector else []
        rankings: list[tuple[str, list[str]]] = [
            ("bm25", [work_id for work_id, _score in lexical]),
            ("dense", [work_id for work_id, _score in dense]),
        ]
        if snowball_hops > 0:
            seeds = [work_id for work_id, _score in lexical[:SEED_SIZE]]
            seeds.extend(work_id for work_id, _score in dense[:SEED_SIZE])
            snowball = co_citation_snowball(
                self._store, self._live_seeds(seeds), hops=snowball_hops, limit=pool
            )
            rankings.append(("snowball", [work_id for work_id, _hits in snowball]))
        scores: dict[str, float] = {}
        sources: dict[str, set[str]] = {}
        for name, ranked in rankings:
            # A graph-only expansion must not outrank a direct lexical hit at
            # the same rank, so snowballing carries half weight in the fusion.
            weight = _RRF_WEIGHTS[name]
            for rank, work_id in enumerate(ranked):
                scores[work_id] = scores.get(work_id, 0.0) + weight / (RRF_K + rank + 1)
                sources.setdefault(work_id, set()).add(name)
        ordered = sorted(scores, key=lambda work_id: (-scores[work_id], work_id))
        candidates: list[CandidateWork] = []
        excluded: list[CandidateWork] = []
        # Hydrate in chunks: the answer stops growing at the limit, but every
        # remaining fused id is still classified, because a retracted work
        # ranked below the cut must still reach the exclusion log.
        for start in range(0, len(ordered), _HYDRATE_CHUNK):
            chunk = ordered[start : start + _HYDRATE_CHUNK]
            rows = self._store.get_many(chunk)
            for work_id in chunk:
                row = rows.get(work_id)
                if row is None:
                    continue
                if row.get("is_retracted"):
                    excluded.append(_candidate(row, sources[work_id], round(scores[work_id], 6)))
                    continue
                if len(candidates) >= limit:
                    continue
                candidate = _candidate(row, sources[work_id], round(scores[work_id], 6))
                year = candidate.year
                if year_from is not None and (year is None or year < year_from):
                    continue
                if year_to is not None and (year is None or year > year_to):
                    continue
                candidates.append(candidate)
        stats = {
            "bm25": len(lexical),
            "dense": len(dense),
            "snowball": sum(1 for names in sources.values() if "snowball" in names),
            "candidates": len(candidates),
            "excluded_retracted": len(excluded),
        }
        return LakeRetrievalResult(
            candidates=tuple(candidates),
            excluded_retracted=tuple(excluded),
            stats=stats,
        )

    def _live_seeds(self, seeds: Sequence[str]) -> list[str]:
        """Drop retracted works from the snowball seeds; they must not propagate."""
        unique = list(dict.fromkeys(seed for seed in seeds if seed))
        if not unique:
            return []
        rows = self._store.get_many(unique)
        return [seed for seed in unique if not rows.get(seed, {}).get("is_retracted")]

    def _expanded_terms(self, query: str) -> list[str]:
        terms = _TOKEN.findall(query)
        if not terms:
            raise ValidationError(f"query {query!r} has no searchable term")
        expanded = list(terms)
        if self._grounder is not None:
            for term in terms:
                result = self._grounder.ground(term)
                if result.status == "matched" and result.label:
                    expanded.extend(_TOKEN.findall(result.label))
        return list(dict.fromkeys(expanded))

    def _dense_ranking(self, query_vector: Sequence[float], limit: int) -> list[tuple[str, float]]:
        dims = len(query_vector)
        if dims == 0:
            return []
        items = self._store.dense_items(dims)
        if not items:
            stored = self._store.vectors()
            if stored:
                sizes = sorted({vector.dims for vector in stored.values()})
                raise ValidationError(
                    f"query vector has {dims} dimensions; the lake stores {sizes}"
                )
            return []
        query_bits = quantize(query_vector)
        # The whole index is scanned (that is what dense retrieval means), but
        # only a heap of the best ids is built: sorting 100k distances would
        # cost more than the answer is worth.
        best = heapq.nsmallest(
            limit,
            (((bits ^ query_bits).bit_count(), work_id) for bits, work_id in items),
        )
        return [(work_id, float(-distance)) for distance, work_id in best]
