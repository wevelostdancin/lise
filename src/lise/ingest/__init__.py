"""Deterministic literature ingestion (L0): HTTP, cache, sources, full text.

The public surface is re-exported here so a host application can depend on one
import instead of the module layout. Everything below is deterministic: no LLM,
no hidden global state, and the same bytes produce the same corpus rows.
"""

from __future__ import annotations

from lise.ingest.cache import CacheEntry, HttpCache
from lise.ingest.errors import IngestError
from lise.ingest.http import DEFAULT_POLICIES, HostPolicy, HttpClient, HttpResponse
from lise.ingest.jats import FullText, JatsMetadata, parse_jats
from lise.ingest.license import LicensePolicy, classify_license
from lise.ingest.offsets import Block, OffsetMap, Run
from lise.ingest.pipeline import IngestItem, IngestPolicy, IngestReport, Ingestor
from lise.ingest.records import SourceId, SourceRecord, parse_source_id
from lise.ingest.retraction import RetractionVerdict, RetractionWatcher
from lise.ingest.sources import SOURCE_NAMES, build_adapter

__all__ = [
    "DEFAULT_POLICIES",
    "SOURCE_NAMES",
    "Block",
    "CacheEntry",
    "FullText",
    "HostPolicy",
    "HttpCache",
    "HttpClient",
    "HttpResponse",
    "IngestError",
    "IngestItem",
    "IngestPolicy",
    "IngestReport",
    "Ingestor",
    "JatsMetadata",
    "LicensePolicy",
    "OffsetMap",
    "RetractionVerdict",
    "RetractionWatcher",
    "Run",
    "SourceId",
    "SourceRecord",
    "build_adapter",
    "classify_license",
    "parse_jats",
    "parse_source_id",
]
