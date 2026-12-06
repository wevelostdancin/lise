"""Build and fetch corpus packs without leaving the machine.

A build reads a local literature lake, admits only works whose license allows
redistribution, and writes the same deterministic archive the export path
already writes. No claim is ever invented here: a corpus pack carries paper
metadata and, when supplied, the open texts themselves - claims still have to
be read out of those texts by a later, provenance-checked step.

Fetch is the offline counterpart: download a release asset, check its sha256
against SHA256SUMS (or an explicit digest) and install it with an atomic
rename. Nothing is trusted before the digest matches.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import urlopen

from lise.artifacts import normalize_text, sha256_of
from lise.models import Paper, ValidationError, canonical_payload, identity_key
from lise.packs import (
    _ARTIFACTS,
    _ENTITIES,
    _FACTS,
    _LINKS,
    _MANIFEST,
    _TOPICS,
    FORMAT_VERSION,
    _canonical_json,
    _jsonl,
    _merkle,
    _write_archive,
)

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_LICENSE_ALLOW",
    "BuildReport",
    "FetchReport",
    "build_pack",
    "fetch_pack",
    "license_family",
]

#: GitHub Release assets; tests and offline mirrors override this with file://.
DEFAULT_BASE_URL = "https://github.com/wevelostdancin/lise/releases/latest/download"
#: Only these families may travel inside a corpus pack by default.
DEFAULT_LICENSE_ALLOW: tuple[str, ...] = ("cc0", "cc-by", "cc-by-sa")
_OPEN_FAMILIES = frozenset(DEFAULT_LICENSE_ALLOW)

#: A deterministic archive cannot carry a wall-clock timestamp. The lake data
#: supplies every other field; this one states "no time was recorded here".
_BUILT_AT = "1970-01-01T00:00:00Z"
_TOKEN = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_HEX = frozenset("0123456789abcdef")
_MAX_ARTIFACT_CHARS = 64 * 1024 * 1024
_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
_UNKNOWN_AUTHOR = "unknown"


@dataclass(frozen=True)
class BuildReport:
    """What a build considered, admitted, wrote and refused."""

    selected: int
    written_papers: int
    written_artifacts: int
    skipped: dict[str, int]
    sha256: str
    out: str

    def as_dict(self) -> dict[str, Any]:
        """The CLI-shaped copy of this report."""
        return asdict(self)


@dataclass(frozen=True)
class FetchReport:
    """What a verified fetch installed and where."""

    name: str
    path: Path
    sha256: str
    bytes: int

    def as_dict(self) -> dict[str, Any]:
        """The CLI-shaped copy of this report."""
        return {
            "name": self.name,
            "path": str(self.path),
            "sha256": self.sha256,
            "bytes": self.bytes,
        }


def license_family(text: str | None) -> str:
    """Name the license family, or 'unknown' when no known terms apply.

    More specific families are tested first: a CC-BY-NC statement must never
    fall through to the permissive CC-BY family just because it shares a
    prefix. The result describes the text, not a permission: the allowlist
    decides what may actually travel.
    """
    value = " ".join((text or "").lower().split())
    if not value:
        return "unknown"
    if re.search(r"(?:^|[^a-z0-9])(?:nc|by[-_ ]?nc|non[-_ ]?commercial)(?:[^a-z0-9]|$)", value):
        return "cc-by-nc"
    if re.search(r"(?:^|[^a-z0-9])(?:nd|no[-_ ]?deriv(?:ative)?s?)(?:[^a-z0-9]|$)", value):
        return "cc-by-nd"
    if re.search(r"(?:^|[^a-z0-9])cc0(?:[^a-z0-9]|$)|public[-_ ]?domain", value):
        return "cc0"
    if re.search(r"(?:^|[^a-z0-9])(?:cc[-_ ]?by[-_ ]?sa|by[-_ ]?sa)(?:[^a-z0-9]|$)", value):
        return "cc-by-sa"
    if re.search(r"(?:^|[^a-z0-9])(?:cc[-_ ]?by|by)(?:[^a-z0-9]|$)", value):
        return "cc-by"
    return "unknown"


def _parse_allow(values: Any) -> frozenset[str]:
    """Normalize a comma-separated allowlist, refusing unknown families."""
    if values is None:
        values = DEFAULT_LICENSE_ALLOW
    if isinstance(values, str):
        values = values.split(",")
    families: set[str] = set()
    for value in values:
        family = license_family(str(value))
        if family not in _OPEN_FAMILIES:
            raise ValidationError(
                f"license {value!r} is not one of {', '.join(DEFAULT_LICENSE_ALLOW)}"
            )
        families.add(family)
    return frozenset(families)


@dataclass(frozen=True)
class _Candidate:
    """The real lake row, with nothing inferred that the lake did not say."""

    work_id: str
    title: str
    abstract: str
    year: int | None
    published_day: str
    doi: str
    pmid: str
    pmcid: str
    arxiv_id: str
    license: str
    is_oa: bool


def _read_lake(lake: Path) -> list[_Candidate]:
    """Read every work from an existing lake, opened strictly read-only."""
    path = Path(lake)
    if not path.is_file():
        raise ValidationError(f"lake not found: {path}")
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            connection.row_factory = sqlite3.Row
            rows = connection.execute("SELECT * FROM works").fetchall()
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise ValidationError(f"{path} is not a readable lake: {exc}") from exc
    return [
        _Candidate(
            work_id=str(row["work_id"]),
            title=str(row["title"] or ""),
            abstract=str(row["abstract"] or ""),
            year=None if row["year"] is None else int(row["year"]),
            published_day=str(row["published_day"] or ""),
            doi=str(row["doi"] or ""),
            pmid=str(row["pmid"] or ""),
            pmcid=str(row["pmcid"] or ""),
            arxiv_id=str(row["arxiv_id"] or ""),
            license=str(row["license"] or ""),
            is_oa=bool(row["is_oa"]),
        )
        for row in rows
    ]


def _query_terms(query: str) -> tuple[str, ...]:
    terms = tuple(dict.fromkeys(term.lower() for term in _TOKEN.findall(query)))
    if not terms:
        raise ValidationError("query has no searchable term")
    return terms


def _alternatives(ontology: Path | None, terms: tuple[str, ...]) -> dict[str, set[str]]:
    """Map each query term to itself plus any ontology synonyms of the same curie."""
    mapped = {term: {term} for term in terms}
    if ontology is None:
        return mapped
    path = Path(ontology)
    if not path.is_file():
        raise ValidationError(f"ontology not found: {path}")
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            for term in terms:
                curies = [
                    str(row[0])
                    for row in connection.execute(
                        "SELECT curie FROM ontology_terms WHERE lower(form) = ?", (term,)
                    )
                ]
                for curie in curies:
                    for row in connection.execute(
                        "SELECT form FROM ontology_terms WHERE curie = ?", (curie,)
                    ):
                        form = str(row[0]).lower()
                        if _TOKEN.fullmatch(form):
                            mapped[term].add(form)
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise ValidationError(f"{path} is not a readable ontology: {exc}") from exc
    return mapped


def _matches(candidate: _Candidate, alternatives: dict[str, set[str]]) -> int:
    """Score a work; zero means it is not a candidate at all."""
    title = set(_TOKEN.findall(candidate.title.lower()))
    abstract = set(_TOKEN.findall(candidate.abstract.lower()))
    score = 0
    for forms in alternatives.values():
        if not forms & (title | abstract):
            return 0
        score += 2 * len(forms & title) + len(forms & abstract)
    return score


def _artifact_text(artifacts_dir: Path | None, work_id: str) -> str | None:
    """Read <work_id>.txt from the artifact directory, with unsafe ids skipped.

    Work ids from a lake carry identifiers such as 'doi:10.1/x'; the slash is
    flattened, so the on-disk name is a deterministic slug of the id.
    """
    if artifacts_dir is None:
        return None
    slug = re.sub(r"[^A-Za-z0-9._-]", "_", work_id).strip("._-")
    if not slug:
        return None
    path = Path(artifacts_dir) / f"{slug}.txt"
    if path.is_symlink() or not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            text = handle.read(_MAX_ARTIFACT_CHARS + 1)
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"artifact {path.name} is not readable UTF-8: {exc}") from exc
    if len(text) > _MAX_ARTIFACT_CHARS:
        raise ValidationError(f"artifact {path.name} exceeds the size budget")
    return normalize_text(text)


def _external_ids(candidate: _Candidate) -> dict[str, str]:
    """Identifiers the lake actually carries, preferring the typed columns."""
    values = {
        "doi": candidate.doi,
        "pmid": candidate.pmid,
        "pmcid": candidate.pmcid,
        "arxiv_id": candidate.arxiv_id,
    }
    if not any(values.values()) and ":" in candidate.work_id:
        scheme, value = candidate.work_id.split(":", 1)
        if scheme in values and value:
            values[scheme] = value
    return {key: value for key, value in values.items() if value}


def _paper_payload(candidate: _Candidate, text: str | None) -> dict[str, Any] | None:
    """Validate one lake row into a stored paper payload, or refuse it.

    The lake has no author column; an explicit 'unknown' is recorded instead
    of inventing a person. A work with no identifier and no text has no way to
    name itself, so it is refused rather than given a fabricated id.
    """
    identifiers = _external_ids(candidate)
    digest = sha256_of(text) if text is not None else None
    local_id = None
    if not identifiers:
        local_id = "lake-" + hashlib.sha256(candidate.work_id.encode()).hexdigest()[:16]
        if digest is None:
            return None
    if candidate.year is None or not 1500 <= candidate.year <= 2100:
        return None
    paper = Paper(
        title=candidate.title or candidate.work_id,
        authors=(_UNKNOWN_AUTHOR,),
        year=candidate.year,
        abstract=candidate.abstract[:3000],
        doi=identifiers.get("doi"),
        pmid=identifiers.get("pmid"),
        pmcid=identifiers.get("pmcid"),
        arxiv_id=identifiers.get("arxiv_id"),
        local_id=local_id,
        source="local_file",
        published_at=candidate.published_day,
        license=candidate.license,
        allowed_use="open",
        artifact_sha256=digest,
    )
    return canonical_payload("paper", asdict(paper))


def build_pack(
    *,
    domain: str,
    lake: Path,
    query: str,
    limit: int,
    out: Path,
    ontology: Path | None = None,
    artifacts_dir: Path | None = None,
    license_allow: Any = DEFAULT_LICENSE_ALLOW,
) -> BuildReport:
    """Write one deterministic corpus pack from a local literature lake.

    Args:
        domain: Topic domain recorded in the pack manifest and topic row.
        lake: Path to an existing lise-lake SQLite database (read-only).
        query: Search terms; every term must occur in a work's title or abstract.
        limit: Maximum number of query candidates to consider.
        out: Archive path; its parent directory is created.
        ontology: Optional offline ontology index whose synonym forms widen each term.
        artifacts_dir: Directory of <work_id>.txt open texts to ship.
        license_allow: Comma-separated open license families to admit.

    Returns:
        What was selected, admitted, written and refused, plus the archive digest.
    """
    if limit < 1:
        raise ValidationError("limit must be at least 1")
    allow = _parse_allow(license_allow)
    terms = _query_terms(query)
    alternatives = _alternatives(ontology, terms)
    ranked = sorted(
        (
            (score, candidate)
            for candidate in _read_lake(lake)
            if (score := _matches(candidate, alternatives)) > 0
        ),
        key=lambda item: (-item[0], -(item[1].year or 0), item[1].work_id),
    )
    candidates = [candidate for _score, candidate in ranked[:limit]]
    skipped: dict[str, int] = {}
    admitted: list[tuple[_Candidate, dict[str, Any], str | None]] = []
    for candidate in candidates:
        if not candidate.is_oa:
            reason = "not_open_access"
        elif license_family(candidate.license) not in allow:
            reason = "license_not_allowed"
        else:
            reason = ""
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        text = _artifact_text(artifacts_dir, candidate.work_id)
        payload = _paper_payload(candidate, text)
        if payload is None:
            reason = "no_identifier_or_year"
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        admitted.append((candidate, payload, text))

    topic_id = "pack-" + hashlib.sha256(f"{domain}|{query}".encode()).hexdigest()[:16]
    rows: list[dict[str, Any]] = []
    texts: dict[str, bytes] = {}
    licenses: dict[str, int] = {}
    for candidate, payload, text in sorted(admitted, key=lambda item: item[0].work_id):
        key = identity_key("paper", payload) or f"paper:local:{candidate.work_id}"
        rows.append(
            {
                "id": key,
                "kind": "paper",
                "topic_id": topic_id,
                "session_id": None,
                "created_at": _BUILT_AT,
                "payload": payload,
            }
        )
        license_name = str(payload.get("license") or "unknown")
        licenses[license_name] = licenses.get(license_name, 0) + 1
        if text is not None:
            digest = str(payload["artifact_sha256"])
            texts[_ARTIFACTS + digest + ".txt"] = text.encode("utf-8")

    topics = [
        {
            "id": topic_id,
            "title": domain,
            "question": query,
            "created_at": _BUILT_AT,
            "domain": domain,
        }
    ]
    members: dict[str, bytes] = {
        _ENTITIES: _jsonl(rows),
        _LINKS: _jsonl([]),
        _TOPICS: _jsonl(topics),
        _FACTS: _jsonl([]),
        **texts,
    }
    counts = {
        "paper": len(rows),
        "links": 0,
        "topics": len(topics),
        "artifacts": len(texts),
        "session_facts": 0,
    }
    manifest = {
        "format_version": FORMAT_VERSION,
        "domain": domain,
        "counts": dict(sorted(counts.items())),
        "licenses": dict(sorted(licenses.items())),
        "merkle_sha256": _merkle(members),
        "created_at": _BUILT_AT,
    }
    members[_MANIFEST] = _canonical_json(manifest).encode("utf-8")
    destination = Path(out)
    _write_archive(destination, members)
    return BuildReport(
        selected=len(candidates),
        written_papers=len(rows),
        written_artifacts=len(texts),
        skipped=dict(sorted(skipped.items())),
        sha256=hashlib.sha256(destination.read_bytes()).hexdigest(),
        out=str(destination),
    )


def _safe_name(name: str) -> str:
    if not isinstance(name, str) or _SAFE_NAME.fullmatch(name) is None or name in {".", ".."}:
        raise ValidationError(f"unsafe pack name {name!r}")
    return name


def _asset_url(base_url: str, filename: str) -> str:
    return base_url.rstrip("/") + "/" + quote(filename)


def _download(url: str) -> bytes:
    try:
        # Releases use https; file:// is an explicit offline-mirror choice.
        # The digest gate below, not the scheme, decides what may be installed.
        with urlopen(url, timeout=30) as response:  # nosec B310
            data = response.read(_MAX_DOWNLOAD_BYTES + 1)
    except (OSError, ValueError) as exc:
        raise ValidationError(f"cannot download {url}: {exc}") from exc
    if len(data) > _MAX_DOWNLOAD_BYTES:
        raise ValidationError(f"download exceeds the size budget: {url}")
    return data


def _digest(value: str) -> str:
    digest = str(value).strip().lower()
    if len(digest) != 64 or any(char not in _HEX for char in digest):
        raise ValidationError("--sha256 must be a 64-character hex digest")
    return digest


def _expected_from_sums(data: bytes, filename: str) -> str:
    """Find one exact filename in a coreutils-style SHA256SUMS file."""
    for line in data.decode("utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if filename not in {part.lstrip("*") for part in parts[1:]}:
            continue
        candidate = parts[0].lower()
        if len(candidate) != 64 or any(char not in _HEX for char in candidate):
            raise ValidationError(f"checksums entry for {filename} is not a sha256 digest")
        return candidate
    raise ValidationError(f"checksums file has no entry for {filename}")


def fetch_pack(
    name: str,
    *,
    out_dir: Path | None = None,
    base_url: str = DEFAULT_BASE_URL,
    checksums_url: str | None = None,
    sha256: str | None = None,
) -> FetchReport:
    """Download one release asset, verify it, then install it atomically.

    An explicit sha256 replaces the SHA256SUMS lookup. No file is installed
    unless the digest compares equal with hmac.compare_digest.
    """
    safe = _safe_name(name)
    filename = safe + ".pack"
    data = _download(_asset_url(base_url, filename))
    if sha256 is not None:
        expected = _digest(sha256)
    else:
        sums = _download(checksums_url or _asset_url(base_url, "SHA256SUMS"))
        expected = _expected_from_sums(sums, filename)
    actual = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(actual, expected):
        raise ValidationError(
            f"sha256 mismatch for {filename}: expected {expected[:12]}, got {actual[:12]}"
        )
    directory = Path(out_dir) if out_dir is not None else Path.cwd()
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / filename
    if destination.resolve().parent != directory.resolve():
        raise ValidationError(f"unsafe pack name {name!r}")
    partial = directory / (filename + ".partial")
    try:
        partial.write_bytes(data)
        os.replace(partial, destination)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return FetchReport(name=safe, path=destination, sha256=actual, bytes=len(data))
