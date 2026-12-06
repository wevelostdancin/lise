"""The real lise_bio provider, wired to the frozen Заход 5 names.

lise_web must not crash when the bio package is still a scaffold (parallel
Заход 5). The imports are lazy and every failure degrades to an honest
`enabled=False` snapshot; the traceback stays in the server log.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore
from lise_web.services import BioSnapshot

__all__ = ["RealBioProvider"]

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

    def snapshot(self) -> BioSnapshot:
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
