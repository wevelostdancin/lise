"""Shared adapter behaviour: claim a CURIE prefix, fetch, verify, emit facts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

from lise.models import ValidationError
from lise_bio.models import DbFact, RawRecord
from lise_bio.records import parse_envelope
from lise_bio.transport import BioTransport


class AdapterBase(ABC):
    """The frozen-record seam every database adapter shares."""

    source_db: str = ""
    facet_kind: str = ""
    curie_prefixes: tuple[str, ...] = ()

    def __init__(self, transport: BioTransport, *, release: str | None = None) -> None:
        self._transport = transport
        self._release = release

    def claims(self, curie: str) -> bool:
        """Whether this adapter owns the CURIE.

        The comparison is case-insensitive because the core canonicalises a
        CURIE prefix to upper case ("UNIPROT:Q00987") while databases spell it
        in their own case; an exact match would make every corpus CURIE
        unclaimable and the bus silently empty.
        """
        prefix = curie.split(":", 1)[0].casefold()
        return prefix in {item.casefold() for item in self.curie_prefixes}

    def canonical_curie(self, curie: str) -> str:
        """Spell the prefix the way this adapter and its sources spell it.

        The core canonicalises prefixes to upper case ("UNIPROT:Q00987") while
        fixtures and cache files are named with the database's own case. Passing
        the corpus spelling straight to a transport would miss every record on a
        case-sensitive filesystem, so the adapter normalises before the fetch.
        """
        prefix, separator, reference = curie.partition(":")
        if not separator:
            return curie
        for candidate in self.curie_prefixes:
            if candidate.casefold() == prefix.casefold():
                return f"{candidate}:{reference}"
        return curie

    def record(self, curie: str) -> RawRecord:
        """Fetch one record and verify its envelope and digest."""
        if not self.claims(curie):
            raise LookupError(f"{self.source_db} adapter does not claim {curie!r}")
        curie = self.canonical_curie(curie)
        raw = self._transport.fetch(self.source_db, curie)
        record = parse_envelope(raw, expected_db=self.source_db, curie=curie)
        if self._release is not None and self._release != record.source_release:
            raise ValidationError(
                f"release {record.source_release!r} differs from requested {self._release!r}"
            )
        return record

    def facts(self, curie: str) -> tuple[DbFact, ...]:
        """Fetch, verify and emit facts from one record."""
        return self.facts_from(self.record(curie))

    @abstractmethod
    def facts_from(self, record: RawRecord) -> tuple[DbFact, ...]:
        """Emit provenance-carrying facts from an already verified record."""

    def _fact(
        self, record: RawRecord, subject_curie: str, summary: str, structured: Mapping[str, Any]
    ) -> DbFact:
        return DbFact(
            subject_curie=subject_curie,
            source_db=self.source_db,
            source_release=record.source_release,
            record_uri=record.record_uri,
            record_sha256=record.sha256,
            license=record.license,
            facet_kind=self.facet_kind,
            summary=summary,
            structured_data=dict(structured),
        )
