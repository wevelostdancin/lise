"""Bulk import from the PMC Open Access dataset on S3.

The bucket is public and unsigned, and it mirrors the same JATS bodies Europe
PMC serves one article at a time: the inventory CSV is the catalogue, the
per-version metadata JSON carries the licence and retraction facts, and the
XML object is the body. The importer admits an article through the same licence
policy and provenance rules as the API path, so a bulk run cannot create a
paper the per-article path would have refused.
"""

from __future__ import annotations

import csv
import gzip
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import uuid4

from lise.artifacts import ArtifactStore
from lise.ingest.errors import HttpNotFound, IngestError
from lise.ingest.http import HttpClient
from lise.ingest.license import LicensePolicy
from lise.ingest.pipeline import FullTextParser, ParsedFullText, parse_jats_full_text
from lise.ingest.pmc_queue import PmcQueue
from lise.ingest.supplements import supplement_entries
from lise.ingest.xml import parse_xml
from lise.kernel import LiseStore
from lise.models import Lineage, Paper, ValidationError, normalize_identifier
from lise.service import attach_paper, discover_supplements

__all__ = [
    "INVENTORY_PREFIX",
    "PMC_OA_BUCKET",
    "PMC_OA_HOST",
    "PmcImportItem",
    "PmcImportReport",
    "PmcOaImporter",
    "PreparedVersion",
    "article_version",
    "count_versions",
    "list_article_prefixes",
    "read_inventory",
]

PMC_OA_BUCKET = "pmc-oa-opendata"
PMC_OA_HOST = f"{PMC_OA_BUCKET}.s3.amazonaws.com"
S3_BASE = f"https://{PMC_OA_HOST}"
INVENTORY_PREFIX = "inventory-reports/pmc-oa-opendata/metadata/"
_VERSION = re.compile(r"^PMC\d+\.\d+$")
#: A body shorter than this is a parsing accident, not an article.
MIN_ARTICLE_CHARS = 200
_YEAR = re.compile(r"\b(1[5-9]\d{2}|20\d{2}|2100)\b")


def _version(key: str) -> str:
    """Turn "metadata/PMC1.2.json" into "PMC1.2", refusing anything else."""
    name = key.rsplit("/", 1)[-1]
    if name.endswith(".json"):
        name = name[: -len(".json")]
    if not _VERSION.match(name):
        raise ValueError(f"not a PMC article version: {key!r}")
    return name


def article_version(value: object) -> str:
    """The version when it addresses a bucket object, or "" when it does not.

    The catalogue stores whatever an inventory or a caller put in the column;
    only `PMC123.4` names an object, and anything else is not a route.
    """
    if not isinstance(value, str):
        return ""
    text = value.strip()
    return text if _VERSION.match(text) else ""


def read_inventory(path: Path) -> Iterator[str]:
    """Yield article versions from one gzipped S3 inventory CSV."""
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        for row in csv.reader(handle):
            if len(row) < 2 or not row[1].startswith("metadata/"):
                continue
            try:
                yield _version(row[1])
            except ValueError:
                continue


def count_versions(
    versions: Iterable[str],
    *,
    queue: PmcQueue | None = None,
    run_id: str = "",
    limit: int | None = None,
    chunk: int = 100,
) -> dict[str, int]:
    """Count what a run would ask for, without writing or fetching anything.

    The source is streamed and the bookmark is asked batch by batch, so a dry
    run over a million-version inventory costs one pass over the file and no
    network. `retryable` counts recorded versions a resume owes a retry even if
    the source no longer lists them; `todo` is what the run would request now.
    """
    retry = set(queue.retryable(run_id)) if queue is not None and run_id else set()
    seen = 0
    recorded = 0
    todo = len(retry)
    batch: list[str] = []

    def flush() -> None:
        nonlocal recorded, todo
        unique = list(dict.fromkeys(batch))
        batch.clear()
        if queue is not None and run_id:
            done = queue.settled_among(run_id, unique)
            recorded += len(done)
            unique = [version for version in unique if version not in done]
        todo += sum(1 for version in unique if version not in retry)

    for index, version in enumerate(versions):
        if limit is not None and index >= limit:
            break
        seen += 1
        batch.append(version)
        if len(batch) >= max(1, chunk):
            flush()
    if batch:
        flush()
    return {"versions": seen, "recorded": recorded, "retryable": len(retry), "todo": todo}


def _common_prefixes(xml: bytes) -> tuple[list[str], str]:
    root = parse_xml(xml)
    prefixes: list[str] = []
    token = ""
    for element in root.iter():
        name = element.tag.rsplit("}", 1)[-1]
        if name == "Prefix" and element.text:
            prefixes.append(element.text)
        elif name == "NextContinuationToken" and element.text:
            token = element.text
    return prefixes, token


def list_article_prefixes(
    client: HttpClient, *, prefix: str = "", limit: int | None = None
) -> list[str]:
    """List article-version prefixes with ListObjectsV2, following the token."""
    found: list[str] = []
    token = ""
    while True:
        params = {"list-type": "2", "delimiter": "/", "prefix": prefix, "max-keys": "1000"}
        if token:
            params["continuation-token"] = token
        response = client.get(S3_BASE + "/", params)
        page, token = _common_prefixes(response.body)
        found.extend(item.rstrip("/") for item in page if _VERSION.match(item.rstrip("/")))
        if not token or (limit is not None and len(found) >= limit):
            break
    return found[:limit] if limit is not None else found


def _https(url: str) -> str:
    """s3://bucket/key?md5=... to the unsigned HTTPS object URL."""
    parts = urlsplit(url)
    if parts.scheme == "s3":
        return f"{S3_BASE}/{parts.path.lstrip('/')}"
    return url


def _year(meta: Mapping[str, Any], published_at: str) -> int:
    if published_at[:4].isdigit():
        return int(published_at[:4])
    citation = meta.get("citation")
    if isinstance(citation, str):
        match = _YEAR.search(citation)
        if match:
            return int(match.group(0))
    # A record without a usable year is incomplete, not a transport failure:
    # retrying it on every resume would never make a year appear.
    raise ValidationError("the record has no usable publication year")


def _lineage(version: str, run_id: str, tool: str = "ingest-pmc") -> Lineage:
    """Who brought this body in: the named door, for this run and version."""
    return Lineage(agent="lise", tool=tool, query=version, run_id=run_id)


def _identifiers(meta: Mapping[str, Any], version: str) -> dict[str, str]:
    """Every identifier the metadata carries, as the corpus stores them.

    Resolving by PMCID alone misses a paper the corpus knows by DOI (a scout or
    the hydration bridge), and importing it again would report a new node that
    was never created.
    """
    found: dict[str, str] = {}
    candidates = (
        ("pmcid", meta.get("pmcid") or version.split(".")[0]),
        ("pmid", meta.get("pmid")),
        ("doi", meta.get("doi")),
    )
    for scheme, value in candidates:
        if value in (None, ""):
            continue
        normalised = normalize_identifier(scheme, str(value))
        if normalised:
            found[scheme] = normalised
    return found


@dataclass(frozen=True)
class PreparedVersion:
    """One version fetched and parsed but not yet written.

    It holds everything the writing half needs, so the network half can run in
    a pool without touching the corpus.
    """

    version: str
    status: str = "prepared"
    paper_id: str = ""
    meta: Mapping[str, Any] = field(default_factory=dict)
    parsed: ParsedFullText | None = None
    license_code: str = ""
    allowed_use: str = "unknown"
    problem: str = ""


@dataclass(frozen=True)
class PmcImportItem:
    """What happened to one article version."""

    version: str
    status: str
    paper_id: str = ""
    problem: str = ""
    #: Whether this attempt put a body into the corpus, so a bridge can count
    #: the texts it actually stored instead of the rows it asked about.
    full_text: bool = False


@dataclass(frozen=True)
class PmcImportReport:
    """One bulk run: counts and the per-version outcome."""

    run_id: str
    requested: int
    attached: int = 0
    known: int = 0
    #: Versions the bookmark already settled, so this invocation skipped them
    #: before any request.
    skipped_recorded: int = 0
    #: Outcomes beyond the report's row cap; the counts still include them.
    omitted: int = 0
    skipped_retracted: int = 0
    skipped_license: int = 0
    skipped_incomplete: int = 0
    not_found: int = 0
    failed: int = 0
    items: tuple[PmcImportItem, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "requested": self.requested,
            "attached": self.attached,
            "known": self.known,
            "skipped_recorded": self.skipped_recorded,
            "omitted": self.omitted,
            "skipped_retracted": self.skipped_retracted,
            "skipped_license": self.skipped_license,
            "skipped_incomplete": self.skipped_incomplete,
            "not_found": self.not_found,
            "failed": self.failed,
            "items": [
                {
                    "version": item.version,
                    "status": item.status,
                    "paper_id": item.paper_id,
                    "problem": item.problem,
                    "full_text": item.full_text,
                }
                for item in self.items
            ],
        }


class PmcOaImporter:
    """Import PMC OA article versions straight from the public S3 bucket."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        client: HttpClient,
        *,
        parser: FullTextParser | None = None,
        policy: LicensePolicy | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._client = client
        self._parser = parser or parse_jats_full_text
        self._policy = policy or LicensePolicy()

    def import_version(
        self,
        version: str,
        *,
        session_id: str,
        run_id: str,
        moment: datetime,
        topic_id: str | None = None,
    ) -> PmcImportItem:
        prepared = self._prepare_safely(version)
        try:
            return self._admit(
                prepared,
                session_id=session_id,
                run_id=run_id,
                moment=moment,
                topic_id=topic_id,
            )
        except ValidationError as exc:
            # A record the corpus refuses (no authors, no year) is incomplete,
            # not a transport failure: the run reports it apart from errors.
            return PmcImportItem(version=version, status="skipped_incomplete", problem=str(exc))
        except (IngestError, ValueError, OSError) as exc:
            return PmcImportItem(version=version, status="error", problem=str(exc))

    def _prepare_safely(self, version: str) -> PreparedVersion:
        """Prepare one version, turning any failure into a reportable state."""
        try:
            return self._prepare(version)
        except ValidationError as exc:
            return PreparedVersion(version, status="skipped_incomplete", problem=str(exc))
        except HttpNotFound as exc:
            return PreparedVersion(version, status="not_found", problem=str(exc))
        except (IngestError, ValueError, OSError) as exc:
            return PreparedVersion(version, status="error", problem=str(exc))

    def _prepare(self, version: str) -> PreparedVersion:
        """Fetch and parse one version without touching the corpus.

        This is the half that waits on the network, so it is the half a bulk run
        may do in parallel: it writes nothing and has no shared mutable state
        except the HTTP cache, which is lock-guarded.
        """
        # A paper whose declared body is already stored needs no request: the
        # artifact holds the text and the bookmark holds the progress. A digest
        # that points at a missing file stays on the path that can heal it.
        paper_id = self._store.corpus().resolve_paper({"pmcid": version.split(".")[0]})
        if paper_id is not None:
            entity = self._store.corpus().get(paper_id)
            digest = entity.payload.get("artifact_sha256") if entity is not None else None
            if isinstance(digest, str) and digest and self._artifacts.has(digest):
                return PreparedVersion(version, status="known", paper_id=paper_id)
        meta = self._metadata(version)
        if meta.get("is_retracted") is True:
            return PreparedVersion(version, meta=meta, status="skipped_retracted")
        license_code = str(meta.get("license_code") or "")
        allowed_use, rejection = self._policy.decide(license_code)
        if rejection is not None:
            return PreparedVersion(version, meta=meta, status="skipped_license", problem=rejection)
        xml_url = meta.get("xml_url")
        if not isinstance(xml_url, str) or not xml_url:
            return PreparedVersion(version, meta=meta, status="error", problem="no xml_url")
        response = self._client.get(_https(xml_url))
        parsed = self._parser(response.body)
        if len(parsed.text) < MIN_ARTICLE_CHARS:
            return PreparedVersion(
                version,
                meta=meta,
                status="skipped_incomplete",
                problem=f"body has only {len(parsed.text)} characters",
            )
        return PreparedVersion(
            version,
            meta=meta,
            status="prepared",
            parsed=parsed,
            license_code=license_code,
            allowed_use=allowed_use,
        )

    def _admit(
        self,
        prepared: PreparedVersion,
        *,
        session_id: str,
        run_id: str,
        moment: datetime,
        topic_id: str | None = None,
        tool: str = "ingest-pmc",
    ) -> PmcImportItem:
        """Write one prepared version into the corpus: the only writer's half."""
        if prepared.status != "prepared" or prepared.parsed is None:
            return PmcImportItem(
                version=prepared.version,
                status=prepared.status,
                paper_id=prepared.paper_id,
                problem=prepared.problem,
                # "known" here means the corpus already holds this paper's
                # verified body, so the item does have a full text; every other
                # early status has none.
                full_text=prepared.status == "known",
            )
        meta = prepared.meta
        version = prepared.version
        license_code = prepared.license_code
        allowed_use = prepared.allowed_use
        parsed = prepared.parsed
        identifiers = _identifiers(meta, version)
        existing = self._store.corpus().resolve_paper(identifiers) if identifiers else None
        if existing is not None:
            status, problem, filled = self._fill_missing_text(
                str(existing),
                meta,
                parsed,
                version,
                moment=moment,
                session_id=session_id,
                run_id=run_id,
                license_code=license_code,
                allowed_use=allowed_use,
                topic_id=topic_id,
                tool=tool,
            )
            # The metadata is already in hand, so a paper imported before
            # supplements were recorded still learns what it ships.
            self._discover_supplements(str(existing), meta, license_code, session_id, run_id)
            return PmcImportItem(
                version=version,
                # A known paper whose text could not be attached is not "known"
                # as an imported version: closing it would hide a paper that
                # stays textless forever.
                status=status,
                paper_id=str(existing),
                problem=problem,
                full_text=filled,
            )
        paper = self._paper(
            meta,
            parsed,
            version,
            moment,
            license_code=license_code,
            allowed_use=allowed_use,
        )
        paper_id = attach_paper(
            self._store,
            paper,
            session_id=session_id,
            audit=f"imported from {PMC_OA_BUCKET} ({version})",
            artifact_store=self._artifacts,
            artifact_text=parsed.text,
            artifact_map=parsed.offset_map,
            lineage=_lineage(version, run_id, tool),
            run_id=run_id,
            topic_id=topic_id,
        )
        self._discover_supplements(paper_id, meta, license_code, session_id, run_id)
        return PmcImportItem(version=version, status="attached", paper_id=paper_id, full_text=True)

    def _paper(
        self,
        meta: Mapping[str, Any],
        parsed: ParsedFullText,
        version: str,
        moment: datetime,
        *,
        license_code: str = "",
        allowed_use: str = "unknown",
    ) -> Paper:
        """The corpus record of one version: version metadata plus the body."""
        pmcid = str(meta.get("pmcid") or version.split(".")[0])
        pmid = meta.get("pmid")
        return Paper(
            title=parsed.title or str(meta.get("title") or ""),
            authors=parsed.authors,
            year=_year(meta, parsed.published_at),
            pmid=str(pmid) if pmid else None,
            pmcid=pmcid,
            doi=str(meta["doi"]) if meta.get("doi") else None,
            source="pmc",
            retrieved_at=moment.isoformat(),
            published_at=parsed.published_at,
            license=parsed.license or license_code,
            allowed_use=allowed_use,
        )

    def _fill_missing_text(
        self,
        paper_id: str,
        meta: Mapping[str, Any],
        parsed: ParsedFullText,
        version: str,
        *,
        moment: datetime,
        session_id: str,
        run_id: str,
        license_code: str,
        allowed_use: str,
        topic_id: str | None = None,
        tool: str = "ingest-pmc",
    ) -> tuple[str, str, bool]:
        """Give a known paper without text the body of this version.

        A paper can enter the corpus by DOI without its text (a scout, or the
        hydration bridge). The bulk import is the door that carries the body, so
        it fills the gap. A paper that already has a text keeps it: the corpus
        stores the first artifact on purpose, and a newer version must not
        silently rewrite the evidence older quotes were checked against.

        Returns the status this version deserves, a problem if any and whether
        the body was stored: a declared artifact missing from the store, or a
        version that cannot rebuild the paper, is not silently "known".
        """
        entity = self._store.corpus().get(paper_id)
        if entity is None:
            return "known", "", False
        digest = entity.payload.get("artifact_sha256")
        if isinstance(digest, str) and digest:
            if self._artifacts.has(digest):
                return "known", "", False
            # Not a refusal of this version: the paper has a body and the store
            # lost it. A retry can heal that, so it must stay retryable.
            return (
                "error",
                "the known paper declares an artifact that is missing from the store",
                False,
            )
        if not parsed.authors:
            return (
                "skipped_incomplete",
                "the known paper has no text and the version carries no authors",
                False,
            )
        try:
            paper = self._paper(
                meta,
                parsed,
                version,
                moment,
                license_code=license_code,
                allowed_use=allowed_use,
            )
        except ValidationError as exc:
            return "skipped_incomplete", f"the known paper has no text: {exc}", False
        attach_paper(
            self._store,
            paper,
            session_id=session_id,
            audit=f"filled the text of a known paper from {PMC_OA_BUCKET} ({version})",
            artifact_store=self._artifacts,
            artifact_text=parsed.text,
            artifact_map=parsed.offset_map,
            lineage=_lineage(version, run_id, tool),
            run_id=run_id,
            topic_id=topic_id,
        )
        return "known", "", True

    def _discover_supplements(
        self,
        paper_id: str,
        meta: Mapping[str, Any],
        license_code: str,
        session_id: str,
        run_id: str,
    ) -> None:
        """Record the files the metadata names; their bytes are fetched later."""
        raw = meta.get("media_urls")
        if not isinstance(raw, list) or not raw:
            return
        entries = supplement_entries(raw, license=license_code)
        if not entries:
            return
        discover_supplements(
            self._store,
            paper_id,
            entries,
            session_id=session_id,
            run_id=run_id,
        )

    def _metadata(self, version: str) -> Mapping[str, Any]:
        response = self._client.get(f"{S3_BASE}/metadata/{quote(version)}.json")
        data = response.json()
        if not isinstance(data, Mapping):
            raise ValueError(f"metadata for {version} is not an object")
        return data

    def import_versions(
        self,
        versions: Iterable[str],
        *,
        session_id: str,
        run_id: str | None = None,
        limit: int | None = None,
        workers: int = 1,
        queue: PmcQueue | None = None,
        chunk: int = 100,
        max_items: int = 10_000,
    ) -> PmcImportReport:
        """Import versions, fetching in parallel and writing in one thread.

        The corpus has one writer by design; the network is what a bulk run
        waits on, so preparing (metadata, body, parse) runs in a pool while
        admitting stays sequential and ordered like the input.

        With a bookmark each batch is planned before it is fetched and its
        outcomes are recorded after, so a killed process resumes at the batch it
        was in. A version the bookmark already settled is skipped before any
        request is made, which is the whole point of recording refusals.

        Outcomes are counted as they happen and only the first `max_items` rows
        are kept: a three-million-version run must not hold three million report
        rows in memory to print a summary. `omitted` says how many were dropped.
        """
        moment = datetime.now(UTC)
        run = run_id or "pmc-" + moment.strftime("%Y%m%dT%H%M%S")
        items: list[PmcImportItem] = []
        tally: dict[str, int] = {}
        skipped = 0

        def keep(results: Sequence[PmcImportItem]) -> None:
            for item in results:
                tally[item.status] = tally.get(item.status, 0) + 1
                if len(items) < max_items:
                    items.append(item)

        # A resume owes a retry to everything it recorded as unfinished, even
        # when the replayed source no longer lists it: the stream is a snapshot,
        # and a version that failed under it must not become unreachable.
        recorded = queue.retryable(run) if queue is not None else []
        # One run, one attempt per version: a version retried here must not be
        # fetched again when the same stream reaches it in this run.
        attempted = set(recorded)
        for start in range(0, len(recorded), max(1, chunk)):
            skipped += self._keep(
                keep,
                recorded[start : start + chunk],
                queue=queue,
                run=run,
                session_id=session_id,
                moment=moment,
                workers=workers,
            )
        batch: list[str] = []
        for index, version in enumerate(versions):
            if limit is not None and index >= limit:
                break
            batch.append(version)
            if len(batch) >= max(1, chunk):
                skipped += self._keep(
                    keep,
                    batch,
                    queue=queue,
                    run=run,
                    session_id=session_id,
                    moment=moment,
                    workers=workers,
                    skip=attempted,
                )
                batch = []
        if batch:
            skipped += self._keep(
                keep,
                batch,
                queue=queue,
                run=run,
                session_id=session_id,
                moment=moment,
                workers=workers,
                skip=attempted,
            )
        requested = sum(tally.values())
        return PmcImportReport(
            run_id=run,
            requested=requested,
            attached=tally.get("attached", 0),
            known=tally.get("known", 0),
            skipped_recorded=skipped,
            skipped_retracted=tally.get("skipped_retracted", 0),
            skipped_license=tally.get("skipped_license", 0),
            skipped_incomplete=tally.get("skipped_incomplete", 0),
            not_found=tally.get("not_found", 0),
            failed=tally.get("error", 0),
            omitted=max(0, requested - len(items)),
            items=tuple(items),
        )

    def _keep(
        self,
        keep: Callable[[Sequence[PmcImportItem]], None],
        batch: Sequence[str],
        *,
        queue: PmcQueue | None,
        run: str,
        session_id: str,
        moment: datetime,
        workers: int,
        skip: set[str] | None = None,
    ) -> int:
        """Import one batch and hand its outcomes to the run's tally."""
        count, results, _ = self._import_batch(
            batch,
            queue=queue,
            run=run,
            session_id=session_id,
            moment=moment,
            workers=workers,
            skip=skip,
        )
        keep(results)
        return count

    def _import_batch(
        self,
        batch: Sequence[str],
        *,
        queue: PmcQueue | None,
        run: str,
        session_id: str,
        moment: datetime,
        workers: int,
        skip: set[str] | None = None,
        topic_id: str | None = None,
        tool: str = "ingest-pmc",
    ) -> tuple[int, list[PmcImportItem], str]:
        """Fetch and admit one batch; return the skipped count, outcomes, run id.

        The bookmark is consulted before the network and written after the
        corpus, in that order: a crash leaves rows behind the truth, and the
        corpus is asked again on the next attempt rather than trusted blindly.
        `tool` names the door on the manifest and on every paper's lineage; the
        bulk importer and the hydration bridge share every other rule.
        """
        skipped = 0
        # One version, one request within a batch: a duplicated key in an
        # inventory costs the same metadata twice, and the bookmark has a single
        # row for it anyway.
        todo = list(dict.fromkeys(batch))
        if skip:
            todo = [version for version in todo if version not in skip]
        if queue is not None:
            settled = queue.settled_among(run, todo)
            skipped = len(settled)
            todo = [version for version in todo if version not in settled]
            if todo:
                queue.plan(run, todo)
        if not todo:
            return skipped, [], ""
        prepared: list[PreparedVersion]
        if workers > 1 and len(todo) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                prepared = list(pool.map(self._prepare_safely, todo))
        else:
            prepared = [self._prepare_safely(version) for version in todo]
        # Each batch that can touch the corpus is its own run: a manifest is
        # immutable and add_run keeps the first record of an id, so a resumed
        # run cannot share one. A batch of pure refusals writes no manifest.
        corpus_run = ""
        if any(one.status == "prepared" for one in prepared):
            corpus_run = f"{run}-{uuid4().hex[:12]}"
            self._store.add_run(
                corpus_run,
                payload={
                    "tool": tool,
                    "bookmark_run_id": run,
                    "requested": len(todo),
                },
            )
        results = [
            self._admit_safely(
                one,
                session_id=session_id,
                run_id=corpus_run,
                moment=moment,
                topic_id=topic_id,
                tool=tool,
            )
            for one in prepared
        ]
        if queue is not None:
            queue.record_many(
                run,
                [
                    (
                        item.version,
                        item.status,
                        item.paper_id,
                        item.problem,
                        corpus_run if item.status in ("attached", "known") else "",
                    )
                    for item in results
                ],
            )
        return skipped, results, corpus_run

    def import_batch(
        self,
        versions: Sequence[str],
        *,
        session_id: str,
        run_id: str,
        topic_id: str | None = None,
        workers: int = 1,
    ) -> tuple[str, list[PmcImportItem]]:
        """Fetch and admit one batch on behalf of the hydration bridge.

        The bridge owns the plan and its bookmark; this call owns the corpus:
        it writes one manifest for the batch and returns its id (empty when the
        batch stored nothing), so the caller can record what each of its rows
        became. Admission is the same code the bulk import runs, so the licence,
        retraction and provenance rules cannot drift between the two doors.
        """
        _, results, corpus_run = self._import_batch(
            versions,
            queue=None,
            run=run_id,
            session_id=session_id,
            moment=datetime.now(UTC),
            workers=workers,
            topic_id=topic_id,
            tool="hydrate-pmc",
        )
        return corpus_run, results

    def _admit_safely(
        self,
        prepared: PreparedVersion,
        *,
        session_id: str,
        run_id: str,
        moment: datetime,
        topic_id: str | None = None,
        tool: str = "ingest-pmc",
    ) -> PmcImportItem:
        """Admit one prepared version, turning a refusal into a reportable item."""
        try:
            return self._admit(
                prepared,
                session_id=session_id,
                run_id=run_id,
                moment=moment,
                topic_id=topic_id,
                tool=tool,
            )
        except ValidationError as exc:
            return PmcImportItem(
                version=prepared.version, status="skipped_incomplete", problem=str(exc)
            )
        except (IngestError, ValueError, OSError) as exc:
            return PmcImportItem(version=prepared.version, status="error", problem=str(exc))
