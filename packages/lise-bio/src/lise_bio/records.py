"""Envelope parsing and cache wire format.

The record digest is taken from the exact bytes a transport returned. A cache
keeps those bytes verbatim inside a wrapper whose canonical form is itself
digested, so a tampered cache is refused instead of silently refetched.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from lise_bio.models import (
    LICENSE_ALLOWLIST,
    LicenseError,
    RawRecord,
    RecordIntegrityError,
    ValidationError,
    canonical_json,
)

__all__ = ["cache_bytes", "parse_cache", "parse_envelope"]

_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_REQUIRED = (
    "source_db",
    "source_release",
    "license",
    "record_uri",
    "fetched_at",
    "upstream_sha256",
    "payload",
)


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _payload_identity(source_db: str, payload: Mapping[str, Any]) -> str:
    """The primary id a database payload claims to describe."""
    if source_db == "uniprot":
        return str(payload.get("primaryAccession", ""))
    if source_db == "pdb_alphafold":
        return str(payload.get("entryId", payload.get("entry_id", "")))
    if source_db == "ensembl_orthologs":
        return str(payload.get("source", {}).get("gene_id", ""))
    if source_db == "chembl":
        return str(payload.get("molecule_chembl_id", ""))
    return ""


def parse_envelope(raw: bytes, *, expected_db: str, curie: str = "") -> RawRecord:
    """Parse one frozen envelope and bind it to its exact bytes."""
    if not isinstance(raw, (bytes, bytearray)):
        raise RecordIntegrityError("record must be bytes")
    try:
        envelope = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RecordIntegrityError(f"record is not UTF-8 JSON: {exc}") from exc
    if not isinstance(envelope, Mapping):
        raise ValidationError("envelope must be a JSON object")
    missing = [key for key in _REQUIRED if key not in envelope]
    if missing:
        raise ValidationError(f"envelope is missing {', '.join(missing)}")
    if envelope["source_db"] != expected_db:
        raise ValidationError(
            f"envelope source_db {envelope['source_db']!r} is not {expected_db!r}"
        )
    if not isinstance(envelope["source_release"], str) or not envelope["source_release"].strip():
        raise ValidationError("envelope source_release is empty")
    if not isinstance(envelope["record_uri"], str) or not envelope["record_uri"].strip():
        raise ValidationError("envelope record_uri is empty")
    if not isinstance(envelope["fetched_at"], str) or not envelope["fetched_at"].strip():
        raise ValidationError("envelope fetched_at is empty")
    if envelope["license"] not in LICENSE_ALLOWLIST:
        raise LicenseError(f"license {envelope['license']!r} is not in the allowlist")
    upstream = envelope["upstream_sha256"]
    if not isinstance(upstream, str) or not _SHA256_PATTERN.fullmatch(upstream):
        raise RecordIntegrityError("upstream_sha256 must be 64 lowercase hex characters")
    if not isinstance(envelope["payload"], Mapping):
        raise ValidationError("envelope payload must be a JSON object")
    digest = _digest(bytes(raw))
    declared = envelope.get("record_sha256")
    if declared is not None and (not isinstance(declared, str) or declared != digest):
        raise RecordIntegrityError(
            f"declared record_sha256 {declared!r} does not match the {digest} bytes"
        )
    if curie and ":" in curie:
        requested = curie.split(":", 1)[1]
        identified = _payload_identity(str(envelope["source_db"]), envelope["payload"])
        if identified.casefold() != requested.casefold():
            raise RecordIntegrityError(
                f"record of {identified!r} cannot answer a request for {curie!r}"
            )
    return RawRecord(
        source_db=str(envelope["source_db"]),
        source_release=str(envelope["source_release"]),
        license=str(envelope["license"]),
        record_uri=str(envelope["record_uri"]),
        sha256=digest,
        payload=dict(envelope["payload"]),
        raw=bytes(raw),
    )


def cache_bytes(record: RawRecord) -> bytes:
    """Wrap one verified record with its digest and a cache integrity digest."""
    body: dict[str, Any] = {
        "record_sha256": record.sha256,
        "envelope_bytes": record.raw.decode("utf-8"),
    }
    body["cache_sha256"] = _digest(canonical_json(body))
    return canonical_json(body)


def parse_cache(raw: bytes, *, expected_db: str, curie: str = "") -> RawRecord:
    """Read a cached record, refusing any byte-level modification."""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RecordIntegrityError(f"cache entry is not UTF-8 JSON: {exc}") from exc
    if not isinstance(body, Mapping) or "cache_sha256" not in body:
        raise RecordIntegrityError("cache entry is missing its integrity digest")
    declared_cache = body["cache_sha256"]
    payload = {key: value for key, value in body.items() if key != "cache_sha256"}
    if not isinstance(declared_cache, str) or _digest(canonical_json(payload)) != declared_cache:
        raise RecordIntegrityError("cache entry does not hash to its cache_sha256")
    envelope_bytes = payload.get("envelope_bytes")
    if not isinstance(envelope_bytes, str):
        raise RecordIntegrityError("cache entry has no envelope bytes")
    record = parse_envelope(envelope_bytes.encode("utf-8"), expected_db=expected_db, curie=curie)
    declared_record = payload.get("record_sha256")
    if declared_record != record.sha256:
        raise RecordIntegrityError("cached record digest does not match its envelope bytes")
    return record
