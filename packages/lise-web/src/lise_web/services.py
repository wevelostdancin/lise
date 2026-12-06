"""Wiring for the web read model: corpus, artifacts, swarm and bio provider.

The web layer owns no provenance logic of its own: it reads verified rows from
`lise`, asks `lise_swarm` to run a question, and asks a `BioProvider` for
facts and risk flags. Everything here is injectable so the tests run offline.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore
from lise_swarm.engine import ResearchSwarm

__all__ = ["BioProvider", "BioSnapshot", "FakeBioProvider", "WebServices"]


@dataclass(frozen=True)
class BioSnapshot:
    """The read-only payload behind `GET /api/runs/{id}/bio`.

    `enabled=False` is an honest state: the facts and flags are empty and the
    caller must not invent any. It is what a web build sees before the bio bus
    is available in the workspace.
    """

    enabled: bool = False
    curies: tuple[str, ...] = ()
    facts: tuple[dict[str, Any], ...] = ()
    flags: tuple[dict[str, Any], ...] = ()
    #: CURIEs an external source could not answer for, with the reason. A dead
    #: upstream must show as an honest status, never as "no risk found".
    skipped: tuple[dict[str, Any], ...] = ()

    def as_dict(self, *, target_organism: str) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "target_organism": target_organism,
            "curies": list(self.curies),
            "facts": [dict(item) for item in self.facts],
            "flags": [dict(item) for item in self.flags],
            "skipped": [dict(item) for item in self.skipped],
        }


class BioProvider(Protocol):
    """A source of biological facts and wet-lab risk flags for a run."""

    def snapshot(
        self, *, paper_ids: Sequence[str] = (), run_id: str | None = None
    ) -> BioSnapshot: ...


@dataclass(frozen=True)
class FakeBioProvider:
    """Deterministic in-memory provider; tests inject exactly what they assert."""

    enabled: bool = True
    curies: tuple[str, ...] = ()
    facts: tuple[dict[str, Any], ...] = ()
    flags: tuple[dict[str, Any], ...] = ()
    skipped: tuple[dict[str, Any], ...] = ()

    def snapshot(self, *, paper_ids: Sequence[str] = (), run_id: str | None = None) -> BioSnapshot:
        del paper_ids, run_id
        return BioSnapshot(
            enabled=self.enabled,
            curies=self.curies,
            facts=self.facts,
            flags=self.flags,
            skipped=self.skipped,
        )


@dataclass
class WebServices:
    """Everything the HTTP layer needs, assembled by the caller."""

    store: LiseStore
    artifacts: ArtifactStore
    swarm_factory: Callable[[], ResearchSwarm]
    demo: bool = False
    demo_question: str = ""
    demo_topic_id: str = ""
    demo_paper_ids: tuple[str, ...] = ()
    demo_bio_curies: tuple[str, ...] = ()
    target_organism: str = "NCBITaxon:9606"
    frontend_dist: Path | None = None
    #: What the deployment was started with; deep health reports it so a
    #: missing key is visible before the first run, not as a failed run.
    model_name: str = ""
    model_configured: bool = False
    lake_available: bool = False
    bio: BioProvider = field(default_factory=lambda: FakeBioProvider(enabled=False))
    #: The deployment's ontology grounder, if it has one. The matrix passes it to
    #: `build_verdict_proofs` so the provenance drawer can show the CURIE a facet
    #: resolved to. Typed loosely on purpose: `lise_web` joins `lise_ontology` in
    #: the dependency table when `lise-web serve` lands, not before.
    grounder: Any = None
    #: Seams for the researcher-owned import doors. None means the real stdlib
    #: transport and the lake's default parser; tests inject both.
    pdf_transport: Any = None
    pdf_parser: Any = None
