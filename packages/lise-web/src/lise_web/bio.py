"""The real lise_bio provider, wired to the frozen Заход 5 names.

lise_web must not crash when the bio package is still a scaffold (parallel
Заход 5). The imports are lazy and every failure degrades to an honest
`enabled=False` snapshot; the traceback stays in the server log.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore
from lise_web.services import BioSnapshot

__all__ = ["DynamicBioProvider", "RealBioProvider"]

_LOG = logging.getLogger("lise_web.bio")


@dataclass(frozen=True)
class _BioTransport:
    """What the bus needs to enrich a fixed set of CURIEs from frozen fixtures."""

    bus_factory: Any
    transport_factory: Any
    root_factory: Any
    auditor_factory: Any


def _load_bio() -> _BioTransport | None:
    """Resolve the frozen public names only when lise_bio is actually present."""
    try:
        from lise_bio import BioDbBus, DbFact, PreWetLabAuditor, WetLabRiskFlag
        from lise_bio.transport import DirectoryTransport, fixture_root
    except (ImportError, AttributeError) as exc:
        _LOG.info("lise_bio is not available yet: %s", type(exc).__name__)
        return None
    # Keep the two value types referenced so a partial scaffold cannot pass.
    del DbFact, WetLabRiskFlag
    return _BioTransport(
        bus_factory=BioDbBus,
        transport_factory=DirectoryTransport,
        root_factory=fixture_root,
        auditor_factory=PreWetLabAuditor,
    )


class RealBioProvider:
    """Facts and flags from the frozen open-DB fixtures, or disabled cleanly."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        curies: tuple[str, ...],
        *,
        target_organism: str = "NCBITaxon:9606",
        topic_id: str | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._curies = tuple(curies)
        self._target_organism = target_organism
        self._topic_id = topic_id
        self._transport = _load_bio()
        self._bus: Any = None

    def snapshot(self, *, paper_ids: Sequence[str] = (), run_id: str | None = None) -> BioSnapshot:
        del paper_ids, run_id
        transport = self._transport
        if transport is None:
            return BioSnapshot(enabled=False, curies=self._curies)
        try:
            if self._bus is None:
                self._bus = transport.bus_factory(
                    transport=transport.transport_factory(transport.root_factory()),
                    artifact_store=self._artifacts,
                )
            facts = tuple(self._bus.enrich_entities(list(self._curies)))
            auditor = transport.auditor_factory()
            flags = tuple(
                auditor.audit(
                    self._store,
                    topic_id=self._topic_id,
                    target_organism=self._target_organism,
                    db_facts=facts,
                )
            )
            return BioSnapshot(
                enabled=True,
                curies=self._curies,
                facts=tuple(dict(fact.as_dict()) for fact in facts),
                flags=tuple(dict(flag.as_dict()) for flag in flags),
            )
        except Exception:
            _LOG.exception("lise_bio enrichment failed; serving disabled state")
            return BioSnapshot(enabled=False, curies=self._curies)


@dataclass
class DynamicBioProvider:
    """Facts and flags for the CURIEs a run actually mentions.

    The demo provider answers a fixed list; this one reads the run's claims,
    follows their "mentions" edges to the entity nodes, and enriches only the
    CURIEs it finds. A source that cannot answer one CURIE (unsupported live
    database, upstream timeout, bad record) is reported in skipped instead of
    failing the whole snapshot: the literary matrix must survive a dead
    external database.
    """

    store: LiseStore
    artifacts: ArtifactStore
    transport: Any = None
    target_organism: str = "NCBITaxon:9606"
    _bus: Any = field(default=None, repr=False)
    _bio: Any = field(default=None, repr=False)

    def _load(self) -> Any:
        if self._bio is None:
            self._bio = _load_bio()
        return self._bio

    def _bus_or_none(self) -> Any:
        if self._bus is not None:
            return self._bus
        bio = self._load()
        if bio is None:
            return None
        transport = self.transport
        if transport is None:
            transport = bio.transport_factory(bio.root_factory())
        self._bus = bio.bus_factory(transport=transport, artifact_store=self.artifacts)
        return self._bus

    def _pool(self, paper_ids: Sequence[str], run_id: str | None) -> tuple[str, ...]:
        """The run's papers: its explicit pool plus the papers its claims name."""
        ids = list(paper_ids)
        if run_id:
            with self.store.locked() as conn:
                rows = conn.execute(
                    "SELECT DISTINCT json_extract(payload, '$.paper_id') AS paper_id"
                    " FROM corpus_entities WHERE kind = 'claim'"
                    " AND json_extract(payload, '$.lineage.run_id') = ?",
                    (run_id,),
                ).fetchall()
            ids.extend(str(row["paper_id"]) for row in rows if row["paper_id"])
        return tuple(dict.fromkeys(str(paper_id) for paper_id in ids))

    def curies_for(self, paper_ids: Sequence[str], run_id: str | None = None) -> tuple[str, ...]:
        """Every CURIE a claim of the pool mentions, in first-seen order."""
        corpus = self.store.corpus()
        found: list[str] = []
        for paper_id in self._pool(paper_ids, run_id):
            for claim in corpus.claims_of(paper_id, limit=1000):
                for link in corpus.links_of(claim.id, rel="mentions"):
                    entity = corpus.get(link.dst_id)
                    if entity is None:
                        continue
                    curie = str(entity.payload.get("curie") or "")
                    if curie and curie not in found:
                        found.append(curie)
        return tuple(found)

    def snapshot(self, *, paper_ids: Sequence[str] = (), run_id: str | None = None) -> BioSnapshot:
        pool = self._pool(paper_ids, run_id)
        curies = self.curies_for(pool)
        if not curies:
            return BioSnapshot(enabled=True, curies=())
        bio = self._load()
        bus = self._bus_or_none()
        if bio is None or bus is None:
            return BioSnapshot(enabled=False, curies=curies)
        supports = getattr(self.transport, "supports", None)
        has_fallback = getattr(self.transport, "has_fallback", None)
        fallback_available = bool(callable(has_fallback) and has_fallback())
        facts: list[Any] = []
        skipped: list[dict[str, Any]] = []
        groups: dict[str, list[str]] = {}
        for curie in curies:
            if callable(supports) and not supports(curie) and not fallback_available:
                skipped.append({"curie": curie, "reason": "unsupported_source"})
                continue
            groups.setdefault(curie.split(":", 1)[0], []).append(curie)
        for prefix, group in groups.items():
            try:
                facts.extend(bus.enrich_entities(group))
            except Exception as exc:  # one dead source must not kill the snapshot
                _LOG.warning("bio enrichment failed for %s: %s", prefix, exc)
                skipped.extend({"curie": curie, "reason": type(exc).__name__} for curie in group)
        flags: tuple[Any, ...] = ()
        try:
            auditor = bio.auditor_factory()
            flags = tuple(
                auditor.audit(
                    self.store,
                    target_organism=self.target_organism,
                    db_facts=tuple(facts),
                    # The same pool the CURIEs came from: an empty pool means an
                    # empty audit, never a corpus-wide one.
                    paper_ids=pool,
                )
            )
        except Exception:
            _LOG.exception("wet-lab audit failed; serving facts without flags")
        served = tuple(c for c in curies if c not in {item["curie"] for item in skipped})
        return BioSnapshot(
            enabled=True,
            curies=served,
            facts=tuple(dict(fact.as_dict()) for fact in facts),
            flags=tuple(dict(flag.as_dict()) for flag in flags),
            skipped=tuple(skipped),
        )
