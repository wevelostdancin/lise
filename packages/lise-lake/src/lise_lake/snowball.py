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
    if limit <= 0:
        return []
    counts: Counter[str] = Counter()
    seen = {str(seed) for seed in seeds if seed}
    frontier = sorted(seen)
    for _ in range(max(1, hops)):
        if not frontier:
            break
        neighbours: list[tuple[str, int]] = []
        neighbours.extend(store.ancestors_of(frontier, limit=limit * 4))
        neighbours.extend(store.descendants_of(frontier, limit=limit * 4))
        next_frontier: list[str] = []
        for work_id, hits in neighbours:
            if work_id in seen:
                continue
            counts[work_id] += hits
            next_frontier.append(work_id)
        seen.update(next_frontier)
        frontier = sorted(dict.fromkeys(next_frontier))[:limit]
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
