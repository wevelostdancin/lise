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
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from lise.artifacts import ArtifactStore
from lise.ingest.errors import IngestError
from lise.ingest.http import HttpClient
from lise.ingest.license import LicensePolicy
from lise.ingest.pipeline import FullTextParser, ParsedFullText, parse_jats_full_text
from lise.ingest.supplements import supplement_entries
from lise.ingest.xml import parse_xml
from lise.kernel import LiseStore
from lise.models import Paper, ValidationError
from lise.service import attach_paper, discover_supplements

__all__ = [
    "INVENTORY_PREFIX",
    "PMC_OA_BUCKET",
    "PMC_OA_HOST",
    "PmcImportItem",
    "PmcImportReport",
    "PmcOaImporter",
    "PreparedVersion",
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
    raise ValueError("the record has no usable publication year")


@dataclass(frozen=True)
class PreparedVersion:
    """One version fetched and parsed but not yet written.

    It holds everything the writing half needs, so the network half can run in
    a pool without touching the corpus.
    """

    version: str
    status: str = "prepared"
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


@dataclass(frozen=True)
class PmcImportReport:
    """One bulk run: counts and the per-version outcome."""

    run_id: str
    requested: int
    attached: int = 0
    known: int = 0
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
    ) -> PmcImportItem:
        prepared = self._prepare_safely(version)
        try:
            return self._admit(prepared, session_id=session_id, run_id=run_id, moment=moment)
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
        except (IngestError, ValueError, OSError) as exc:
            return PreparedVersion(version, status="error", problem=str(exc))

    def _prepare(self, version: str) -> PreparedVersion:
        """Fetch and parse one version without touching the corpus.

        This is the half that waits on the network, so it is the half a bulk run
        may do in parallel: it writes nothing and has no shared mutable state
        except the HTTP cache, which is lock-guarded.
        """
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
    ) -> PmcImportItem:
        """Write one prepared version into the corpus: the only writer's half."""
        if prepared.status != "prepared" or prepared.parsed is None:
            return PmcImportItem(
                version=prepared.version,
                status=prepared.status,
                problem=prepared.problem,
            )
        meta = prepared.meta
        version = prepared.version
        license_code = prepared.license_code
        allowed_use = prepared.allowed_use
        parsed = prepared.parsed
        pmcid = str(meta.get("pmcid") or version.split(".")[0])
        existing = self._store.corpus().resolve_paper({"pmcid": pmcid})
        if existing is not None:
            # The metadata is already in hand, so a paper imported before
            # supplements were recorded still learns what it ships.
            self._discover_supplements(str(existing), meta, license_code, session_id, run_id)
            return PmcImportItem(version=version, status="known", paper_id=str(existing))
        year = _year(meta, parsed.published_at)
        pmid = meta.get("pmid")
        paper = Paper(
            title=parsed.title or str(meta.get("title") or ""),
            authors=parsed.authors,
            year=year,
            pmid=str(pmid) if pmid else None,
            pmcid=pmcid,
            doi=str(meta["doi"]) if meta.get("doi") else None,
            source="pmc",
            retrieved_at=moment.isoformat(),
            published_at=parsed.published_at,
            license=parsed.license or license_code,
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
            run_id=run_id,
        )
        self._discover_supplements(paper_id, meta, license_code, session_id, run_id)
        return PmcImportItem(version=version, status="attached", paper_id=paper_id)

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
    ) -> PmcImportReport:
        """Import versions, fetching in parallel and writing in one thread.

        The corpus has one writer by design; the network is what a bulk run
        waits on, so preparing (metadata, body, parse) runs in a pool while
        admitting stays sequential and ordered like the input.
        """
        moment = datetime.now(UTC)
        run = run_id or "pmc-" + moment.strftime("%Y%m%dT%H%M%S")
        chosen: list[str] = []
        for index, version in enumerate(versions):
            if limit is not None and index >= limit:
                break
            chosen.append(version)
        prepared: list[PreparedVersion]
        if workers > 1 and len(chosen) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                prepared = list(pool.map(self._prepare_safely, chosen))
        else:
            prepared = [self._prepare_safely(version) for version in chosen]
        items: list[PmcImportItem] = []
        for one in prepared:
            try:
                items.append(self._admit(one, session_id=session_id, run_id=run, moment=moment))
            except ValidationError as exc:
                items.append(
                    PmcImportItem(
                        version=one.version, status="skipped_incomplete", problem=str(exc)
                    )
                )
            except (IngestError, ValueError, OSError) as exc:
                items.append(PmcImportItem(version=one.version, status="error", problem=str(exc)))
        return PmcImportReport(
            run_id=run,
            requested=len(items),
            attached=sum(1 for item in items if item.status == "attached"),
            known=sum(1 for item in items if item.status == "known"),
            skipped_retracted=sum(1 for item in items if item.status == "skipped_retracted"),
            skipped_license=sum(1 for item in items if item.status == "skipped_license"),
            skipped_incomplete=sum(1 for item in items if item.status == "skipped_incomplete"),
            not_found=sum(1 for item in items if item.status == "not_found"),
            failed=sum(1 for item in items if item.status == "error"),
            items=tuple(items),
        )
