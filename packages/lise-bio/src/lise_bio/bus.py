"""The offline bus over open biological databases.

The bus deduplicates CURIEs, skips identifiers no adapter claims, admits only
allowlisted licences, stores every raw envelope in the artifact store under its
sha256, and re-verifies cache entries on every hit. A cache failure is an
error, never a reason to refetch: silently refetching would hide corruption.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from lise.artifacts import ArtifactStore, InMemoryArtifactStore
from lise_bio.adapters.base import AdapterBase
from lise_bio.adapters.chembl import ChEMBLAdapter
from lise_bio.adapters.orthologs import OrthologAdapter
from lise_bio.adapters.structure import StructureAdapter
from lise_bio.adapters.uniprot import UniProtAdapter
from lise_bio.models import (
    LICENSE_ALLOWLIST,
    DbFact,
    LicenseError,
    RawRecord,
    RecordIntegrityError,
)
from lise_bio.records import cache_bytes, parse_cache
from lise_bio.transport import BioTransport, DirectoryTransport, fixture_root

__all__ = ["BioDbBus", "BioSource"]


@dataclass(frozen=True)
class BioSource:
    """One adapter bound to the CURIE prefixes it claims."""

    source_db: str
    curie_prefixes: tuple[str, ...]
    adapter: AdapterBase

    def claims(self, curie: str) -> bool:
        """Whether this source owns the CURIE, whatever the prefix's case."""
        prefix = curie.split(":", 1)[0].casefold()
        return prefix in {item.casefold() for item in self.curie_prefixes}


class BioDbBus:
    """Deterministic, offline enrichment of corpus entities with database facts."""

    def __init__(
        self,
        sources: Sequence[BioSource] | None = None,
        *,
        transport: BioTransport | None = None,
        artifact_store: ArtifactStore | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self._transport: BioTransport = (
            transport if transport is not None else DirectoryTransport(fixture_root())
        )
        self._artifact_store: ArtifactStore = (
            artifact_store if artifact_store is not None else InMemoryArtifactStore()
        )
        self._cache_dir = Path(cache_dir) if cache_dir is not None else None
        if sources is None:
            adapters: tuple[AdapterBase, ...] = (
                UniProtAdapter(self._transport),
                StructureAdapter(self._transport),
                OrthologAdapter(self._transport),
                ChEMBLAdapter(self._transport),
            )
            self._sources = tuple(
                BioSource(adapter.source_db, adapter.curie_prefixes, adapter)
                for adapter in adapters
            )
        else:
            self._sources = tuple(sources)

    def _cache_path(self, source: BioSource, curie: str) -> Path | None:
        if self._cache_dir is None:
            return None
        return self._cache_dir / source.source_db / f"{curie.replace(':', '_')}.json"

    def _load(self, source: BioSource, curie: str) -> RawRecord:
        path = self._cache_path(source, curie)
        if path is not None and path.exists():
            # A corrupt entry is a hard failure: refetching would conceal the
            # corruption and let a caller believe the cache was trustworthy.
            return parse_cache(path.read_bytes(), expected_db=source.source_db, curie=curie)
        return source.adapter.record(curie)

    def _store_cache(self, source: BioSource, curie: str, record: RawRecord) -> None:
        path = self._cache_path(source, curie)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(cache_bytes(record))

    def enrich_entities(self, curies: Sequence[str]) -> tuple[DbFact, ...]:
        """Return facts in adapter order, then input CURIE order, then facet kind."""
        unique = list(dict.fromkeys(curies))
        facts: list[DbFact] = []
        for source in self._sources:
            for curie in unique:
                if not source.claims(curie):
                    continue
                record = self._load(source, curie)
                if record.license not in LICENSE_ALLOWLIST:
                    raise LicenseError(f"license {record.license!r} is not in the allowlist")
                ref = self._artifact_store.put_bytes(record.raw)
                if ref.sha256 != record.sha256:
                    raise RecordIntegrityError(
                        f"artifact store disagrees about the digest of {curie}"
                    )
                self._store_cache(source, curie, record)
                # record_uri stays the upstream record URL: it is the citation
                # a reviewer follows. The ArtifactStore is addressed separately
                # by record_sha256, which is checked against the exact bytes.
                facts.extend(sorted(source.adapter.facts_from(record), key=lambda f: f.facet_kind))
        return tuple(facts)
