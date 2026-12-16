"""Typed facts and risk flags at the literature/database seam.

A DbFact is a database record, never a literature claim: it carries the
release, the record URI, the digest of the raw bytes and the licence under
which those bytes may be reused. Every one of those is mandatory: a fact that
cannot say where it came from is refused rather than recorded as uncertain.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from lise.models import MAX_PAYLOAD_BYTES, ValidationError

__all__ = [
    "CURIE_PATTERN",
    "FACET_KINDS",
    "LICENSE_ALLOWLIST",
    "SOURCE_DBS",
    "DbFact",
    "LicenseError",
    "RawRecord",
    "RecordIntegrityError",
    "ValidationError",
    "WetLabRiskFlag",
    "canonical_json",
]

#: CURIEs are short, prefixed identifiers; the local part keeps its spelling.
CURIE_PATTERN: re.Pattern[str] = re.compile(
    r"^[A-Za-z][A-Za-z0-9._-]*:[A-Za-z0-9][A-Za-z0-9._:/-]*$"
)
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_SEVERITIES = frozenset({"high", "medium", "info"})

#: Explicitly verified upstream licences. "Ensembl-No-Restriction" is a label
#: for the Ensembl data disclaimer ("no restrictions on access to, or use of,
#: the data"), not an SPDX identifier. See SOURCES.json for the terms pages.
LICENSE_ALLOWLIST: frozenset[str] = frozenset(
    {
        "CC0-1.0",
        "CC-BY-4.0",
        "CC-BY-SA-4.0",
        "CC-BY-SA-3.0",
        "Public Domain",
        "Ensembl-No-Restriction",
    }
)
SOURCE_DBS: frozenset[str] = frozenset({"uniprot", "pdb_alphafold", "ensembl_orthologs", "chembl"})
FACET_KINDS: frozenset[str] = frozenset(
    {"protein_domains", "structure_confidence", "ortholog_conservation", "bioactivity_panel"}
)


class LicenseError(ValidationError):
    """A record's licence is closed, unknown or non-commercial."""


class RecordIntegrityError(ValidationError):
    """A digest does not match the bytes it is supposed to describe."""


def canonical_json(value: Any) -> bytes:
    """The byte-exact, canonical form used for size checks and cache digests."""
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"value is not JSON-serialisable: {exc}") from exc


@dataclass(frozen=True)
class RawRecord:
    """One parsed envelope and the exact bytes it was parsed from."""

    source_db: str
    source_release: str
    license: str
    record_uri: str
    sha256: str
    payload: Mapping[str, Any]
    raw: bytes


@dataclass(frozen=True)
class DbFact:
    """One provenance-carrying statement read out of an open database."""

    subject_curie: str
    source_db: str
    source_release: str
    record_uri: str
    record_sha256: str
    license: str
    facet_kind: str
    summary: str
    structured_data: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.subject_curie, str) or not CURIE_PATTERN.fullmatch(
            self.subject_curie
        ):
            raise ValidationError(f"invalid subject CURIE {self.subject_curie!r}")
        if self.source_db not in SOURCE_DBS:
            raise ValidationError(f"unknown source_db {self.source_db!r}")
        if not isinstance(self.source_release, str) or not self.source_release.strip():
            raise ValidationError("source_release is required")
        if not isinstance(self.record_uri, str) or not self.record_uri.strip():
            raise ValidationError("record_uri is required")
        if not isinstance(self.record_sha256, str) or not _SHA256_PATTERN.fullmatch(
            self.record_sha256
        ):
            raise RecordIntegrityError(
                f"record_sha256 must be 64 lowercase hex characters, got {self.record_sha256!r}"
            )
        if self.license not in LICENSE_ALLOWLIST:
            raise LicenseError(f"license {self.license!r} is not in the allowlist")
        if self.facet_kind not in FACET_KINDS:
            raise ValidationError(f"unknown facet_kind {self.facet_kind!r}")
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValidationError("summary is required")
        if not isinstance(self.structured_data, Mapping):
            raise ValidationError("structured_data must be a mapping")
        body = canonical_json(dict(self.structured_data))
        if len(body) > MAX_PAYLOAD_BYTES:
            raise ValidationError(
                f"structured_data is {len(body)} bytes; the fact budget is {MAX_PAYLOAD_BYTES}"
                " (bulk data belongs in the artifact store)"
            )

    def as_dict(self) -> dict[str, Any]:
        """A JSON-native copy safe to hand to an HTTP client or a report."""
        return {
            "subject_curie": self.subject_curie,
            "source_db": self.source_db,
            "source_release": self.source_release,
            "record_uri": self.record_uri,
            "record_sha256": self.record_sha256,
            "license": self.license,
            "facet_kind": self.facet_kind,
            "summary": self.summary,
            "structured_data": dict(self.structured_data),
        }

    @property
    def fact_key(self) -> str:
        """The stable identity of this fact inside an audit trail."""
        return f"{self.source_db}:{self.record_sha256}:{self.facet_kind}"


@dataclass(frozen=True)
class WetLabRiskFlag:
    """A deterministic warning raised before a wet-lab experiment."""

    severity: str
    kind: str
    summary: str
    supporting_claims: tuple[str, ...] = ()
    supporting_db_facts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.severity not in _SEVERITIES:
            raise ValidationError(f"unknown severity {self.severity!r}")
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValidationError("flag kind is required")
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValidationError("flag summary is required")

    def as_dict(self) -> dict[str, Any]:
        """A JSON-native copy of the flag."""
        return {
            "severity": self.severity,
            "kind": self.kind,
            "summary": self.summary,
            "supporting_claims": self.supporting_claims,
            "supporting_db_facts": self.supporting_db_facts,
        }
