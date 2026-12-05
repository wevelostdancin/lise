"""Co-citation snowballing: walk the citation graph from a seed set.

A 1985 paper that never says "ketogenic" is still the ancestor two modern
papers both cite. One hop in each direction finds those shared ancestors and
the works that cite the seed core; repeated hops widen the frontier.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from lise_lake.store import LakeStore

__all__ = ["co_citation_snowball"]


def co_citation_snowball(
    store: LakeStore,
    seeds: Sequence[str],
    *,
    hops: int = 1,
    limit: int = 200,
) -> list[tuple[str, int]]:
    """Rank works by how often the frontier cites them or is cited by them."""
    if hops <= 0 or limit <= 0:
        return []
    counts: Counter[str] = Counter()
    seen = {str(seed) for seed in seeds if seed}
    frontier = sorted(seen)
    for _ in range(hops):
        if not frontier:
            break
        neighbours: list[tuple[str, int]] = []
        neighbours.extend(store.ancestors_of(frontier, limit=limit * 4))
        neighbours.extend(store.descendants_of(frontier, limit=limit * 4))
        round_counts: Counter[str] = Counter()
        for work_id, hits in neighbours:
            if work_id in seen:
                continue
            round_counts[work_id] += hits
        if not round_counts:
            break
        seen.update(round_counts)
        counts.update(round_counts)
        # A wide frontier is cut by co-citation hits, not alphabetically.
        frontier = [
            work_id
            for work_id, _hits in sorted(
                round_counts.items(), key=lambda item: (-item[1], item[0])
            )[:limit]
        ]
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
