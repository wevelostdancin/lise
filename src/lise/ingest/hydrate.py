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
from typing import Any, Protocol
from uuid import uuid4

from lise.artifacts import ArtifactStore
from lise.ingest.bookmark import KIND_HYDRATION, BookmarkItem, BookmarkQueue
from lise.ingest.pipeline import Ingestor, IngestPolicy, IngestReport
from lise.ingest.pmc_s3 import PmcImportItem, article_version
from lise.models import normalize_identifier
from lise.pool import Pool
from lise.store import CorpusStore

__all__ = [
    "PENDING",
    "HydrationCandidate",
    "HydrationQuery",
    "HydrationReport",
    "PmcImporter",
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


class PmcImporter(Protocol):
    """The PMC OA door: one batch of object versions and its own manifest.

    `PmcOaImporter` is the implementation; a test can answer from a table. The
    protocol is what keeps the bridge from importing the bulk importer's whole
    surface just to ask for one batch.
    """

    def import_batch(
        self,
        versions: Sequence[str],
        *,
        session_id: str,
        run_id: str,
        topic_id: str | None = None,
        workers: int = 1,
    ) -> tuple[str, list[PmcImportItem]]: ...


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
    #: The bucket object version the catalogue recorded for the PMCID. When it
    #: is set the body is fetched from PMC OA, which is what brings supplements.
    pmc_version: str | None = None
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
            "pmc_version": self.pmc_version,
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
    # One batched lookup: the version turns a PMCID into a bucket object, and the
    # plan says which door the row should go through before any request is made.
    versions = pool.pmc_versions([str(row.get("pmcid") or "") for row in rows])
    candidates: list[HydrationCandidate] = []
    for row in rows:
        identifiers = _identifiers(row)
        identifier = _route(identifiers)
        pmc_version = article_version(versions.get(identifiers.get("pmcid", ""))) or None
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
                pmc_version=pmc_version,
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


def _by_identifier(candidates: Sequence[HydrationCandidate]) -> dict[str, list[str]]:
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


#: A bulk import reports a refusal with its own status; the bridge keeps the
#: pipeline's vocabulary and puts the reason into the problem instead.
_PMC_STATUS = {
    "attached": "attached",
    "known": "known",
    "not_found": "not_found",
    "error": "error",
}
_PMC_REFUSAL = {
    "skipped_retracted": "the article is retracted",
    "skipped_license": "the licence does not allow keeping this article",
    "skipped_incomplete": "the article cannot become a paper",
}


def _split_routes(
    candidates: Sequence[Any], *, pmc: PmcImporter | None, policy: IngestPolicy
) -> tuple[list[Any], list[Any]]:
    """Split a plan between the API door and the PMC OA bucket.

    A row goes to the bucket only when the catalogue named the exact object and
    the caller asked for a body: without either, the bucket has nothing the API
    path would not do.
    """
    api: list[Any] = []
    bucket: list[Any] = []
    for candidate in candidates:
        # The plan already filters this, but a bookmark can be hand-edited:
        # only `PMC123.4` names an object, so only that is a bucket route.
        if pmc is not None and policy.full_text and article_version(candidate.pmc_version):
            bucket.append(candidate)
        else:
            api.append(candidate)
    return api, bucket


def _by_version(candidates: Sequence[HydrationCandidate]) -> dict[str, list[str]]:
    """Group catalogue rows by the bucket object a fetch would use."""
    groups: dict[str, list[str]] = {}
    for candidate in candidates:
        version = article_version(candidate.pmc_version)
        if not version:
            continue
        groups.setdefault(version, []).append(str(candidate.openalex_id))
    return groups


def _pmc_batch(
    versions: Sequence[str],
    groups: Mapping[str, Sequence[str]],
    *,
    pmc: PmcImporter,
    session_id: str,
    topic_id: str | None,
    run_id: str,
) -> tuple[list[tuple[str, str, str | None, str, str]], int]:
    """Ask the bucket for one batch; return its rows and the texts it stored."""
    corpus_run, items = pmc.import_batch(
        list(versions), session_id=session_id, run_id=run_id, topic_id=topic_id
    )
    outcomes = {item.version: item for item in items}
    rows: list[tuple[str, str, str | None, str, str]] = []
    texts = 0
    for version in versions:
        openalex_ids = groups[version]
        item = outcomes.get(version)
        if item is None:
            # Nothing was reported for this version: its rows stay pending
            # instead of turning into an invented failure.
            continue
        texts += 1 if item.full_text else 0
        status = _PMC_STATUS.get(item.status)
        problem = item.problem
        if status is None:
            status = "skipped"
            problem = problem or _PMC_REFUSAL.get(item.status, item.status)
        for openalex_id in openalex_ids:
            rows.append(
                (
                    openalex_id,
                    status,
                    item.paper_id or None,
                    problem,
                    corpus_run if status in {"attached", "known"} else "",
                )
            )
    return rows, texts


def _resolve(
    planned: Sequence[HydrationCandidate],
    rows: Sequence[tuple[str, str, str | None, str, str]],
) -> tuple[HydrationCandidate, ...]:
    """Put the outcomes of both doors back onto the planned rows."""
    outcomes = {
        openalex_id: (status, paper_id) for openalex_id, status, paper_id, _problem, _run in rows
    }
    resolved: list[HydrationCandidate] = []
    for candidate in planned:
        if candidate.status != PENDING:
            resolved.append(candidate)
            continue
        outcome = outcomes.get(candidate.openalex_id)
        if outcome is None:
            resolved.append(candidate)
            continue
        status, paper_id = outcome
        resolved.append(replace(candidate, status=status, paper_id=paper_id))
    return tuple(resolved)


def hydrate(
    planned: Sequence[HydrationCandidate],
    *,
    ingestor: Ingestor,
    session_id: str,
    topic_id: str | None = None,
    policy: IngestPolicy | None = None,
    queue: BookmarkQueue | None = None,
    run_id: str | None = None,
    chunk: int = 50,
    pmc: PmcImporter | None = None,
) -> HydrationReport:
    """Request the pending candidates through the door each row is aimed at.

    A row the catalogue versioned goes to the PMC OA bucket, which carries the
    same body plus the metadata that names its supplements; every other row keeps
    the API pipeline. Both doors apply the same licence policy and provenance
    rules, and both report in the pipeline's status vocabulary, so a licence
    refusal, a retraction and a missing body stay distinguishable.

    With a sidecar the plan is written down before the first request and the
    outcomes are flushed per batch, so a killed process resumes at the batch it
    was in rather than at the start of the run.
    """
    chosen = policy or IngestPolicy()
    pending = [candidate for candidate in planned if candidate.status == PENDING]
    if queue is None:
        if not pending:
            return HydrationReport(run_id="", candidates=tuple(planned))
        api, bucket = _split_routes(pending, pmc=pmc, policy=chosen)
        run = run_id or (uuid4().hex if bucket else "")
        rows: list[tuple[str, str, str | None, str, str]] = []
        full_texts = 0
        if api:
            groups = _by_identifier(api)
            # No run_id: the batch is its own corpus run, and a hydration run id
            # is not a manifest id (add_run keeps the first payload for an id).
            report = ingestor.ingest(
                list(groups),
                session_id=session_id,
                topic_id=topic_id,
                policy=policy,
            )
            rows.extend(_outcomes(report, groups))
            full_texts += report.full_texts
            if not bucket:
                run = report.run_id
        versions = _by_version(bucket)
        for batch in _chunks(list(versions), max(1, chunk)):
            assert pmc is not None  # the route exists only with its door
            batch_rows, texts = _pmc_batch(
                batch,
                versions,
                pmc=pmc,
                session_id=session_id,
                topic_id=topic_id,
                run_id=run,
            )
            rows.extend(batch_rows)
            full_texts += texts
        return HydrationReport(
            run_id=run,
            candidates=_resolve(planned, rows),
            full_texts=full_texts,
        )

    run = run_id or uuid4().hex
    queue.create_run(
        run,
        kind=KIND_HYDRATION,
        session_id=session_id,
        topic_id=topic_id,
        options=_policy_options(chosen),
        planned=_planned(planned),
    )
    api, bucket = _split_routes(
        [candidate_of(item) for item in queue.retryable(run)], pmc=pmc, policy=chosen
    )
    full_texts = 0
    # One request per identifier: two rows can share a DOI.
    groups = _by_identifier(api)
    for batch in _chunks(list(groups), max(1, chunk)):
        # Each batch is its own corpus run: the manifest records what that
        # request set actually asked for, not the size of the whole plan.
        report = ingestor.ingest(
            list(batch),
            session_id=session_id,
            topic_id=topic_id,
            policy=policy,
        )
        _record(queue, run, _outcomes(report, groups))
        full_texts += report.full_texts
    versions = _by_version(bucket)
    for batch in _chunks(list(versions), max(1, chunk)):
        assert pmc is not None  # the route exists only with its door
        batch_rows, texts = _pmc_batch(
            batch,
            versions,
            pmc=pmc,
            session_id=session_id,
            topic_id=topic_id,
            run_id=run,
        )
        _record(queue, run, batch_rows)
        full_texts += texts
    return _report(queue, run, full_texts)


def _payload_of(candidate: HydrationCandidate) -> dict[str, Any]:
    """The catalogue row a hydration bookmark keeps in its payload."""
    return {
        "identifier": candidate.identifier,
        "identifiers": dict(candidate.identifiers),
        "title": candidate.title,
        "year": candidate.year,
        "quartile": candidate.quartile,
        "pmc_version": candidate.pmc_version,
        "paper_id": candidate.paper_id,
    }


#: Pipeline reasons with no separate bookmark status are recorded as "skipped";
#: the in-memory report keeps the precise reason. "not_found" belongs to the
#: import kind, and a row without a route offers nothing a resume could request.
_BOOKMARK_STATUS = {"not_found": "skipped", "no_route": "skipped"}


def _planned(candidates: Sequence[HydrationCandidate]) -> list[tuple[str, dict[str, Any], str]]:
    """The plan as bookmark rows: the OpenAlex id is the unit of work."""
    return [
        (item.openalex_id, _payload_of(item), _BOOKMARK_STATUS.get(item.status, item.status))
        for item in candidates
    ]


def candidate_of(item: BookmarkItem) -> HydrationCandidate:
    """A recorded bookmark row as a report candidate."""
    payload = item.payload
    identifiers = dict(payload.get("identifiers") or {})
    return HydrationCandidate(
        openalex_id=item.work_key,
        title=str(payload.get("title") or ""),
        year=int(payload.get("year") or 0),
        doi=identifiers.get("doi"),
        pmid=identifiers.get("pmid"),
        pmcid=identifiers.get("pmcid"),
        quartile=payload.get("quartile"),
        pmc_version=payload.get("pmc_version"),
        status=item.status,
        identifier=str(payload.get("identifier") or ""),
        paper_id=item.paper_id or payload.get("paper_id"),
        identifiers=identifiers,
    )


def _report(queue: BookmarkQueue, run_id: str, full_texts: int = 0) -> HydrationReport:
    """Rebuild a report from what the bookmark recorded for a run."""
    candidates = tuple(candidate_of(item) for item in queue.items(run_id))
    return HydrationReport(run_id=run_id, candidates=candidates, full_texts=full_texts)


def _identifiers_of(candidate: HydrationCandidate) -> dict[str, str]:
    """Every identifier a recorded row knows: the stored set, or the fetched one.

    A bookmark written before identifiers were stored still names the identifier
    the fetch used, and that is better than asking the corpus about nothing.
    """
    if candidate.identifiers:
        return dict(candidate.identifiers)
    scheme, separator, value = candidate.identifier.partition(":")
    if separator and scheme and value:
        return {scheme: value}
    return {}


def _record(
    queue: BookmarkQueue,
    run_id: str,
    rows: Sequence[tuple[str, str, str | None, str, str]],
    *,
    attempt: bool = True,
) -> None:
    """Write outcomes using the bookmark's per-kind status vocabulary."""
    queue.record_many(
        run_id,
        [
            (key, _BOOKMARK_STATUS.get(status, status), paper_id, error, corpus_run)
            for key, status, paper_id, error, corpus_run in rows
        ],
        attempt=attempt,
    )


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


def _policy_options(policy: IngestPolicy) -> dict[str, bool]:
    """The parts of a policy that decide what may enter the corpus.

    Enrichment is not one of them: a resume always enriches, by design, and that
    is a retry decision rather than a licence one.
    """
    return {
        "allow_non_commercial": policy.allow_non_commercial,
        "allow_unknown_license": policy.allow_unknown_license,
        "full_text": policy.full_text,
    }


def _refuse_a_changed_policy(
    run_id: str, recorded: Mapping[str, Any], requested: IngestPolicy
) -> None:
    """A resumed run keeps the licence rule it was planned under.

    An empty record is a v2 bookmark, written before the policy was stored: it
    has nothing to compare against, so the run proceeds. Anything else must
    match, in either direction.
    """
    wanted = _policy_options(requested)
    changed = {
        key: (recorded[key], value)
        for key, value in wanted.items()
        if key in recorded and recorded[key] != value
    }
    if not changed:
        return
    detail = ", ".join(f"{key}: {old!r} -> {new!r}" for key, (old, new) in sorted(changed.items()))
    raise ValueError(
        f"hydration run {run_id!r} was planned with a different policy ({detail});"
        " resume it with the flags it was planned under"
    )


def resume_hydration(
    queue: BookmarkQueue,
    run_id: str,
    *,
    ingestor: Ingestor,
    corpus: CorpusStore,
    policy: IngestPolicy | None = None,
    chunk: int = 50,
    artifacts: ArtifactStore | None = None,
    pmc: PmcImporter | None = None,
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
    _refuse_a_changed_policy(run_id, header.get("options") or {}, chosen)
    retry: list[HydrationCandidate] = []
    settled: list[tuple[str, str, str | None, str, str]] = []
    for item in queue.open_items(run_id):
        candidate = candidate_of(item)
        paper_id = _in_corpus(corpus, _identifiers_of(candidate))
        if paper_id is None:
            retry.append(candidate)
            continue
        if _has_text(corpus, paper_id, artifacts) or not chosen.full_text:
            status = candidate.status if candidate.status == "attached" else "known"
            settled.append((candidate.openalex_id, status, paper_id, "", item.corpus_run_id))
            continue
        # Present without text: request again with enrichment allowed.
        retry.append(candidate)
    _record(queue, run_id, settled, attempt=False)
    # Enrichment is what makes a second attempt useful for a paper whose first
    # attach stored no text; without it the pipeline answers "known" and does
    # nothing, forever.
    enriching = replace(chosen, enrich_known=True)
    full_texts = 0
    api, bucket = _split_routes(retry, pmc=pmc, policy=chosen)
    groups = _by_identifier(api)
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
        _record(queue, run_id, _outcomes(report, groups))
        full_texts += report.full_texts
    versions = _by_version(bucket)
    for batch in _chunks(list(versions), max(1, chunk)):
        assert pmc is not None  # the route exists only with its door
        batch_rows, texts = _pmc_batch(
            batch,
            versions,
            pmc=pmc,
            session_id=str(header["session_id"]),
            topic_id=header["topic_id"],
            run_id=run_id,
        )
        _record(queue, run_id, batch_rows)
        full_texts += texts
    return _report(queue, run_id, full_texts)
