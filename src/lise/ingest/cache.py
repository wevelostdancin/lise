"""The persistent per-item HTTP cache: raw bytes, digests, freshness.

The corpus database must not grow by megabytes of raw JSON and XML, so the
cache is a separate SQLite file. It is keyed by (source, item_key) and never by
the batch that produced an item: a batch of 200 ids changes when one id is new,
and a batch-keyed cache then misses every item in it.

Freshness is stored, not recomputed: every row carries fetched_at and
expires_at, so a run can subtract the known items and fetch only the missing
ones. Negative results are cached too, with a short TTL, so a missing DOI does
not become a request storm.

The body digest is verified on read. A cache that silently returns different
bytes than it promises would launder a tampered or truncated response into the
corpus.
"""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from lise.ingest.errors import CacheError

__all__ = ["CacheEntry", "HttpCache"]

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS http_cache (
        source TEXT NOT NULL,
        item_key TEXT NOT NULL,
        status TEXT NOT NULL,
        http_status INTEGER NOT NULL,
        body BLOB NOT NULL,
        sha256 TEXT NOT NULL,
        content_type TEXT NOT NULL,
        url TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        PRIMARY KEY (source, item_key)
    ) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS idx_http_cache_expires ON http_cache (expires_at)",
)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _parse_iso(value: str) -> datetime:
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class CacheEntry:
    """One cached item, either a successful fetch or a negative result."""

    source: str
    item_key: str
    status: str
    http_status: int
    body: bytes
    sha256: str
    content_type: str
    url: str
    fetched_at: str
    expires_at: str

    def is_fresh(self, now: datetime) -> bool:
        """Whether the entry may still be served at the given moment."""
        return _parse_iso(self.expires_at) > now


class HttpCache:
    """A SQLite-backed cache of raw source responses, keyed per item."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._conn = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            for statement in _SCHEMA:
                self._conn.execute(statement)
        except sqlite3.Error as exc:
            raise CacheError(f"cannot open cache {self._path}: {exc}") from exc
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        """Where this cache lives."""
        return self._path

    def close(self) -> None:
        """Close the underlying database."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> HttpCache:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- writes ---------------------------------------------------------

    def store(
        self,
        *,
        source: str,
        item_key: str,
        status: str,
        body: bytes,
        url: str,
        content_type: str = "",
        ttl_seconds: float,
        now: datetime | None = None,
        http_status: int = 200,
    ) -> CacheEntry:
        """Build and persist one entry, computing its digest and expiry."""
        entry = self.build_entry(
            source=source,
            item_key=item_key,
            status=status,
            body=body,
            url=url,
            content_type=content_type,
            ttl_seconds=ttl_seconds,
            now=now,
            http_status=http_status,
        )
        self.put(entry)
        return entry

    def build_entry(
        self,
        *,
        source: str,
        item_key: str,
        status: str,
        body: bytes,
        url: str,
        content_type: str = "",
        ttl_seconds: float,
        now: datetime | None = None,
        http_status: int = 200,
    ) -> CacheEntry:
        """Build an entry without writing it, so a caller can batch put_many."""
        moment = now or _now()
        return CacheEntry(
            source=source,
            item_key=item_key,
            status=status,
            http_status=http_status,
            body=body,
            sha256=hashlib.sha256(body).hexdigest(),
            content_type=content_type,
            url=url,
            fetched_at=_iso(moment),
            expires_at=_iso(moment + timedelta(seconds=max(0.0, ttl_seconds))),
        )

    def put(self, entry: CacheEntry) -> None:
        """Persist one entry, refusing a digest that does not match its body."""
        digest = hashlib.sha256(entry.body).hexdigest()
        if digest != entry.sha256:
            raise ValueError(
                f"cache entry {entry.source}:{entry.item_key} promises {entry.sha256}"
                f" but its body hashes to {digest}"
            )
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO http_cache"
                    " (source, item_key, status, http_status, body, sha256,"
                    "  content_type, url, fetched_at, expires_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        entry.source,
                        entry.item_key,
                        entry.status,
                        entry.http_status,
                        entry.body,
                        entry.sha256,
                        entry.content_type,
                        entry.url,
                        entry.fetched_at,
                        entry.expires_at,
                    ),
                )
            except sqlite3.Error as exc:
                raise CacheError(f"cannot write cache {self._path}: {exc}") from exc

    def put_many(self, entries: Iterable[CacheEntry]) -> int:
        """Persist several entries in one transaction; return how many."""
        items = list(entries)
        for entry in items:
            digest = hashlib.sha256(entry.body).hexdigest()
            if digest != entry.sha256:
                raise ValueError(
                    f"cache entry {entry.source}:{entry.item_key} promises {entry.sha256}"
                    f" but its body hashes to {digest}"
                )
        if not items:
            return 0
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.executemany(
                    "INSERT OR REPLACE INTO http_cache"
                    " (source, item_key, status, http_status, body, sha256,"
                    "  content_type, url, fetched_at, expires_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            entry.source,
                            entry.item_key,
                            entry.status,
                            entry.http_status,
                            entry.body,
                            entry.sha256,
                            entry.content_type,
                            entry.url,
                            entry.fetched_at,
                            entry.expires_at,
                        )
                        for entry in items
                    ],
                )
                self._conn.execute("COMMIT")
            except sqlite3.Error as exc:
                self._conn.execute("ROLLBACK")
                raise CacheError(f"cannot write cache {self._path}: {exc}") from exc
        return len(items)

    @contextlib.contextmanager
    def _guard(self) -> Iterator[None]:
        """Turn a driver failure into the domain error the caller expects."""
        try:
            yield
        except sqlite3.Error as exc:
            raise CacheError(f"cannot read cache {self._path}: {exc}") from exc

    def delete(self, source: str, item_key: str) -> None:
        """Remove one item, if present."""
        with self._lock, self._guard():
            self._conn.execute(
                "DELETE FROM http_cache WHERE source = ? AND item_key = ?",
                (source, item_key),
            )

    def purge_expired(self, *, now: datetime | None = None) -> int:
        """Delete stale rows; return how many were removed."""
        moment = now or _now()
        with self._lock, self._guard():
            cursor = self._conn.execute(
                "DELETE FROM http_cache WHERE expires_at <= ?", (_iso(moment),)
            )
            return int(cursor.rowcount or 0)

    # -- reads ----------------------------------------------------------

    def get(self, source: str, item_key: str, *, now: datetime | None = None) -> CacheEntry | None:
        """Return a fresh, intact entry, or None."""
        moment = now or _now()
        with self._lock, self._guard():
            row = self._conn.execute(
                "SELECT * FROM http_cache WHERE source = ? AND item_key = ?",
                (source, item_key),
            ).fetchone()
            if row is None:
                return None
            entry = self._entry(row)
            if not entry.is_fresh(moment):
                self._conn.execute(
                    "DELETE FROM http_cache WHERE source = ? AND item_key = ?",
                    (source, item_key),
                )
                return None
            if hashlib.sha256(entry.body).hexdigest() != entry.sha256:
                self._conn.execute(
                    "DELETE FROM http_cache WHERE source = ? AND item_key = ?",
                    (source, item_key),
                )
                return None
            return entry

    def get_many(
        self, source: str, item_keys: Sequence[str], *, now: datetime | None = None
    ) -> dict[str, CacheEntry]:
        """Return the fresh, intact entries among the requested keys."""
        moment = now or _now()
        unique = list(dict.fromkeys(item_keys))
        found: dict[str, CacheEntry] = {}
        for start in range(0, len(unique), 500):
            chunk = unique[start : start + 500]
            placeholders = ", ".join("?" for _ in chunk)
            with self._lock, self._guard():
                rows = self._conn.execute(
                    f"SELECT * FROM http_cache WHERE source = ? AND item_key IN ({placeholders})",
                    (source, *chunk),
                ).fetchall()
            for row in rows:
                entry = self._entry(row)
                if not entry.is_fresh(moment):
                    self.delete(source, entry.item_key)
                    continue
                if hashlib.sha256(entry.body).hexdigest() != entry.sha256:
                    self.delete(source, entry.item_key)
                    continue
                found[entry.item_key] = entry
        return found

    def stats(self, *, now: datetime | None = None) -> dict[str, int]:
        """Count entries, bytes and stale rows."""
        moment = now or _now()
        with self._lock, self._guard():
            row = self._conn.execute(
                "SELECT COUNT(*) AS entries, COALESCE(SUM(LENGTH(body)), 0) AS bytes"
                " FROM http_cache"
            ).fetchone()
            expired = self._conn.execute(
                "SELECT COUNT(*) AS n FROM http_cache WHERE expires_at <= ?",
                (_iso(moment),),
            ).fetchone()
        return {
            "entries": int(row["entries"]),
            "bytes": int(row["bytes"]),
            "expired": int(expired["n"]),
        }

    @staticmethod
    def _entry(row: sqlite3.Row) -> CacheEntry:
        return CacheEntry(
            source=row["source"],
            item_key=row["item_key"],
            status=row["status"],
            http_status=int(row["http_status"]),
            body=bytes(row["body"]),
            sha256=row["sha256"],
            content_type=row["content_type"],
            url=row["url"],
            fetched_at=row["fetched_at"],
            expires_at=row["expires_at"],
        )
