"""Typed failures of the ingestion layer.

Every failure carries the facts a caller needs to decide whether to retry,
skip an item or report a source as unavailable. Nothing here is a bare string:
a retry policy cannot be built on message matching.
"""

from __future__ import annotations

__all__ = [
    "CacheError",
    "HostNotAllowed",
    "HttpError",
    "HttpNotFound",
    "IngestError",
    "MalformedResponse",
    "ResponseTooLarge",
    "SourceError",
    "TransportError",
    "UnsupportedScheme",
]


class IngestError(RuntimeError):
    """Base class of every failure of the ingestion layer."""


class HostNotAllowed(IngestError):
    """A URL points at a host outside the strict allow-list."""

    def __init__(self, host: str, url: str) -> None:
        self.host = host
        self.url = url
        super().__init__(f"refusing to contact {host!r}: not in the host allow-list")


class UnsupportedScheme(IngestError):
    """A URL uses a scheme other than http or https."""

    def __init__(self, scheme: str, url: str) -> None:
        self.scheme = scheme
        self.url = url
        super().__init__(f"refusing to fetch {url!r}: unsupported scheme {scheme!r}")


class ResponseTooLarge(IngestError):
    """A response body exceeds the configured byte budget."""

    def __init__(self, url: str, limit: int) -> None:
        self.url = url
        self.limit = limit
        super().__init__(f"{url}: response is larger than {limit} bytes")


class HttpError(IngestError):
    """The server answered with a non-success status."""

    def __init__(
        self,
        status: int,
        url: str,
        *,
        attempts: int = 1,
        retry_after: float | None = None,
    ) -> None:
        self.status = status
        self.url = url
        self.attempts = attempts
        self.retry_after = retry_after
        super().__init__(f"{url}: HTTP {status} after {attempts} attempt(s)")


class HttpNotFound(HttpError):
    """The server answered 404 or 410; the item does not exist."""


class TransportError(IngestError):
    """The request never produced an HTTP response."""

    def __init__(self, url: str, *, attempts: int, reason: str) -> None:
        self.url = url
        self.attempts = attempts
        self.reason = reason
        super().__init__(f"{url}: transport failed after {attempts} attempt(s): {reason}")


class MalformedResponse(IngestError):
    """A response body could not be decoded as the promised format."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"{url}: malformed response: {reason}")


class CacheError(IngestError):
    """The persistent cache could not be read or written."""


class SourceError(IngestError):
    """A source adapter could not turn a response into records."""

    def __init__(self, source: str, reason: str) -> None:
        self.source = source
        self.reason = reason
        super().__init__(f"{source}: {reason}")
