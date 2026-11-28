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
from concurrent.futures import ThreadPoolExecutor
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
        include_figures: bool = False,
        workers: int = 1,
    ) -> SupplementReport:
        """Fetch the bytes of each row, reporting per file instead of failing.

        The licence gate is decided before any request, downloads run in a pool
        (waiting on the network is what a bulk fetch actually does), and the
        corpus is written by this one thread afterwards. Raster figures and
        video are skipped unless include_figures is set or kinds names them.
        """
        wanted = {_suffix(kind) for kind in kinds} if kinds else None
        plans: list[tuple[Mapping[str, Any], str, str]] = []
        kind_problems: list[str | None] = []
        for row in rows:
            filename = str(row["filename"])
            suffix = _suffix(filename)
            if wanted is not None and suffix not in wanted:
                continue
            kind_problem: str | None = None
            if wanted is None and not include_figures and suffix in _FIG_VIDEO_SUFFIXES:
                kind_problem = (
                    f"figure or video suffix {suffix!r} is skipped by default; "
                    "pass include_figures or select it with kinds"
                )
            kind_problems.append(kind_problem)
            plans.append((row, str(row["paper_id"]), filename))
        gates = [self._gate(row) for row, _, _ in plans]
        downloads = [
            (paper_id, filename, s3_https(str(row.get("source_url") or "")))
            for (row, paper_id, filename), gate, kind_problem in zip(
                plans, gates, kind_problems, strict=True
            )
            if gate is None and kind_problem is None
        ]
        blobs: dict[tuple[str, str], bytes | str] = {}
        if downloads:
            if workers > 1 and len(downloads) > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    outcomes = list(pool.map(self._download, downloads))
            else:
                outcomes = [self._download(one) for one in downloads]
            for (paper_id, filename, _), outcome in zip(downloads, outcomes, strict=True):
                blobs[(paper_id, filename)] = outcome
        items: list[SupplementItem] = []
        for (_row, paper_id, filename), gate, kind_problem in zip(
            plans, gates, kind_problems, strict=True
        ):
            if gate is not None:
                items.append(self._skip(paper_id, filename, gate))
            elif kind_problem is not None:
                # SKIPPED_KIND is a report status and is never stored: the row
                # stays discovered, so a later opt-in can still fetch it.
                items.append(
                    SupplementItem(paper_id, filename, SKIPPED_KIND, problem=kind_problem),
                )
            else:
                items.append(
                    self._record(paper_id, filename, blobs[(paper_id, filename)], run_id=run_id)
                )
        return SupplementReport(run_id=run_id, items=tuple(items))

    def _gate(self, row: Mapping[str, Any]) -> str | None:
        """Why this supplement may not be fetched, or None when it may."""
        allowed_use = str(row.get("allowed_use") or "unknown")
        if allowed_use == "non_commercial" and not self._policy.allow_non_commercial:
            return "non-commercial supplement is disabled; pass allow_non_commercial"
        if allowed_use not in ("open", "non_commercial") and not (
            allowed_use == "unknown" and self._policy.allow_unknown
        ):
            # An unknown licence is not open: the bytes stay where they are.
            return f"supplement licence {row.get('license') or 'unknown'!r} is not open"
        return None

    def _skip(self, paper_id: str, filename: str, problem: str) -> SupplementItem:
        """Record a licence refusal without a request."""
        self._store.corpus().mark_supplement(
            paper_id, filename, status="skipped_license", problem=problem
        )
        return SupplementItem(paper_id, filename, "skipped_license", problem=problem)

    def _download(self, plan: tuple[str, str, str]) -> bytes | str:
        """Download one file; a failure becomes a message, not an exception."""
        _, _, url = plan
        try:
            return self._client.get(url).body
        except (IngestError, OSError, ValueError) as exc:
            return f"{type(exc).__name__}: {exc}"

    def _record(
        self,
        paper_id: str,
        filename: str,
        outcome: bytes | str,
        *,
        run_id: str,
    ) -> SupplementItem:
        """Store the bytes or record why they are not here."""
        corpus = self._store.corpus()
        if not isinstance(outcome, bytes):
            corpus.mark_supplement(
                paper_id, filename, status="error", problem=outcome, run_id=run_id
            )
            return SupplementItem(paper_id, filename, "error", problem=outcome)
        if not outcome:
            # A zero-byte file is a failed transfer, not a supplement.
            problem = "supplement body is empty"
            corpus.mark_supplement(
                paper_id, filename, status="error", problem=problem, run_id=run_id
            )
            return SupplementItem(paper_id, filename, "error", problem=problem)
        if len(outcome) > self._max_bytes:
            problem = f"supplement is {len(outcome)} bytes, over the {self._max_bytes} limit"
            corpus.mark_supplement(
                paper_id, filename, status="error", problem=problem, run_id=run_id
            )
            return SupplementItem(paper_id, filename, "error", problem=problem)
        reference = self._artifacts.put_bytes(outcome)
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


#: Raster figures and video are not supplements the corpus reads: by default
#: their bytes stay with the source unless the caller asks for them. Kept next
#: to _suffix so a caller's kind filter and a file name compare the same way.
_FIG_VIDEO_SUFFIXES = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".tif",
    ".tiff",
    ".svg",
    ".mp4",
    ".mov",
)


def _suffix(name: str) -> str:
    """The lowercase extension of a file name or of a caller's kind filter."""
    cleaned = name.strip().lower()
    if cleaned.startswith("."):
        return cleaned
    suffix = PurePosixPath(cleaned).suffix.lower()
    return suffix or f".{cleaned}"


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
