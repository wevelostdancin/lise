"""A caching, allow-listed HTTP transport for the open biological databases.

The frozen fixtures answered the offline question ("what does the bus do with a
record"), but a live run meets CURIEs nobody recorded. This transport fetches
the documented JSON of each supported database, wraps it in the same verified
envelope the fixtures use, and keeps the bytes on disk: the second call for a
CURIE is served from the cache with zero HTTP requests.

Two of the five contract hosts are deliberately not implemented here. The
AlphaFold and Ensembl adapters read fields the curated fixtures add on top of
the upstream payload (a per-residue pLDDT map, a spliced orthology pair); a
pass-through of the upstream JSON would claim a fact the adapter cannot read.
Those sources raise a clear refusal instead, and the caller can fall back to a
fixture transport.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.ingest.http import HostPolicy, HttpClient
from lise_bio.models import RawRecord, ValidationError
from lise_bio.records import cache_bytes, parse_cache, parse_envelope
from lise_bio.transport import BioTransport

__all__ = [
    "LIVE_HOSTS",
    "SUPPORTED_SOURCES",
    "CachedHttpBioTransport",
    "UnsupportedSourceError",
]

#: The five hosts the pass-9 contract allows, and nothing else.
LIVE_HOSTS: tuple[str, ...] = (
    "rest.uniprot.org",
    "alphafold.ebi.ac.uk",
    "data.rcsb.org",
    "rest.ensembl.org",
    "www.ebi.ac.uk",
)

#: Which source a CURIE prefix belongs to; the bus dispatches by adapter, and
#: this map lets the transport check the caller before any request is made.
_PREFIX_SOURCE = {
    "UniProt": "uniprot",
    "AlphaFold": "pdb_alphafold",
    "PDB": "pdb_alphafold",
    "Ensembl": "ensembl_orthologs",
    "ChEMBL": "chembl",
}

#: The licence each database publishes with its records.
_LICENSES = {
    "uniprot": "CC-BY-4.0",
    "pdb_alphafold": "CC0-1.0",
    "ensembl_orthologs": "Ensembl-No-Restriction",
    "chembl": "CC-BY-SA-3.0",
}

#: Sources whose upstream payload the adapter can read as-is.
SUPPORTED_SOURCES: frozenset[str] = frozenset({"uniprot", "pdb_alphafold", "chembl"})


class UnsupportedSourceError(ValidationError):
    """This transport has no honest live record for the source.

    Only this refusal may be answered by a fallback transport: a foreign CURIE
    or a record that does not match its payload is a security refusal, and
    substituting fixture bytes for it would hide the mismatch.
    """


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class CachedHttpBioTransport:
    """Fetch one open-database record, verify it, and cache the envelope."""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        http_client: HttpClient | None = None,
        fallback: BioTransport | None = None,
        now: Callable[[], str] = _now,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._client = http_client if http_client is not None else self._default_client()
        self._fallback = fallback
        self._now = now

    @staticmethod
    def _default_client() -> HttpClient:
        return HttpClient(
            policies=[HostPolicy(host, min_interval=0.0, retries=1) for host in LIVE_HOSTS],
            cache_size=0,
        )

    # -- public ------------------------------------------------------------

    def fetch(self, source_db: str, curie: str) -> bytes:
        """Return the verified envelope bytes for one CURIE, caching them."""
        path = self._cache_path(source_db, curie)
        if path.is_file():
            record = parse_cache(path.read_bytes(), expected_db=source_db, curie=curie)
            return record.raw
        try:
            record = self._record(source_db, curie)
        except (LookupError, UnsupportedSourceError):
            if self._fallback is not None:
                return self._fallback.fetch(source_db, curie)
            raise
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(cache_bytes(record))
        return record.raw

    def has_fallback(self) -> bool:
        """Whether a refusal to read live can still be answered (fixtures)."""
        return self._fallback is not None

    def supports(self, curie: str) -> bool:
        """Whether this transport can answer a CURIE from its live source."""
        prefix = curie.split(":", 1)[0]
        canonical = {key.casefold(): key for key in _PREFIX_SOURCE}
        prefix = canonical.get(prefix.casefold(), prefix)
        if prefix == "AlphaFold":
            # The AlphaFold adapter reads a per-residue pLDDT window the curated
            # fixture computes; the prediction endpoint does not carry it.
            return False
        source = _PREFIX_SOURCE.get(prefix, "")
        return source in SUPPORTED_SOURCES

    # -- envelope ----------------------------------------------------------

    def _cache_path(self, source_db: str, curie: str) -> Path:
        safe = curie.replace(":", "_").replace("/", "_")
        return self._cache_dir / source_db / f"{safe}.json"

    def _record(self, source_db: str, curie: str) -> RawRecord:
        payload, uri, release, bodies = self._upstream(source_db, curie)
        envelope = {
            "source_db": source_db,
            "source_release": release,
            "license": _LICENSES[source_db],
            "record_uri": uri,
            "fetched_at": self._now(),
            # A digest of the upstream body digests: one body for UniProt/PDB,
            # several (molecule, activity, targets) for ChEMBL. It names the exact
            # bytes this record was derived from, which is what a reader can re-check.
            "upstream_sha256": hashlib.sha256(
                "\n".join(sorted(bodies)).encode("utf-8")
            ).hexdigest(),
            "payload": payload,
        }
        raw = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return parse_envelope(raw, expected_db=source_db, curie=curie)

    def _upstream(
        self, source_db: str, curie: str
    ) -> tuple[dict[str, Any], str, str, tuple[str, ...]]:
        prefix, _, identifier = curie.partition(":")
        if not identifier:
            raise ValidationError(f"curie {curie!r} has no local part")
        canonical = {key.casefold(): key for key in _PREFIX_SOURCE}
        prefix = canonical.get(prefix.casefold(), prefix)
        if _PREFIX_SOURCE.get(prefix) != source_db:
            raise ValidationError(f"curie {curie!r} does not belong to {source_db!r}")
        if source_db == "uniprot":
            data, digest = self._json(f"https://rest.uniprot.org/uniprotkb/{identifier}.json")
            version = data.get("entryVersion")
            release = f"UniProt entry version {version}" if version else "UniProt"
            return (
                data,
                f"https://rest.uniprot.org/uniprotkb/{identifier}",
                release,
                (digest,),
            )
        if source_db == "pdb_alphafold" and prefix == "PDB":
            return self._pdb(identifier)
        if source_db == "chembl":
            return self._chembl(identifier)
        raise UnsupportedSourceError(
            f"live facts for {source_db} are not implemented: the adapter reads a"
            " curated field the upstream payload does not carry; pass a fallback transport"
        )

    def _json(self, url: str) -> tuple[Any, str]:
        # The disk cache is this transport's cache; the client's in-memory one
        # would only delay the request that the envelope's fetched_at describes.
        response = self._client.get(url, use_cache=False)
        return response.json(), response.sha256

    def _pdb(self, entry_id: str) -> tuple[dict[str, Any], str, str, tuple[str, ...]]:
        data, digest = self._json(f"https://data.rcsb.org/rest/v1/core/entry/{entry_id}")
        info = data.get("rcsb_entry_info") or {}
        resolutions = info.get("resolution_combined") or []
        released = str((data.get("rcsb_accession_info") or {}).get("initial_release_date", ""))
        payload = {
            "entry_id": entry_id,
            "resolution_A": resolutions[0] if resolutions else 0.0,
            "experimental_method": [
                str(item.get("method", "")) for item in data.get("exptl") or ()
            ],
            "initial_release_date": released,
            "title": str((data.get("struct") or {}).get("title", "")),
        }
        # The REST API publishes no database release id; the entry's own release
        # date is the honest version marker available.
        release = f"RCSB PDB entry released {released}" if released else "RCSB PDB entry"
        return (
            payload,
            f"https://data.rcsb.org/rest/v1/core/entry/{entry_id}",
            release,
            (digest,),
        )

    def _chembl(self, molecule_id: str) -> tuple[dict[str, Any], str, str, tuple[str, ...]]:
        base = "https://www.ebi.ac.uk/chembl/api/data"
        molecule, molecule_digest = self._json(f"{base}/molecule/{molecule_id}.json")
        activities, activity_digest = self._json(
            f"{base}/activity.json?molecule_chembl_id={molecule_id}&limit=1000"
        )
        rows = activities.get("activities") or []
        targets: dict[str, Any] = {}
        digests = [molecule_digest, activity_digest]
        for target_id in sorted({str(row.get("target_chembl_id")) for row in rows}):
            target, target_digest = self._json(f"{base}/target/{target_id}.json")
            digests.append(target_digest)
            components = target.get("target_components") or ()
            accession = ""
            if components:
                accession = str(components[0].get("accession", ""))
            targets[target_id] = {
                "pref_name": str(target.get("pref_name", target_id)),
                "organism": str(target.get("organism", "")),
                "uniprot_accession": accession,
            }
        payload = {
            "molecule_chembl_id": molecule_id,
            "pref_name": str(molecule.get("pref_name") or molecule_id),
            "activities": rows,
            "targets": targets,
        }
        return (
            payload,
            f"{base}/molecule/{molecule_id}.json",
            "ChEMBL live REST (no release id)",
            tuple(digests),
        )
