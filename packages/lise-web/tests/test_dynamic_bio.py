"""DynamicBioProvider: CURIEs from the run, honest skips, scoped audit."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, canonical_payload
from lise.service import attach_claim, attach_paper
from lise_web.bio import DynamicBioProvider

TEXT = "Results: Nutlin-3a reduced cell viability in human MDM2 wild-type cells.\n"
QUOTE = "Nutlin-3a reduced cell viability"


def _corpus(
    tmp_path: Path, *, run_id: str = "web-1"
) -> tuple[SqliteKernel, InMemoryArtifactStore, str]:
    store = SqliteKernel(tmp_path / "web.db")
    artifacts = InMemoryArtifactStore()
    paper_id = attach_paper(
        store,
        Paper(title="MDM2 study", authors=("A",), year=2024, doi="10.1000/dyn-1"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    start = TEXT.index(QUOTE)
    claim_id = attach_claim(
        store,
        Claim(
            text="Nutlin-3a reduced viability",
            paper_id=paper_id,
            locator="Results",
            quote=QUOTE,
            quote_offsets=(start, start + len(QUOTE)),
            facets={
                "system": "human MDM2 wild-type cells",
                "intervention": "Nutlin-3a",
                "outcome": "cell viability",
                "outcome_class": "cell_growth",
                "direction": "decrease",
                "study_type": "in_vitro",
            },
        ),
        session_id="s1",
        artifact_store=artifacts,
        run_id=run_id,
    )
    entity_id = store.corpus().add_entity(
        "entity",
        canonical_payload(
            "entity",
            {"type": "protein", "label": "MDM2", "curie": "UniProt:Q00987", "source": "manual"},
        ),
        session_id="s1",
    )
    store.corpus().link(
        claim_id, entity_id, "mentions", justification="the claim names MDM2", source=paper_id
    )
    return store, artifacts, paper_id


@dataclass
class _Recorder:
    captured: list[Any]

    def audit(self, store, **kwargs):
        self.captured.append(kwargs)
        return ()


class _Bio:
    def __init__(self, auditor: _Recorder) -> None:
        self._auditor = auditor

    def auditor_factory(self) -> _Recorder:
        return self._auditor


class _Bus:
    def __init__(self, facts: tuple[Any, ...] = (), error: Exception | None = None) -> None:
        self._facts = facts
        self._error = error

    def enrich_entities(self, curies: list[str]):
        if self._error is not None:
            raise self._error
        return self._facts


def test_curies_come_from_the_runs_claims(tmp_path: Path) -> None:
    store, artifacts, _paper = _corpus(tmp_path)
    provider = DynamicBioProvider(store=store, artifacts=artifacts)
    assert provider.curies_for((), "web-1") == ("UNIPROT:Q00987",)
    assert provider.curies_for((), "other-run") == ()
    store.close()


def test_a_dead_source_is_reported_not_fatal(tmp_path: Path) -> None:
    store, artifacts, _paper = _corpus(tmp_path)
    provider = DynamicBioProvider(store=store, artifacts=artifacts)
    provider._bio = _Bio(_Recorder([]))
    provider._bus = _Bus(error=RuntimeError("upstream down"))

    snapshot = provider.snapshot(run_id="web-1")

    assert snapshot.enabled is True
    assert snapshot.facts == ()
    assert snapshot.curies == ()
    assert snapshot.skipped == ({"curie": "UNIPROT:Q00987", "reason": "RuntimeError"},)
    store.close()


def test_the_audit_receives_the_run_pool(tmp_path: Path) -> None:
    store, artifacts, paper_id = _corpus(tmp_path)
    recorder = _Recorder([])
    provider = DynamicBioProvider(store=store, artifacts=artifacts)
    provider._bio = _Bio(recorder)
    provider._bus = _Bus()

    provider.snapshot(run_id="web-1")

    assert recorder.captured
    assert recorder.captured[0]["paper_ids"] == (paper_id,)
    store.close()
