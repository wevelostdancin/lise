"""The bridge from the pool catalogue to the corpus.

The catalogue says what exists, how good it is and whether a body is available;
the corpus holds the texts that were actually read. Nothing joined the two:
`pool-query` printed rows and `ingest` asked for identifiers by hand. This
module plans a fetch out of a catalogue slice and hands it to the existing
pipeline, which stays the only door into the corpus: every licence, retraction
and provenance rule is still decided there.

The catalogue is a hint, not an authority. A row marked open, clean and aimed at
a licence may have changed since the snapshot was built, so the plan only
decides *what to request*; the outcome of the request decides what enters.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from lise.ingest.pipeline import Ingestor, IngestPolicy
from lise.models import normalize_identifier
from lise.pool import Pool
from lise.store import CorpusStore

__all__ = [
    "PENDING",
    "HydrationCandidate",
    "HydrationQuery",
    "HydrationReport",
    "hydrate",
    "plan_hydration",
]

#: The candidate still has to be requested; every other status is final.
PENDING = "pending"

#: Identifier schemes in the order the bridge prefers them: a PMCID resolves to
#: a body the fastest, an OpenAlex id only to metadata.
_ROUTES: tuple[str, ...] = ("pmcid", "doi", "pmid", "openalex_id")


@dataclass(frozen=True)
class HydrationQuery:
    """Which catalogue rows to consider, in the catalogue's own vocabulary."""

    domain: str | None = None
    field: str | None = None
    #: The OpenAlex topic of a work, not the corpus research thread.
    work_topic: str | None = None
    quartile: tuple[str, ...] = ()
    year_from: int | None = None
    year_to: int | None = None
    has_full_text: bool | None = None
    license_open: bool | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True)
class HydrationCandidate:
    """One catalogue row, what the corpus knows about it, and what to request."""

    openalex_id: str
    title: str
    year: int
    doi: str | None = None
    pmid: str | None = None
    pmcid: str | None = None
    quartile: str | None = None
    has_full_text: bool = False
    is_retracted: bool = False
    status: str = PENDING
    #: The identifier handed to the pipeline, empty when the row has no route.
    identifier: str = ""
    paper_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """A JSON-friendly report row."""
        return {
            "openalex_id": self.openalex_id,
            "title": self.title,
            "year": self.year,
            "doi": self.doi,
            "pmid": self.pmid,
            "pmcid": self.pmcid,
            "quartile": self.quartile,
            "has_full_text": self.has_full_text,
            "is_retracted": self.is_retracted,
            "status": self.status,
            "identifier": self.identifier,
            "paper_id": self.paper_id,
        }


@dataclass(frozen=True)
class HydrationReport:
    """What one hydration run planned and what became of each candidate."""

    run_id: str
    candidates: tuple[HydrationCandidate, ...]
    full_texts: int = 0

    def counts(self) -> dict[str, int]:
        """Count candidates by status, with the planned total."""
        counts = {"planned": len(self.candidates)}
        for candidate in self.candidates:
            counts[candidate.status] = counts.get(candidate.status, 0) + 1
        return counts

    def as_dict(self) -> dict[str, Any]:
        """A JSON-friendly report."""
        return {
            "run_id": self.run_id,
            "counts": self.counts(),
            "full_texts": self.full_texts,
            "candidates": [candidate.as_dict() for candidate in self.candidates],
        }


def _identifiers(row: Mapping[str, Any]) -> dict[str, str]:
    """The identifiers of one catalogue row, as the corpus stores them."""
    found: dict[str, str] = {}
    for scheme in _ROUTES:
        value = row.get(scheme)
        if not isinstance(value, str):
            continue
        normalised = normalize_identifier(scheme, value)
        if normalised:
            found[scheme] = normalised
    return found


def _route(identifiers: Mapping[str, str]) -> str:
    """The best identifier to request, or "" when the row cannot be requested."""
    for scheme in _ROUTES:
        value = identifiers.get(scheme)
        if value:
            return f"{scheme}:{value}"
    return ""


def plan_hydration(
    pool: Pool,
    corpus: CorpusStore | None,
    query: HydrationQuery,
) -> tuple[HydrationCandidate, ...]:
    """Plan a fetch from a catalogue slice, skipping what the corpus has.

    With `corpus=None` every row is treated as unknown, which is what a dry run
    over a not-yet-created corpus needs: no database is opened to answer it.
    """
    rows = pool.query(
        domain=query.domain,
        field=query.field,
        work_topic=query.work_topic,
        quartile=query.quartile or None,
        year_from=query.year_from,
        year_to=query.year_to,
        has_full_text=query.has_full_text,
        license_open=query.license_open,
        limit=query.limit,
        offset=query.offset,
    )
    candidates: list[HydrationCandidate] = []
    for row in rows:
        identifiers = _identifiers(row)
        identifier = _route(identifiers)
        existing = corpus.resolve_paper(identifiers) if corpus is not None else None
        if bool(row.get("is_retracted")):
            status = "skipped_retracted"
        elif not identifier:
            status = "no_route"
        elif existing is not None:
            status = "known"
        else:
            status = PENDING
        candidates.append(
            HydrationCandidate(
                openalex_id=str(row.get("openalex_id") or ""),
                title=str(row.get("title") or ""),
                year=int(row.get("year") or 0),
                doi=row.get("doi"),
                pmid=row.get("pmid"),
                pmcid=row.get("pmcid"),
                quartile=row.get("quartile"),
                has_full_text=bool(row.get("has_full_text")),
                is_retracted=bool(row.get("is_retracted")),
                status=status,
                identifier=identifier if status in {PENDING, "known"} else "",
                paper_id=str(existing) if existing is not None else None,
            )
        )
    return tuple(candidates)


def hydrate(
    planned: Sequence[HydrationCandidate],
    *,
    ingestor: Ingestor,
    session_id: str,
    topic_id: str | None = None,
    policy: IngestPolicy | None = None,
) -> HydrationReport:
    """Request the pending candidates through the ingest pipeline.

    The pipeline returns one outcome per identifier; the candidate keeps that
    outcome verbatim, so a licence refusal, a retraction and a missing body stay
    distinguishable in the report instead of collapsing into "failed".
    """
    pending = [candidate for candidate in planned if candidate.status == PENDING]
    if not pending:
        return HydrationReport(run_id="", candidates=tuple(planned))
    report = ingestor.ingest(
        [candidate.identifier for candidate in pending],
        session_id=session_id,
        topic_id=topic_id,
        policy=policy,
    )
    outcomes = {item.key: item for item in report.items}
    resolved: list[HydrationCandidate] = []
    for candidate in planned:
        if candidate.status != PENDING:
            resolved.append(candidate)
            continue
        outcome = outcomes.get(candidate.identifier)
        if outcome is None:
            resolved.append(replace(candidate, status="error", paper_id=None))
            continue
        resolved.append(replace(candidate, status=outcome.status, paper_id=outcome.paper_id))
    return HydrationReport(
        run_id=report.run_id,
        candidates=tuple(resolved),
        full_texts=report.full_texts,
    )
