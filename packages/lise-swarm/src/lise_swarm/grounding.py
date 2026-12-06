"""Run-scoped ontology entities: only matched names become graph nodes.

The model never writes entities. This module reads the facet values of one
run's claims, resolves them against the local ontology and writes only the
unambiguous results through the run's single writer. A name that stays
ambiguous or unmatched is counted, never guessed at.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from lise.extract import MentionScope, extract_mentions
from lise.kernel import LiseStore
from lise.models import EntityNode
from lise.service import attach_entity
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.committer import SingleWriterCommitter

__all__ = ["EntityReport", "attach_run_entities"]


@dataclass(frozen=True)
class EntityReport:
    """What the run's entity pass added, with refusals counted honestly."""

    entities: int = 0
    mentions: int = 0
    skipped: int = 0


async def attach_run_entities(
    store: LiseStore,
    grounder: OntologyGrounder,
    *,
    run_id: str,
    session_id: str,
    paper_ids: Sequence[str],
    committer: SingleWriterCommitter,
    topic_id: str | None = None,
    limit: int = 200,
) -> EntityReport:
    """Ground the run's claim facets and link the new nodes to their claims.

    ``attach_entity`` is idempotent: a node that already exists is reused, so a
    second run over the same pool reports zero new entities and zero new
    mention edges. ``extract_mentions`` is scoped per paper because MentionScope
    accepts one paper at a time; summing the per-paper reports keeps the run's
    pool as the only source of evidence.
    """
    corpus = store.corpus()
    values: dict[str, None] = {}
    for paper_id in paper_ids:
        for claim in corpus.claims_of(paper_id, limit=limit):
            facets = claim.payload.get("facets")
            if not isinstance(facets, Mapping):
                continue
            for key in ("system", "intervention", "outcome"):
                value = facets.get(key)
                if isinstance(value, str) and value.strip():
                    values.setdefault(value.strip(), None)

    # New nodes are counted by the corpus delta after the writes: attach_entity
    # merges by CURIE, so two aliases of one term are one node, not two.
    before = corpus.count(kind="entity")
    skipped = 0
    for value in values:
        result = grounder.ground(value)
        if result.status != "matched" or not result.curie:
            skipped += 1
            continue
        node = EntityNode(
            type=result.entity_type or "concept",
            label=value,
            curie=result.curie,
            source="ontology",
        )
        await committer.submit(
            attach_entity,
            store,
            node,
            session_id=session_id,
            topic_id=topic_id,
            audit=f"ontology grounding {result.curie}",
            run_id=run_id,
        )

    mentions = 0
    for paper_id in paper_ids:
        report = await committer.submit(
            extract_mentions,
            store,
            MentionScope(paper_id=paper_id),
            run_id=run_id,
        )
        mentions += report.mentions_written
    entities = corpus.count(kind="entity") - before
    return EntityReport(entities=entities, mentions=mentions, skipped=skipped)
