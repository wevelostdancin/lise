"""The shared machinery of a source adapter: batches, cache, per-item outcomes.

Every source has the same three jobs: turn canonical identifiers into a request
(or a few), map the response back to the identifiers that asked for it, and
remember the answer per item. Only the request/parse part is source-specific;
this base class owns the rest so that no adapter reinvents caching, batching or
failure isolation, and so that one bad batch cannot abort an ingestion run.

The persistent cache stores the normalised record plus the digest of the raw
response it came from, not the raw body: the cache is a freshness ledger for
item metadata, and the full text it also caches is the one body big enough to
matter.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from lise.ingest.cache import CacheEntry, HttpCache
from lise.ingest.errors import HttpNotFound, IngestError
from lise.ingest.http import HttpClient
from lise.ingest.records import NETWORK_ID_SCHEMES, SourceId, SourceRecord

__all__ = ["FetchOutcome", "FullTextPayload", "SourceAdapter"]

_RECORD_CONTENT_TYPE = "application/vnd.lise.record+json"


def _now() -> datetime:
    return datetime.now(UTC)


def _chunks(items: Sequence[SourceId], size: int) -> list[list[SourceId]]:
    width = max(1, size)
    return [list(items[start : start + width]) for start in range(0, len(items), width)]


@dataclass(frozen=True)
class FetchOutcome:
    """What happened to one requested identifier."""

    source_id: SourceId
    #: "ok", "not_found" or "error".
    status: str
    record: SourceRecord | None = None
    problem: str = ""
    cached: bool = False


@dataclass(frozen=True)
class FullTextPayload:
    """Raw full text of one record, before it is normalised."""

    kind: str
    raw: bytes
    url: str
    sha256: str


class SourceAdapter(ABC):
    """Base of the deterministic source adapters."""

    #: The corpus source name, e.g. "openalex".
    name: str = ""
    #: The identifier schemes this source can actually resolve. Sending the
    #: others would waste a request and poison the cache with a false
    #: "not found" for an item the source never supported.
    supported_schemes: frozenset[str] = frozenset(NETWORK_ID_SCHEMES)
    #: How many identifiers one request may carry.
    batch_size: int = 50
    #: How long a fetched record stays fresh, in seconds.
    metadata_ttl: float = 7 * 24 * 3600
    #: How long a negative answer stays fresh: missing today is not missing forever.
    negative_ttl: float = 24 * 3600
    #: Full text changes rarely, so it is cached longer than metadata.
    full_text_ttl: float = 30 * 24 * 3600
    #: The only full-text encoding L0 normalises today.
    full_text_kind: str = "jats"

    def __init__(self, client: HttpClient, cache: HttpCache | None = None) -> None:
        self._client = client
        self._cache = cache

    @property
    def client(self) -> HttpClient:
        """The HTTP client this adapter must use."""
        return self._client

    def fetch(self, ids: Sequence[SourceId], *, now: datetime | None = None) -> list[FetchOutcome]:
        """Resolve identifiers, fetching only the items the cache does not know."""
        moment = now or _now()
        unique = list(dict.fromkeys(ids))
        by_key = {sid.key: sid for sid in unique}
        outcomes: dict[str, FetchOutcome] = {}
        supported = [sid for sid in unique if sid.scheme in self.supported_schemes]
        for sid in unique:
            if sid.scheme not in self.supported_schemes:
                outcomes[sid.key] = FetchOutcome(sid, "not_found")
        if self._cache is not None and supported:
            cached = self._cache.get_many(self.name, [sid.key for sid in supported], now=moment)
            for key, entry in cached.items():
                sid = by_key[key]
                if entry.status == "not_found":
                    outcomes[key] = FetchOutcome(sid, "not_found", cached=True)
                    continue
                if entry.status != "ok":
                    continue
                try:
                    record = SourceRecord.from_json(entry.body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._cache.delete(self.name, key)
                    continue
                outcomes[key] = FetchOutcome(sid, "ok", record=record, cached=True)
        missing = [sid for sid in supported if sid.key not in outcomes]
        for chunk in _chunks(missing, self.batch_size):
            self._fetch_chunk(chunk, outcomes, moment)
        return [outcomes[sid.key] for sid in ids]

    def fetch_full_text(
        self, record: SourceRecord, *, now: datetime | None = None
    ) -> FullTextPayload | None:
        """Fetch the full text from the first provider that answers.

        A record may be served by several providers (the fast NCBI PMC copy and
        the slower Europe PMC copy). A dead or slow provider must not hide a
        working one, so the providers are tried in order and the first success
        is cached.
        """
        urls = self._full_text_urls(record)
        if not urls:
            return None
        moment = now or _now()
        cache_source = f"{self.name}:fulltext"
        cache_key = record.pmcid or record.source_id
        if self._cache is not None:
            entry = self._cache.get(cache_source, cache_key, now=moment)
            if entry is not None and entry.status == "ok":
                return FullTextPayload(
                    kind=self.full_text_kind,
                    raw=entry.body,
                    url=entry.url,
                    sha256=entry.sha256,
                )
        for url in urls:
            try:
                response = self._client.get(url)
            except IngestError:
                continue
            payload = FullTextPayload(
                kind=self.full_text_kind,
                raw=response.body,
                url=url,
                sha256=response.sha256,
            )
            if self._cache is not None:
                self._cache.store(
                    source=cache_source,
                    item_key=cache_key,
                    status="ok",
                    body=response.body,
                    url=url,
                    content_type="application/xml",
                    ttl_seconds=self.full_text_ttl,
                    now=moment,
                )
            return payload
        return None

    # -- source-specific hooks ------------------------------------------

    @abstractmethod
    def _fetch_batch(self, ids: Sequence[SourceId]) -> Mapping[str, SourceRecord]:
        """Fetch one batch; keys are SourceId.key, absent keys are not found."""

    def _full_text_url(self, record: SourceRecord) -> str | None:
        """Where this source serves the full text of a record, if it does."""
        return None

    def _full_text_urls(self, record: SourceRecord) -> tuple[str, ...]:
        """Every provider that serves this record's full text, best first."""
        url = self._full_text_url(record)
        return (url,) if url else ()

    # -- internals ------------------------------------------------------

    def _fetch_chunk(
        self,
        chunk: Sequence[SourceId],
        outcomes: dict[str, FetchOutcome],
        moment: datetime,
    ) -> None:
        entries: list[CacheEntry] = []
        try:
            records = self._fetch_batch(chunk)
        except HttpNotFound:
            for sid in chunk:
                outcomes[sid.key] = FetchOutcome(sid, "not_found")
                entry = self._negative_entry(sid, moment)
                if entry is not None:
                    entries.append(entry)
            self._flush_cache(entries)
            return
        except Exception as exc:  # one bad batch must not abort the run
            problem = f"{type(exc).__name__}: {exc}"
            for sid in chunk:
                outcomes[sid.key] = FetchOutcome(sid, "error", problem=problem)
            return
        for sid in chunk:
            record = records.get(sid.key)
            if record is None:
                outcomes[sid.key] = FetchOutcome(sid, "not_found")
                entry = self._negative_entry(sid, moment)
            else:
                outcomes[sid.key] = FetchOutcome(sid, "ok", record=record)
                entry = self._record_entry(sid, record, moment)
            if entry is not None:
                entries.append(entry)
        self._flush_cache(entries)

    def _record_entry(
        self, sid: SourceId, record: SourceRecord, moment: datetime
    ) -> CacheEntry | None:
        if self._cache is None:
            return None
        return self._cache.build_entry(
            source=self.name,
            item_key=sid.key,
            status="ok",
            body=record.to_json().encode("utf-8"),
            url=record.source_url,
            content_type=_RECORD_CONTENT_TYPE,
            ttl_seconds=self.metadata_ttl,
            now=moment,
        )

    def _negative_entry(self, sid: SourceId, moment: datetime) -> CacheEntry | None:
        if self._cache is None:
            return None
        return self._cache.build_entry(
            source=self.name,
            item_key=sid.key,
            status="not_found",
            body=b"",
            url="",
            ttl_seconds=self.negative_ttl,
            now=moment,
        )

    def _flush_cache(self, entries: Sequence[CacheEntry]) -> None:
        if self._cache is None or not entries:
            return
        self._cache.put_many(entries)
