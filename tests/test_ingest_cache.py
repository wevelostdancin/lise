"""Persistent per-item HTTP cache: freshness, negative entries, integrity."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from lise.ingest.cache import CacheEntry, HttpCache
from lise.ingest.errors import CacheError

NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def cache(tmp_path: Path) -> HttpCache:
    with HttpCache(tmp_path / "http-cache.db") as opened:
        yield opened


def test_stored_entry_round_trips_with_its_digest(cache: HttpCache) -> None:
    entry = cache.store(
        source="openalex",
        item_key="doi:10.1000/x",
        status="ok",
        body=b'{"id": "W1"}',
        url="https://api.openalex.org/works/doi:10.1000/x",
        content_type="application/json",
        ttl_seconds=3600,
        now=NOW,
    )

    loaded = cache.get("openalex", "doi:10.1000/x", now=NOW)

    assert loaded is not None
    assert loaded.body == b'{"id": "W1"}'
    assert loaded.sha256 == hashlib.sha256(b'{"id": "W1"}').hexdigest()
    assert loaded.status == "ok"
    assert loaded.expires_at == "2026-01-01T01:00:00+00:00"
    assert loaded == entry


def test_expired_entry_is_not_returned(cache: HttpCache) -> None:
    cache.store(
        source="openalex",
        item_key="doi:10.1000/x",
        status="ok",
        body=b"{}",
        url="https://example.org/x",
        content_type="application/json",
        ttl_seconds=60,
        now=NOW,
    )

    assert cache.get("openalex", "doi:10.1000/x", now=NOW + timedelta(seconds=61)) is None


def test_negative_entry_is_cached_too(cache: HttpCache) -> None:
    cache.store(
        source="crossref",
        item_key="doi:10.1000/missing",
        status="not_found",
        body=b"",
        url="https://api.crossref.org/works/10.1000/missing",
        content_type="",
        ttl_seconds=3600,
        now=NOW,
    )

    loaded = cache.get("crossref", "doi:10.1000/missing", now=NOW)

    assert loaded is not None
    assert loaded.status == "not_found"
    assert loaded.body == b""


def test_get_many_returns_only_fresh_entries(cache: HttpCache) -> None:
    for key, ttl in (("doi:a", 60), ("doi:b", 7200)):
        cache.store(
            source="openalex",
            item_key=key,
            status="ok",
            body=key.encode(),
            url="https://example.org/" + key,
            content_type="application/json",
            ttl_seconds=ttl,
            now=NOW,
        )

    found = cache.get_many("openalex", ["doi:a", "doi:b", "doi:c"], now=NOW + timedelta(seconds=61))

    assert set(found) == {"doi:b"}


def test_source_namespaces_the_key(cache: HttpCache) -> None:
    cache.store(
        source="openalex",
        item_key="doi:x",
        status="ok",
        body=b"openalex",
        url="https://example.org/a",
        content_type="application/json",
        ttl_seconds=60,
        now=NOW,
    )

    assert cache.get("crossref", "doi:x", now=NOW) is None


def test_put_refuses_a_digest_that_does_not_match_the_body(cache: HttpCache) -> None:
    entry = CacheEntry(
        source="openalex",
        item_key="doi:x",
        status="ok",
        http_status=200,
        body=b"body",
        sha256="0" * 64,
        content_type="application/json",
        url="https://example.org/x",
        fetched_at=NOW.isoformat(),
        expires_at=(NOW + timedelta(hours=1)).isoformat(),
    )

    with pytest.raises(ValueError):
        cache.put(entry)


def test_a_corrupted_body_is_detected_on_read(cache: HttpCache, tmp_path: Path) -> None:
    cache.store(
        source="openalex",
        item_key="doi:x",
        status="ok",
        body=b"original",
        url="https://example.org/x",
        content_type="application/json",
        ttl_seconds=3600,
        now=NOW,
    )
    with sqlite3.connect(tmp_path / "http-cache.db") as conn:
        conn.execute("UPDATE http_cache SET body = ? WHERE item_key = ?", (b"tampered", "doi:x"))

    assert cache.get("openalex", "doi:x", now=NOW) is None


def test_store_replaces_an_existing_entry(cache: HttpCache) -> None:
    for body in (b"first", b"second"):
        cache.store(
            source="openalex",
            item_key="doi:x",
            status="ok",
            body=body,
            url="https://example.org/x",
            content_type="application/json",
            ttl_seconds=60,
            now=NOW,
        )

    loaded = cache.get("openalex", "doi:x", now=NOW)
    assert loaded is not None and loaded.body == b"second"


def test_purge_expired_removes_only_stale_rows(cache: HttpCache) -> None:
    for key, ttl in (("doi:a", 60), ("doi:b", 7200)):
        cache.store(
            source="openalex",
            item_key=key,
            status="ok",
            body=b"{}",
            url="https://example.org/" + key,
            content_type="application/json",
            ttl_seconds=ttl,
            now=NOW,
        )

    removed = cache.purge_expired(now=NOW + timedelta(seconds=61))

    assert removed == 1
    assert cache.stats(now=NOW + timedelta(seconds=61))["entries"] == 1


def test_stats_report_entries_and_bytes(cache: HttpCache) -> None:
    cache.store(
        source="openalex",
        item_key="doi:x",
        status="ok",
        body=b"12345",
        url="https://example.org/x",
        content_type="application/json",
        ttl_seconds=60,
        now=NOW,
    )

    stats = cache.stats(now=NOW)

    assert stats["entries"] == 1
    assert stats["bytes"] == 5
    assert stats["expired"] == 0


def test_entries_survive_reopening(tmp_path: Path) -> None:
    path = tmp_path / "http-cache.db"
    with HttpCache(path) as cache:
        cache.store(
            source="pubmed",
            item_key="pmid:1",
            status="ok",
            body=b"<xml/>",
            url="https://eutils.ncbi.nlm.nih.gov/x",
            content_type="text/xml",
            ttl_seconds=60,
            now=NOW,
        )

    with HttpCache(path) as reopened:
        loaded = reopened.get("pubmed", "pmid:1", now=NOW)
        assert loaded is not None and loaded.body == b"<xml/>"


def test_delete_removes_one_item(cache: HttpCache) -> None:
    cache.store(
        source="openalex",
        item_key="doi:x",
        status="ok",
        body=b"{}",
        url="https://example.org/x",
        content_type="application/json",
        ttl_seconds=60,
        now=NOW,
    )

    cache.delete("openalex", "doi:x")

    assert cache.get("openalex", "doi:x", now=NOW) is None


def test_reading_a_closed_cache_raises_a_cache_error(tmp_path: Path) -> None:
    cache = HttpCache(tmp_path / "http-cache.db")
    cache.close()

    with pytest.raises(CacheError):
        cache.get("openalex", "doi:x")
