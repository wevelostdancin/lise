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

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import uuid4

from lise.artifacts import ArtifactStore
from lise.ingest.hydration_queue import HydrationQueue, QueuedItem
from lise.ingest.pipeline import Ingestor, IngestPolicy, IngestReport
from lise.models import normalize_identifier
from lise.pool import Pool
from lise.store import CorpusStore

__all__ = [
    "PENDING",
    "HydrationCandidate",
    "HydrationQuery",
    "HydrationReport",
    "candidate_of",
    "hydrate",
    "plan_hydration",
    "resume_hydration",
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
    #: Every identifier the catalogue row carries, so a later retry can ask the
    #: corpus whether the paper is already known under another one.
    identifiers: dict[str, str] = field(default_factory=dict)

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
            "identifiers": self.identifiers,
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
                identifiers=identifiers,
            )
        )
    return tuple(candidates)


def _chunks(items: Sequence[Any], size: int) -> Iterator[Sequence[Any]]:
    """Split a plan into batches small enough to record as one transaction."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _by_identifier(
    candidates: Sequence[HydrationCandidate] | Sequence[QueuedItem],
) -> dict[str, list[str]]:
    """Group catalogue rows by the identifier a fetch would use.

    Two catalogue rows can share a DOI; requesting it twice would learn nothing
    and could attach the wrong work twice, so each identifier is asked once and
    the answer is recorded for every row that carried it.
    """
    groups: dict[str, list[str]] = {}
    for candidate in candidates:
        if not candidate.identifier:
            continue
        groups.setdefault(str(candidate.identifier), []).append(str(candidate.openalex_id))
    return groups


def _outcomes(
    report: IngestReport, groups: Mapping[str, Sequence[str]]
) -> list[tuple[str, str, str | None, str, str]]:
    """The rows the sidecar records for one ingest batch, one per catalogue row."""
    rows: list[tuple[str, str, str | None, str, str]] = []
    for item in report.items:
        for openalex_id in groups.get(item.key, ()):
            rows.append((openalex_id, item.status, item.paper_id, item.problem, report.run_id))
    return rows


def hydrate(
    planned: Sequence[HydrationCandidate],
    *,
    ingestor: Ingestor,
    session_id: str,
    topic_id: str | None = None,
    policy: IngestPolicy | None = None,
    queue: HydrationQueue | None = None,
    run_id: str | None = None,
    chunk: int = 50,
) -> HydrationReport:
    """Request the pending candidates through the ingest pipeline.

    The pipeline returns one outcome per identifier; the candidate keeps that
    outcome verbatim, so a licence refusal, a retraction and a missing body stay
    distinguishable in the report instead of collapsing into "failed".

    With a sidecar the plan is written down before the first request and the
    outcomes are flushed per batch, so a killed process resumes at the batch it
    was in rather than at the start of the run.
    """
    pending = [candidate for candidate in planned if candidate.status == PENDING]
    if queue is None:
        if not pending:
            return HydrationReport(run_id="", candidates=tuple(planned))
        groups = _by_identifier(pending)
        report = ingestor.ingest(
            list(groups),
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
                # The pipeline reported nothing for this identifier, so nothing is
                # known about it: it stays pending instead of inventing a failure.
                resolved.append(candidate)
                continue
            resolved.append(replace(candidate, status=outcome.status, paper_id=outcome.paper_id))
        return HydrationReport(
            run_id=report.run_id,
            candidates=tuple(resolved),
            full_texts=report.full_texts,
        )

    run = run_id or uuid4().hex
    queue.create_run(run, session_id=session_id, topic_id=topic_id, candidates=planned)
    # One request per identifier: two rows can share a DOI.
    todo = list(dict.fromkeys(item.identifier for item in queue.retryable(run)))
    full_texts = 0
    for batch in _chunks(todo, max(1, chunk)):
        # Each batch is its own corpus run: the manifest records what that
        # request set actually asked for, not the size of the whole plan.
        report = ingestor.ingest(
            list(batch),
            session_id=session_id,
            topic_id=topic_id,
            policy=policy,
        )
        queue.record_many(run, _outcomes(report, _by_identifier(pending)))
        full_texts += report.full_texts
    return _report(queue, run, full_texts)


def candidate_of(item: QueuedItem) -> HydrationCandidate:
    """A recorded row as a report candidate."""
    return HydrationCandidate(
        openalex_id=item.openalex_id,
        title=item.title,
        year=item.year,
        quartile=item.quartile,
        status=item.status,
        identifier=item.identifier,
        paper_id=item.paper_id,
        identifiers=dict(item.identifiers),
    )


def _report(queue: HydrationQueue, run_id: str, full_texts: int = 0) -> HydrationReport:
    """Rebuild a report from what the sidecar recorded for a run."""
    candidates = tuple(candidate_of(item) for item in queue.items(run_id))
    return HydrationReport(run_id=run_id, candidates=candidates, full_texts=full_texts)


def _identifiers_of(item: QueuedItem) -> dict[str, str]:
    """Every identifier a queue row knows: the stored set, or the fetched one.

    A sidecar written before identifiers were stored still names the identifier
    the fetch used, and that is better than asking the corpus about nothing.
    """
    if item.identifiers:
        return dict(item.identifiers)
    scheme, separator, value = item.identifier.partition(":")
    if separator and scheme and value:
        return {scheme: value}
    return {}


def _in_corpus(corpus: CorpusStore, identifiers: Mapping[str, str]) -> str | None:
    """The paper the corpus already holds under any of these identifiers."""
    if not identifiers:
        return None
    return corpus.resolve_paper(dict(identifiers))


def _has_text(corpus: CorpusStore, paper_id: str, artifacts: ArtifactStore | None = None) -> bool:
    """Whether the stored paper carries the text its quotes are checked against.

    A declared digest is not proof: when the caller hands the artifact store, the
    bytes are checked too, because a digest pointing at a missing file leaves the
    quotes unverifiable while the corpus looks complete.
    """
    entity = corpus.get(paper_id)
    if entity is None:
        return False
    digest = entity.payload.get("artifact_sha256")
    if not isinstance(digest, str) or not digest:
        return False
    return artifacts is None or artifacts.has(digest)


def resume_hydration(
    queue: HydrationQueue,
    run_id: str,
    *,
    ingestor: Ingestor,
    corpus: CorpusStore,
    policy: IngestPolicy | None = None,
    chunk: int = 50,
    artifacts: ArtifactStore | None = None,
) -> HydrationReport:
    """Continue a run: ask the corpus first, then request only what is missing.

    A crash between attaching a paper and recording its outcome leaves the sidecar
    claiming work that is already done, so the corpus is consulted before every
    retry. A paper that is present but has no text is still worth another request:
    attaching it again fills the artifact the first attempt failed to store.
    """
    header = queue.get_run(run_id)
    if header is None:
        raise ValueError(f"unknown hydration run {run_id!r}")
    chosen = policy or IngestPolicy()
    retry: list[QueuedItem] = []
    settled: list[tuple[str, str, str | None, str, str]] = []
    for item in queue.open_items(run_id):
        paper_id = _in_corpus(corpus, _identifiers_of(item))
        if paper_id is None:
            retry.append(item)
            continue
        if _has_text(corpus, paper_id, artifacts) or not chosen.full_text:
            status = item.status if item.status == "attached" else "known"
            settled.append((item.openalex_id, status, paper_id, "", item.corpus_run_id))
            continue
        # Present without text: request again with enrichment allowed.
        retry.append(item)
    queue.record_many(run_id, settled, attempt=False)
    # Enrichment is what makes a second attempt useful for a paper whose first
    # attach stored no text; without it the pipeline answers "known" and does
    # nothing, forever.
    enriching = replace(chosen, enrich_known=True)
    full_texts = 0
    groups = _by_identifier(retry)
    for batch in _chunks(list(groups), max(1, chunk)):
        # No run_id: this batch is its own corpus run, so its manifest reports
        # what it asked for instead of being frozen by the first batch of the
        # hydration run (add_run ignores a repeated id).
        report = ingestor.ingest(
            list(batch),
            session_id=str(header["session_id"]),
            topic_id=header["topic_id"],
            policy=enriching,
        )
        queue.record_many(run_id, _outcomes(report, groups))
        full_texts += report.full_texts
    return _report(queue, run_id, full_texts)
