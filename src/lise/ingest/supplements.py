"""Supplementary material: discovered from metadata, fetched on request.

An article ships tables, spreadsheets and microscopy next to its text. The
metadata names the files, so discovery costs no extra request; the bytes are
fetched only when asked, because one supplement can outweigh a thousand texts.

Licence applies to the supplement as the source stated it for the article: a
non-commercial statement is refused unless the caller opted in, and an unknown
licence is not open.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

from lise.artifacts import ArtifactStore
from lise.ingest.errors import IngestError
from lise.ingest.http import HttpClient
from lise.ingest.license import LicensePolicy, classify_license
from lise.kernel import LiseStore

__all__ = [
    "MAX_SUPPLEMENT_BYTES",
    "SKIPPED_KIND",
    "SupplementFetcher",
    "SupplementItem",
    "SupplementReport",
    "filename_of",
    "media_type_of",
    "s3_https",
]

#: One supplement larger than this is refused by default: a video of a whole
#: experiment is not something a corpus should pull by accident.
MAX_SUPPLEMENT_BYTES = 50 * 1024 * 1024

#: A status for a file the caller filtered out; it is never stored.
SKIPPED_KIND = "skipped_kind"

#: The media types a corpus can name without a network lookup.
_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".txt": "text/plain",
    ".zip": "application/zip",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
}


def s3_https(url: str) -> str:
    """Turn an s3:// bucket URL into the unsigned HTTPS object URL."""
    parts = urlsplit(url)
    if parts.scheme == "s3":
        return f"https://{parts.netloc}.s3.amazonaws.com/{parts.path.lstrip('/')}"
    return url


def filename_of(url: str) -> str:
    """The file name a source URL points at, without its query."""
    path = urlsplit(url).path
    name = unquote(PurePosixPath(path).name)
    return name


def media_type_of(filename: str) -> str:
    """A media type guessed from the extension, or an empty string."""
    return _MEDIA_TYPES.get(PurePosixPath(filename).suffix.lower(), "")


@dataclass(frozen=True)
class SupplementItem:
    """What happened to one supplement."""

    paper_id: str
    filename: str
    status: str
    bytes: int = 0
    sha256: str = ""
    problem: str = ""

    def as_dict(self) -> dict[str, Any]:
        """A JSON-friendly report row."""
        return {
            "paper_id": self.paper_id,
            "filename": self.filename,
            "status": self.status,
            "bytes": self.bytes,
            "sha256": self.sha256,
            "problem": self.problem,
        }


@dataclass(frozen=True)
class SupplementReport:
    """The outcome of one fetch run."""

    run_id: str
    items: tuple[SupplementItem, ...] = ()

    def counts(self) -> dict[str, int]:
        """Count items by status, with the total."""
        counts = {"requested": len(self.items)}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        return counts

    def as_dict(self) -> dict[str, Any]:
        """A JSON-friendly report."""
        return {
            "run_id": self.run_id,
            "counts": self.counts(),
            "items": [item.as_dict() for item in self.items],
        }


class SupplementFetcher:
    """Downloads the supplements the corpus has discovered."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        client: HttpClient,
        *,
        policy: LicensePolicy | None = None,
        max_bytes: int = MAX_SUPPLEMENT_BYTES,
    ) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        self._store = store
        self._artifacts = artifacts
        self._client = client
        self._policy = policy or LicensePolicy()
        self._max_bytes = max_bytes

    def fetch(
        self,
        rows: Iterable[Mapping[str, Any]],
        *,
        run_id: str,
        kinds: Sequence[str] | None = None,
    ) -> SupplementReport:
        """Fetch the bytes of each row, reporting per file instead of failing."""
        items: list[SupplementItem] = []
        for row in rows:
            filename = str(row["filename"])
            paper_id = str(row["paper_id"])
            if kinds and _suffix(filename) not in {_suffix(kind) for kind in kinds}:
                continue
            items.append(self._fetch_one(row, paper_id=paper_id, filename=filename, run_id=run_id))
        return SupplementReport(run_id=run_id, items=tuple(items))

    def _fetch_one(
        self,
        row: Mapping[str, Any],
        *,
        paper_id: str,
        filename: str,
        run_id: str,
    ) -> SupplementItem:
        """Fetch one supplement and record what happened to it."""
        corpus = self._store.corpus()
        allowed_use = str(row.get("allowed_use") or "unknown")
        if allowed_use == "non_commercial" and not self._policy.allow_non_commercial:
            problem = "non-commercial supplement is disabled; pass allow_non_commercial"
            corpus.mark_supplement(paper_id, filename, status="skipped_license", problem=problem)
            return SupplementItem(paper_id, filename, "skipped_license", problem=problem)
        if allowed_use not in ("open", "non_commercial"):
            # An unknown licence is not open: the bytes stay where they are.
            problem = f"supplement licence {row.get('license') or 'unknown'!r} is not open"
            corpus.mark_supplement(paper_id, filename, status="skipped_license", problem=problem)
            return SupplementItem(paper_id, filename, "skipped_license", problem=problem)
        url = str(row.get("source_url") or "")
        try:
            response = self._client.get(s3_https(url))
        except (IngestError, OSError, ValueError) as exc:
            problem = f"{type(exc).__name__}: {exc}"
            corpus.mark_supplement(
                paper_id, filename, status="error", problem=problem, run_id=run_id
            )
            return SupplementItem(paper_id, filename, "error", problem=problem)
        data = response.body
        if len(data) > self._max_bytes:
            problem = f"supplement is {len(data)} bytes, over the {self._max_bytes} limit"
            corpus.mark_supplement(
                paper_id, filename, status="error", problem=problem, run_id=run_id
            )
            return SupplementItem(paper_id, filename, "error", problem=problem)
        reference = self._artifacts.put_bytes(data)
        moment = datetime.now(UTC).isoformat()
        corpus.mark_supplement(
            paper_id,
            filename,
            status="fetched",
            artifact_sha256=reference.sha256,
            bytes=reference.bytes,
            retrieved_at=moment,
            run_id=run_id,
        )
        return SupplementItem(
            paper_id,
            filename,
            "fetched",
            bytes=reference.bytes,
            sha256=reference.sha256,
        )


def _suffix(name: str) -> str:
    """The lowercase extension of a file name or of a caller's kind filter."""
    return PurePosixPath(name).suffix.lower() if "." in name else f".{name.lower()}"


def allowed_use_of(license_text: str) -> str:
    """The allowed use a licence statement grants, as the corpus records it."""
    return classify_license(license_text)


def supplement_entries(media_urls: Sequence[Any], *, license: str) -> list[dict[str, Any]]:
    """Describe the supplements named by a metadata object, without fetching them."""
    entries: list[dict[str, Any]] = []
    for raw in media_urls:
        if not isinstance(raw, str) or not raw:
            continue
        filename = filename_of(raw)
        if not filename:
            continue
        entries.append(
            {
                "filename": filename,
                "source_url": raw,
                "media_type": media_type_of(filename),
                "license": license,
                "allowed_use": classify_license(license),
            }
        )
    return entries
