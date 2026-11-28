"""The ingest run: route identifiers, gate licences, attach evidence, report.

This is the deterministic front door of the corpus. It resolves what is already
known locally, fetches only the rest (with a fallback route per identifier
scheme), refuses a record whose licence the caller has not opted into, attaches
metadata and full text in one transaction, applies the retraction verdict, and
writes a freshness manifest that says which sources answered and with which
response digests.

No LLM is involved: the same bytes produce the same corpus rows and the same
manifest, and one failed item is reported instead of aborting the run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import uuid4

from lise.artifacts import ArtifactStore, normalize_text, sha256_of
from lise.ingest.cache import HttpCache
from lise.ingest.errors import SourceError
from lise.ingest.http import HttpClient
from lise.ingest.license import LicensePolicy
from lise.ingest.records import SourceId, SourceRecord, parse_source_id
from lise.ingest.retraction import RetractionVerdict, RetractionWatcher
from lise.ingest.sources.base import FetchOutcome, FullTextPayload, SourceAdapter
from lise.kernel import LiseStore
from lise.models import Lineage, Paper, ValidationError
from lise.service import attach_paper

__all__ = [
    "DEFAULT_ROUTES",
    "FullTextResolver",
    "IngestItem",
    "IngestPolicy",
    "IngestReport",
    "Ingestor",
    "LocalText",
    "ParsedFullText",
    "parse_jats_full_text",
]

#: Which source to ask first for each identifier scheme, and which to fall back
#: to when the first does not know the item.
DEFAULT_ROUTES: dict[str, tuple[str, ...]] = {
    "doi": ("openalex", "crossref"),
    "pmid": ("pubmed", "europepmc"),
    "pmcid": ("europepmc", "pubmed"),
    "openalex_id": ("openalex",),
    "arxiv": ("arxiv", "openalex"),
}


@dataclass(frozen=True)
class ParsedFullText:
    """What a full-text parser returns: canonical text, its map, and metadata.

    The metadata matters because a search API can be thinner than the article
    itself: Europe PMC sometimes returns a record with no authors while the JATS
    body names them. The pipeline fills the gaps from the body, never overwrites
    what the source did state, and still refuses a paper nobody can look up.
    """

    text: str
    offset_map: Mapping[str, Any]
    authors: tuple[str, ...] = ()
    title: str = ""
    license: str = ""
    published_at: str = ""


FullTextParser = Callable[[bytes], ParsedFullText]


class FullTextResolver(Protocol):
    """Fetches a body for a record whose adapter offered none."""

    def resolve(self, record: SourceRecord) -> FullTextPayload | None: ...


def _now() -> datetime:
    return datetime.now(UTC)


def parse_jats_full_text(raw: bytes) -> ParsedFullText:
    """The default full-text parser: JATS to canonical text plus its map."""
    from lise.ingest.jats import parse_jats

    document = parse_jats(raw)
    metadata = document.metadata
    return ParsedFullText(
        text=document.text,
        offset_map=json.loads(document.offset_map.to_json()),
        authors=metadata.authors,
        title=metadata.title,
        license=metadata.license,
        published_at=metadata.published_at,
    )


@dataclass(frozen=True)
class LocalText:
    """One hand-supplied article and the metadata the caller vouches for.

    Nothing here is fetched: the text is the evidence, and the caller-supplied
    local id is its honest identity when the article has no DOI or PMID.
    """

    identifier: str | SourceId
    text: str
    title: str
    authors: tuple[str, ...]
    year: int
    license: str = ""
    published_at: str = ""


@dataclass(frozen=True)
class IngestPolicy:
    """What a run is allowed to do."""

    #: Admit CC BY-NC records instead of reporting them as skipped.
    allow_non_commercial: bool = False
    #: Admit unknown (e.g. TDM or empty) licences from network sources.
    allow_unknown_license: bool = False
    #: Fetch and attach the full text when the source offers it.
    full_text: bool = True
    #: Check retraction state before the paper is attached.
    retraction_check: bool = True
    #: Fetch again for a paper already known locally, to fill missing fields.
    enrich_known: bool = False


@dataclass(frozen=True)
class IngestItem:
    """What happened to one requested identifier."""

    source: str
    key: str
    #: "attached", "enriched", "known", "skipped", "not_found" or "error".
    status: str
    paper_id: str | None = None
    problem: str = ""
    full_text: bool = False

    def as_dict(self) -> dict[str, Any]:
        """A JSON-friendly report row."""
        return {
            "source": self.source,
            "key": self.key,
            "status": self.status,
            "paper_id": self.paper_id,
            "problem": self.problem,
            "full_text": self.full_text,
        }


@dataclass(frozen=True)
class IngestReport:
    """The outcome of one ingest run."""

    run_id: str
    requested: int
    items: tuple[IngestItem, ...]
    full_texts: int = 0
    retractions: int = 0
    freshness_sha256: str = ""

    def counts(self) -> dict[str, int]:
        """Count items by status, and split proofs from metadata.

        A paper attached without its text is a real item, not a failure, but it
        is not evidence either. The split is reported here instead of being
        inferred by the caller from a field it may never read.
        """
        counts = {"requested": self.requested}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        counts["full_texts"] = sum(1 for item in self.items if item.full_text)
        counts["metadata_only"] = sum(
            1
            for item in self.items
            if item.status in ("attached", "enriched") and not item.full_text
        )
        return counts

    def as_dict(self) -> dict[str, Any]:
        """A JSON-friendly report."""
        return {
            "run_id": self.run_id,
            "requested": self.requested,
            "counts": self.counts(),
            "full_texts": self.full_texts,
            "retractions": self.retractions,
            "freshness_sha256": self.freshness_sha256,
            "items": [item.as_dict() for item in self.items],
        }


@dataclass
class _SourceTally:
    requested: int = 0
    ok: int = 0
    not_found: int = 0
    error: int = 0
    digests: set[str] = field(default_factory=set)


class Ingestor:
    """Runs one deterministic ingest pass over the corpus."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        *,
        client: HttpClient | None = None,
        cache: HttpCache | None = None,
        adapters: Mapping[str, SourceAdapter] | None = None,
        full_text_parser: FullTextParser | None = None,
        full_text_resolver: FullTextResolver | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._client = client
        self._cache = cache
        self._adapters = dict(adapters or {})
        self._parser = full_text_parser or parse_jats_full_text
        self._resolver = full_text_resolver

    def ingest(
        self,
        identifiers: Sequence[str | SourceId],
        *,
        session_id: str,
        topic_id: str | None = None,
        source: str | None = None,
        run_id: str | None = None,
        policy: IngestPolicy | None = None,
        now: datetime | None = None,
    ) -> IngestReport:
        """Ingest the identifiers, reporting each one instead of failing the run."""
        moment = now or _now()
        chosen = policy or IngestPolicy()
        ids: list[SourceId] = []
        invalid: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in identifiers:
            try:
                sid = item if isinstance(item, SourceId) else parse_source_id(item)
            except ValueError as exc:
                invalid.append((str(item), str(exc)))
                continue
            if sid.key in seen:
                continue
            seen.add(sid.key)
            ids.append(sid)
        run = run_id or uuid4().hex
        adapters = self._ensure_adapters()
        self._store.add_run(
            run,
            payload={
                "tool": "lise.ingest",
                "requested": len(ids) + len(invalid),
                "source": source or "auto",
                "sources": sorted(adapters),
                "policy": {
                    "allow_non_commercial": chosen.allow_non_commercial,
                    "allow_unknown_license": chosen.allow_unknown_license,
                    "full_text": chosen.full_text,
                    "retraction_check": chosen.retraction_check,
                    "enrich_known": chosen.enrich_known,
                },
            },
        )
        corpus = self._store.corpus()
        items: dict[str, IngestItem] = {}
        pending: list[SourceId] = []
        known_ids: set[str] = set()
        for sid in ids:
            existing = corpus.resolve_paper({sid.scheme: sid.value})
            if existing is not None:
                known_ids.add(sid.key)
                if not chosen.enrich_known:
                    items[sid.key] = IngestItem(
                        source="local", key=sid.key, status="known", paper_id=str(existing)
                    )
                    continue
            pending.append(sid)
        outcomes, attempts = self._fetch(pending, adapters=adapters, source=source, moment=moment)
        records = [
            outcome.record
            for _, outcome in outcomes.values()
            if outcome.status == "ok" and outcome.record is not None
        ]
        verdicts: dict[str, RetractionVerdict] = {}
        if chosen.retraction_check and records:
            watcher = RetractionWatcher(adapters)
            checked_keys: list[str] = []
            checked_ids: list[dict[str, str]] = []
            for sid in pending:
                entry = outcomes.get(sid.key)
                if entry is None or entry[1].status != "ok" or entry[1].record is None:
                    continue
                checked_keys.append(sid.key)
                checked_ids.append(entry[1].record.identifiers())
            checked = watcher.check_many(checked_ids, now=moment)
            verdicts = dict(zip(checked_keys, checked, strict=True))
        full_texts = 0
        retractions = 0
        full_text_digests: set[str] = set()
        for sid in pending:
            entry = outcomes.get(sid.key)
            if entry is None:
                items[sid.key] = IngestItem(
                    source=source or "",
                    key=sid.key,
                    status="error",
                    problem="no adapter can resolve this identifier",
                )
                continue
            adapter_name, outcome = entry
            if outcome.status == "not_found":
                items[sid.key] = IngestItem(source=adapter_name, key=sid.key, status="not_found")
                continue
            if outcome.status == "error" or outcome.record is None:
                items[sid.key] = IngestItem(
                    source=adapter_name,
                    key=sid.key,
                    status="error",
                    problem=outcome.problem,
                )
                continue
            record = outcome.record
            text: str | None = None
            offset_map: Mapping[str, Any] | None = None
            problem = ""
            full_text = None
            if chosen.full_text:
                full_text = adapters[adapter_name].fetch_full_text(record, now=moment)
            if full_text is None and self._resolver is not None:
                full_text = self._resolver.resolve(record)
            if full_text is not None:
                try:
                    parsed = self._parser(full_text.raw)
                except (SourceError, ValueError) as exc:
                    problem = f"full text was not attached: {exc}"
                else:
                    text, offset_map = parsed.text, parsed.offset_map
                    full_text_digests.add(full_text.sha256)
                    record = replace(
                        record,
                        authors=record.authors or parsed.authors,
                        title=record.title or parsed.title,
                        license=record.license or parsed.license,
                        published_at=record.published_at or parsed.published_at,
                    )
            allowed_use, rejection = LicensePolicy(
                allow_non_commercial=chosen.allow_non_commercial,
                allow_unknown=chosen.allow_unknown_license,
            ).decide(record.license)
            if rejection is not None:
                items[sid.key] = IngestItem(
                    source=adapter_name,
                    key=sid.key,
                    status="skipped",
                    problem=rejection,
                )
                continue
            try:
                paper = record.paper(allowed_use=allowed_use)
            except ValueError as exc:
                items[sid.key] = IngestItem(
                    source=adapter_name,
                    key=sid.key,
                    status="error",
                    problem=f"record cannot become a paper: {exc}",
                )
                continue
            verdict = verdicts.get(sid.key)
            if verdict is not None and verdict.status in ("retracted", "clean"):
                # The first committed state must already carry the verdict: a
                # crash between attach and apply must not leave a retracted
                # paper looking clean and citable.
                paper = replace(
                    paper,
                    is_retracted=verdict.status == "retracted",
                    retraction_checked_at=verdict.checked_at,
                )
            try:
                paper_id = attach_paper(
                    self._store,
                    paper,
                    session_id=session_id,
                    topic_id=topic_id,
                    audit=f"ingested from {adapter_name} ({sid.key})",
                    artifact_store=self._artifacts if text is not None else None,
                    artifact_text=text,
                    artifact_map=offset_map,
                    lineage=Lineage(
                        agent="lise.ingest", tool=adapter_name, query=sid.key, run_id=run
                    ),
                    run_id=run,
                )
            except ValidationError as exc:
                items[sid.key] = IngestItem(
                    source=adapter_name,
                    key=sid.key,
                    status="error",
                    problem=f"attach refused: {exc}",
                )
                continue
            if verdict is not None:
                try:
                    RetractionWatcher(adapters).apply(
                        self._store,
                        paper_id,
                        verdict,
                        session_id=session_id,
                        artifacts=self._artifacts,
                        run_id=run,
                    )
                except Exception as exc:  # the paper is attached; report the gap
                    problem = _with_problem(problem, f"retraction check failed: {exc}")
                else:
                    if verdict.status == "retracted":
                        retractions += 1
            if text is not None:
                stored = self._store.corpus().get(paper_id)
                expected = sha256_of(normalize_text(text))
                if stored is not None and stored.payload.get("artifact_sha256") == expected:
                    full_texts += 1
            if chosen.full_text and text is None and not problem:
                # A paper that entered without its body is attached, but the
                # caller must see why: an empty problem would promise that a
                # full text exists.
                problem = "no open full text available"
            status = "enriched" if sid.key in known_ids else "attached"
            items[sid.key] = IngestItem(
                source=adapter_name,
                key=sid.key,
                status=status,
                paper_id=paper_id,
                problem=problem,
                full_text=text is not None,
            )
        for key, reason in invalid:
            items[key] = IngestItem(source="", key=key, status="error", problem=reason)
        freshness = self._write_freshness(
            ids,
            attempts,
            run,
            moment,
            session_id,
            known_ids=known_ids,
            full_text_digests=full_text_digests,
        )
        return IngestReport(
            run_id=run,
            requested=len(ids) + len(invalid),
            items=tuple(items[sid.key] for sid in ids) + tuple(items[key] for key, _ in invalid),
            full_texts=full_texts,
            retractions=retractions,
            freshness_sha256=freshness,
        )

    def ingest_local(
        self,
        entries: Sequence[LocalText],
        *,
        session_id: str,
        topic_id: str | None = None,
        run_id: str | None = None,
        policy: IngestPolicy | None = None,
        now: datetime | None = None,
    ) -> IngestReport:
        """Attach caller-supplied texts, with no network and no invented metadata."""
        moment = now or _now()
        chosen = policy or IngestPolicy()
        run = run_id or uuid4().hex
        self._store.add_run(
            run,
            payload={
                "tool": "lise.ingest.local",
                "requested": len(entries),
                "sources": ["local_file"],
                "policy": {
                    "allow_non_commercial": chosen.allow_non_commercial,
                    "allow_unknown_license": chosen.allow_unknown_license,
                    "full_text": chosen.full_text,
                    "retraction_check": chosen.retraction_check,
                    "enrich_known": chosen.enrich_known,
                },
            },
        )
        corpus = self._store.corpus()
        items: list[IngestItem] = []
        digests: dict[str, str] = {}
        full_texts = 0
        for entry in entries:
            try:
                sid = (
                    entry.identifier
                    if isinstance(entry.identifier, SourceId)
                    else parse_source_id(entry.identifier)
                )
            except ValueError as exc:
                items.append(
                    IngestItem(
                        source="local_file",
                        key=str(entry.identifier),
                        status="error",
                        problem=str(exc),
                    )
                )
                continue
            if sid.scheme != "local":
                items.append(
                    IngestItem(
                        source="local_file",
                        key=sid.key,
                        status="error",
                        problem=f"identifier scheme {sid.scheme!r} is not local",
                    )
                )
                continue
            if not entry.text.strip():
                items.append(
                    IngestItem(
                        source="local_file", key=sid.key, status="error", problem="empty local text"
                    )
                )
                continue
            digest = sha256_of(normalize_text(entry.text))
            # The caller supplied this text and vouches for it, so an empty or
            # unknown licence is honest rather than an obstacle to their import.
            allowed_use, rejection = LicensePolicy(
                allow_non_commercial=chosen.allow_non_commercial,
                allow_unknown=True,
            ).decide(entry.license)
            if rejection is not None:
                items.append(
                    IngestItem(
                        source="local_file", key=sid.key, status="skipped", problem=rejection
                    )
                )
                continue
            existing = corpus.resolve_paper({"local": sid.value})
            if existing is not None:
                current = corpus.get(str(existing))
                declared = current.payload.get("artifact_sha256") if current else None
                if declared == digest:
                    items.append(
                        IngestItem(
                            source="local_file",
                            key=sid.key,
                            status="known",
                            paper_id=str(existing),
                        )
                    )
                    digests[sid.key] = digest
                    continue
                items.append(
                    IngestItem(
                        source="local_file",
                        key=sid.key,
                        status="error",
                        problem=(
                            f"local id {sid.key} already has text digest {declared};"
                            " import the new text under a new local id"
                        ),
                    )
                )
                continue
            paper = Paper(
                title=entry.title,
                authors=tuple(entry.authors),
                year=entry.year,
                local_id=sid.value,
                source="local_file",
                retrieved_at=moment.isoformat(),
                published_at=entry.published_at,
                license=entry.license,
                allowed_use=allowed_use,
                artifact_sha256=digest,
            )
            try:
                paper_id = attach_paper(
                    self._store,
                    paper,
                    session_id=session_id,
                    topic_id=topic_id,
                    audit=f"ingested local text ({sid.key})",
                    artifact_store=self._artifacts,
                    artifact_text=entry.text,
                    lineage=Lineage(
                        agent="lise.ingest",
                        tool="lise.ingest.local",
                        query=sid.key,
                        run_id=run,
                    ),
                    run_id=run,
                )
            except ValidationError as exc:
                items.append(
                    IngestItem(source="local_file", key=sid.key, status="error", problem=str(exc))
                )
                continue
            full_texts += 1
            digests[sid.key] = digest
            items.append(
                IngestItem(
                    source="local_file",
                    key=sid.key,
                    status="attached",
                    paper_id=paper_id,
                    full_text=True,
                )
            )
        freshness = self._write_freshness(
            (),
            (),
            run,
            moment,
            session_id,
            known_ids=set(),
            full_text_digests=set(digests.values()),
            local=digests,
        )
        return IngestReport(
            run_id=run,
            requested=len(entries),
            items=tuple(items),
            full_texts=full_texts,
            freshness_sha256=freshness,
        )

    # -- internals ------------------------------------------------------

    def _ensure_adapters(self) -> dict[str, SourceAdapter]:
        if self._client is None:
            raise ValueError("this ingestor has no HTTP client: pass one to fetch from sources")
        if self._adapters:
            return self._adapters
        from lise.ingest.sources import SOURCE_NAMES, build_adapter

        self._adapters = {
            name: build_adapter(name, self._client, self._cache) for name in SOURCE_NAMES
        }
        return self._adapters

    def _fetch(
        self,
        ids: Sequence[SourceId],
        *,
        adapters: Mapping[str, SourceAdapter],
        source: str | None,
        moment: datetime,
    ) -> tuple[dict[str, tuple[str, FetchOutcome]], list[tuple[SourceId, str, FetchOutcome]]]:
        best: dict[str, tuple[str, FetchOutcome]] = {}
        attempts: list[tuple[SourceId, str, FetchOutcome]] = []
        active = list(ids)
        depth = 0
        while active:
            groups: dict[str, list[SourceId]] = {}
            for sid in active:
                routes = (source,) if source else DEFAULT_ROUTES.get(sid.scheme, ())
                if depth < len(routes):
                    groups.setdefault(routes[depth], []).append(sid)
            if not groups:
                break
            next_active: list[SourceId] = []
            for name, group in groups.items():
                adapter = adapters.get(name)
                if adapter is None:
                    next_active.extend(group)
                    continue
                for outcome in adapter.fetch(group, now=moment):
                    best[outcome.source_id.key] = (name, outcome)
                    attempts.append((outcome.source_id, name, outcome))
                    if outcome.status == "not_found":
                        next_active.append(outcome.source_id)
            active = next_active
            depth += 1
        return best, attempts

    def _write_freshness(
        self,
        ids: Sequence[SourceId],
        attempts: Sequence[tuple[SourceId, str, FetchOutcome]],
        run: str,
        moment: datetime,
        session_id: str,
        *,
        known_ids: set[str],
        full_text_digests: set[str],
        local: Mapping[str, str] | None = None,
    ) -> str:
        tallies: dict[str, _SourceTally] = {}
        for _sid, name, outcome in attempts:
            tally = tallies.setdefault(name, _SourceTally())
            tally.requested += 1
            if outcome.status == "ok":
                tally.ok += 1
            elif outcome.status == "not_found":
                tally.not_found += 1
            else:
                tally.error += 1
            if outcome.record is not None and outcome.record.raw_sha256:
                tally.digests.add(outcome.record.raw_sha256)
        if known_ids:
            known = tallies.setdefault("local", _SourceTally())
            known.requested += len(known_ids)
            known.ok += len(known_ids)
        if local:
            tally = tallies.setdefault("local_file", _SourceTally())
            tally.requested += len(local)
            tally.ok += len(local)
            tally.digests.update(local.values())
        manifest = {
            "schema": "lise.freshness/1",
            "run_id": run,
            "generated_at": moment.isoformat(),
            "full_texts": sorted(full_text_digests),
            "sources": [
                {
                    "source": name,
                    "requested": tally.requested,
                    "ok": tally.ok,
                    "not_found": tally.not_found,
                    "error": tally.error,
                    "response_digest": (
                        hashlib.sha256(",".join(sorted(tally.digests)).encode("utf-8")).hexdigest()
                        if tally.digests
                        else ""
                    ),
                }
                for name, tally in sorted(tallies.items())
            ],
        }
        body = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        reference = self._artifacts.put(body)
        self._store.put_artifact(
            reference.sha256,
            uri=reference.uri,
            chars=reference.chars,
            size=reference.bytes,
        )
        self._store.add_audit(
            "agent",
            "ingest_freshness",
            session_id,
            json.dumps({"run_id": run, "freshness": reference.sha256}, sort_keys=True),
            run,
        )
        return reference.sha256


def _with_problem(existing: str, addition: str) -> str:
    return f"{existing}; {addition}" if existing else addition


def _normalise(identifiers: Sequence[str | SourceId]) -> list[SourceId]:
    normalised: list[SourceId] = []
    seen: set[str] = set()
    for item in identifiers:
        sid = item if isinstance(item, SourceId) else parse_source_id(item)
        if sid.key in seen:
            continue
        seen.add(sid.key)
        normalised.append(sid)
    return normalised
