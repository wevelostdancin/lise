"""Deterministic source adapters for the L0 ingestion layer.

The registry is the single place the pipeline asks for an adapter by name, so
an unknown source fails here with the list of supported names instead of
silently producing no records.
"""

from __future__ import annotations

from lise.ingest.cache import HttpCache
from lise.ingest.http import HttpClient
from lise.ingest.sources.arxiv import ArxivSource
from lise.ingest.sources.base import SourceAdapter
from lise.ingest.sources.biorxiv import BioRxivSource, MedRxivSource
from lise.ingest.sources.crossref import CrossrefSource
from lise.ingest.sources.europepmc import EuropePmcSource
from lise.ingest.sources.openalex import OpenAlexSource
from lise.ingest.sources.pubmed import PubMedSource

__all__ = [
    "ADAPTERS",
    "SOURCE_NAMES",
    "ArxivSource",
    "BioRxivSource",
    "CrossrefSource",
    "EuropePmcSource",
    "MedRxivSource",
    "OpenAlexSource",
    "PubMedSource",
    "build_adapter",
]

ADAPTERS: dict[str, type[SourceAdapter]] = {
    "openalex": OpenAlexSource,
    "crossref": CrossrefSource,
    "pubmed": PubMedSource,
    "europepmc": EuropePmcSource,
    "arxiv": ArxivSource,
    "biorxiv": BioRxivSource,
    "medrxiv": MedRxivSource,
}
SOURCE_NAMES: tuple[str, ...] = tuple(ADAPTERS)


def build_adapter(name: str, client: HttpClient, cache: HttpCache | None = None) -> SourceAdapter:
    """Build a named adapter, refusing names the registry does not know."""
    adapter_class = ADAPTERS.get(name)
    if adapter_class is None:
        raise ValueError(f"unknown source {name!r}; choose one of {', '.join(SOURCE_NAMES)}")
    return adapter_class(client, cache)
