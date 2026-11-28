"""One polite, allow-listed HTTP client for every scholarly source.

The client is the only way the ingestion layer touches the network. It owns
four policies that are easy to get wrong one source at a time:

* a strict host allow-list, re-checked on every redirect hop, so a query
  parameter or a malicious redirect cannot turn a source request into SSRF;
* per-host pacing with a monotonic clock, because the limits are per source,
  not per process;
* Retry-After (seconds or HTTP-date) and exponential backoff on transient
  statuses only, never on 4xx;
* a bounded in-memory LRU of fresh responses, with the body digest computed
  once, so the same request inside one run is not paid for twice.

Bodies are bytes, never pre-decoded text: XML is parsed from bytes so the
parser sees the declared encoding, and JSON is decoded strictly.
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from lise import __version__
from lise.ingest.errors import (
    HostNotAllowed,
    HttpError,
    HttpNotFound,
    IngestError,
    MalformedResponse,
    ResponseTooLarge,
    TransportError,
    UnsupportedScheme,
)

__all__ = [
    "DEFAULT_MAX_BYTES",
    "DEFAULT_POLICIES",
    "HostPolicy",
    "HttpClient",
    "HttpRequest",
    "HttpResponse",
    "RawResponse",
    "Transport",
    "UrllibTransport",
]

#: Eight MiB is the ceiling from the ingestion design: a full-text JATS file
#: that is larger than this is a data problem, not a paper.
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
TERMINAL_STATUSES = frozenset({404, 410})

DEFAULT_USER_AGENT = f"lise/{__version__} (+https://github.com/lise-research/lise)"


@dataclass(frozen=True)
class HostPolicy:
    """How one host may be contacted."""

    host: str
    #: Minimum seconds between two requests to this host.
    min_interval: float = 0.0
    #: Attempts after the first one.
    retries: int = 2
    timeout: float = 20.0


#: The source hosts of the L0 layer, with their published politeness limits.
def default_policies(ncbi_api_key: str | None = None) -> tuple[HostPolicy, ...]:
    """Host policies for one client; an NCBI key lifts the eutils pace to 10/s."""
    eutils_interval = 0.1 if ncbi_api_key else 0.4
    return (
        HostPolicy("api.openalex.org", min_interval=0.1),
        # Crossref's December-2025 limits: 10/s for one record in the polite
        # pool, 3/s for a list; this adapter asks for one record at a time.
        HostPolicy("api.crossref.org", min_interval=0.1),
        # NCBI answers a full-text efetch in about a second; a long article can
        # take longer, so the timeout is generous and retries stay cheap.
        HostPolicy("eutils.ncbi.nlm.nih.gov", min_interval=eutils_interval, timeout=30.0),
        # The ID converter and Unpaywall answer the "which PMCID" and "is this
        # open" questions that decide whether a body may be fetched at all.
        HostPolicy("www.ncbi.nlm.nih.gov", min_interval=eutils_interval, timeout=30.0),
        # Unpaywall allows 100 000 calls a day; 1/s keeps a long run inside it.
        HostPolicy("api.unpaywall.org", min_interval=1.0),
        # Europe PMC regularly takes 20+ seconds for a JATS body. The old 20 s
        # timeout turned a working but slow source into a hang, then into a failure.
        HostPolicy("www.ebi.ac.uk", min_interval=0.2, timeout=60.0, retries=1),
        # The public PMC Open Access bucket: no key, no signing, bulk bodies.
        HostPolicy("pmc-oa-opendata.s3.amazonaws.com", min_interval=0.1),
        HostPolicy("export.arxiv.org", min_interval=3.0),
        HostPolicy("api.biorxiv.org", min_interval=0.1),
    )


DEFAULT_POLICIES: tuple[HostPolicy, ...] = default_policies()


@dataclass(frozen=True)
class HttpRequest:
    """One GET as the transport sees it."""

    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 20.0


@dataclass(frozen=True)
class RawResponse:
    """What a transport returns before policy is applied."""

    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str


Transport = Callable[[HttpRequest], RawResponse]


@dataclass(frozen=True)
class HttpResponse:
    """A successful response with its provenance facts."""

    status: int
    url: str
    headers: Mapping[str, str]
    body: bytes
    sha256: str
    fetched_at: str
    from_cache: bool = False

    def text(self, *, encoding: str | None = None) -> str:
        """Decode the body with the declared charset, UTF-8 by default."""
        charset = encoding or _charset(self.headers) or "utf-8"
        try:
            return self.body.decode(charset)
        except (LookupError, UnicodeDecodeError) as exc:
            raise MalformedResponse(self.url, f"cannot decode body as {charset}: {exc}") from exc

    def json(self) -> Any:
        """Parse the body as strict JSON (NaN and Infinity are refused)."""
        return _parse_json(self.text(), self.url)


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-finite number {value!r} is not valid JSON")


def _parse_json(text: str, url: str) -> Any:
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except ValueError as exc:
        raise MalformedResponse(url, f"not valid JSON: {exc}") from exc


def _charset(headers: Mapping[str, str]) -> str | None:
    content_type = _header(headers, "Content-Type") or ""
    for part in content_type.split(";")[1:]:
        name, _, value = part.strip().partition("=")
        if name.lower() == "charset" and value:
            return value.strip().strip('"')
    return None


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None


def _retry_after_seconds(headers: Mapping[str, str], now: datetime) -> float | None:
    """Retry-After as delta-seconds or an HTTP-date, whichever the server sent."""
    raw = _header(headers, "Retry-After")
    if not raw:
        return None
    text = raw.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - now).total_seconds()
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _validate_url(url: str, allowed_hosts: frozenset[str]) -> str:
    """Refuse a URL that could escape the allow-list; return its host.

    The same rule must hold for the first request, every redirect hop and a
    direct transport call: scheme, credentials, host and port are all part of
    the address, and checking only the host leaves two ways around it.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise UnsupportedScheme(parsed.scheme, url)
    host = (parsed.hostname or "").lower()
    if parsed.username is not None or parsed.password is not None:
        raise HostNotAllowed(host, url)
    if host not in allowed_hosts:
        raise HostNotAllowed(host, url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsupportedScheme(parsed.scheme, url) from exc
    default_port = 443 if parsed.scheme == "https" else 80
    if port is not None and port != default_port:
        raise HostNotAllowed(host, url)
    return host


class _AllowListRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only while every hop stays inside the allow-list."""

    max_redirections = 5

    def __init__(self, allowed_hosts: frozenset[str]) -> None:
        self._allowed_hosts = allowed_hosts

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        _validate_url(newurl, self._allowed_hosts)
        parsed = urllib.parse.urlsplit(newurl)
        if req.type == "https" and parsed.scheme == "http":
            raise UnsupportedScheme("http (downgrade)", newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_capped(stream: Any, limit: int, url: str) -> bytes:
    """Read a body without ever buffering more than the limit."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(min(65536, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            raise ResponseTooLarge(url, limit)
    return b"".join(chunks)


class UrllibTransport:
    """The stdlib transport: one opener, validated redirects, capped bodies."""

    def __init__(self, allowed_hosts: Iterable[str], *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self._max_bytes = max_bytes
        self._allowed_hosts = frozenset(host.lower() for host in allowed_hosts)
        handler = _AllowListRedirectHandler(self._allowed_hosts)
        self._opener = urllib.request.build_opener(handler)

    def __call__(self, request: HttpRequest) -> RawResponse:
        # A direct transport call must obey the same rules as the client: the
        # opener also knows how to read file:// URLs, and this class is public.
        _validate_url(request.url, self._allowed_hosts)
        req = urllib.request.Request(request.url, headers=dict(request.headers), method="GET")
        try:
            with self._opener.open(req, timeout=request.timeout) as response:
                body = _read_capped(response, self._max_bytes, request.url)
                return RawResponse(
                    status=int(response.status),
                    headers={key: value for key, value in response.headers.items()},
                    body=body,
                    url=response.geturl(),
                )
        except urllib.error.HTTPError as exc:
            body = _read_capped(exc, self._max_bytes, request.url)
            return RawResponse(
                status=int(exc.code),
                headers={key: value for key, value in (exc.headers or {}).items()},
                body=body,
                url=exc.geturl(),
            )
        except urllib.error.URLError as exc:
            raise OSError(str(exc.reason)) from exc


class HttpClient:
    """Policy-checked GETs with retries, pacing and a small response cache."""

    def __init__(
        self,
        policies: Iterable[HostPolicy] | Mapping[str, HostPolicy] | None = None,
        *,
        transport: Transport | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], datetime] | None = None,
        user_agent: str = DEFAULT_USER_AGENT,
        contact: str = "",
        max_bytes: int = DEFAULT_MAX_BYTES,
        cache_size: int = 256,
        cache_seconds: float = 900.0,
        max_retry_after: float = 60.0,
        retries: int | None = None,
        ncbi_api_key: str = "",
    ) -> None:
        if isinstance(policies, Mapping):
            configured = list(policies.values())
        elif policies is None:
            configured = list(DEFAULT_POLICIES)
        else:
            configured = list(policies)
        if not configured:
            raise ValueError("the client needs at least one host policy")
        self._policies: dict[str, HostPolicy] = {}
        for item in configured:
            host = item.host.lower()
            if host in self._policies:
                raise ValueError(f"duplicate policy for host {host!r}")
            self._policies[host] = replace(item, host=host)
        self._allowed_hosts = frozenset(self._policies)
        self._transport: Transport = transport or UrllibTransport(
            self._allowed_hosts, max_bytes=max_bytes
        )
        self._clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._now = now or (lambda: datetime.now(UTC))
        self._user_agent = f"{user_agent} (mailto:{contact})" if contact else user_agent
        self._contact = contact
        self._identity = hashlib.sha256(contact.encode("utf-8")).hexdigest()[:12]
        self._max_bytes = max_bytes
        self._cache_size = max(0, cache_size)
        self._cache_seconds = cache_seconds
        self._max_retry_after = max_retry_after
        self._retries_override = retries
        self._ncbi_api_key = ncbi_api_key.strip()
        self._cache: OrderedDict[str, tuple[float, HttpResponse]] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._last_call: dict[str, float] = {}
        self._pace_locks: dict[str, threading.Lock] = {
            host: threading.Lock() for host in self._allowed_hosts
        }

    @property
    def allowed_hosts(self) -> frozenset[str]:
        """The hosts this client is allowed to contact."""
        return self._allowed_hosts

    @property
    def contact(self) -> str:
        """The contact address sent to polite-pool APIs; empty when unknown."""
        return self._contact

    def get(
        self,
        url: str,
        params: Mapping[str, str | int | float | None] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
        use_cache: bool = True,
    ) -> HttpResponse:
        """Fetch one URL, applying pacing, retries and the response cache."""
        host, full_url = self._check_url(url)
        if params:
            clean = {key: str(value) for key, value in params.items() if value is not None}
            if clean:
                separator = "&" if urllib.parse.urlsplit(full_url).query else "?"
                full_url = full_url + separator + urllib.parse.urlencode(clean)
        if self._ncbi_api_key and host == "eutils.ncbi.nlm.nih.gov" and "api_key=" not in full_url:
            separator = "&" if urllib.parse.urlsplit(full_url).query else "?"
            full_url = (
                full_url + separator + urllib.parse.urlencode({"api_key": self._ncbi_api_key})
            )
        policy = self._policies[host]
        request_headers = {
            "User-Agent": self._user_agent,
            "Accept": "application/json, application/xml, text/xml, */*",
        }
        if headers:
            request_headers.update(headers)
        # The response depends on the request headers too: caching by URL alone
        # would serve an XML body to a JSON caller.
        fingerprint = hashlib.sha256(
            json.dumps(
                sorted((key.lower(), value) for key, value in request_headers.items())
            ).encode()
        ).hexdigest()[:16]
        key = f"{self._identity}|{full_url}|{fingerprint}"
        if use_cache and self._cache_seconds > 0:
            with self._cache_lock:
                hit = self._cache.get(key)
                if hit is not None and self._clock() < hit[0]:
                    self._cache.move_to_end(key)
                    return replace(hit[1], from_cache=True)
        attempts_allowed = self._retries_override
        if attempts_allowed is None:
            attempts_allowed = policy.retries
        attempts_allowed = max(0, attempts_allowed)
        last_status: int | None = None
        last_retry_after: float | None = None
        last_error = "no response"
        for attempt in range(attempts_allowed + 1):
            self._pace(host)
            request = HttpRequest(
                url=full_url,
                headers=request_headers,
                timeout=policy.timeout,
            )
            try:
                raw = self._transport(request)
            except IngestError:
                raise
            except OSError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < attempts_allowed:
                    self._sleep(0.5 * 2**attempt)
                continue
            self._check_url(raw.url)
            last_status = raw.status
            if raw.status in RETRY_STATUSES and attempt < attempts_allowed:
                delay = _retry_after_seconds(raw.headers, self._now())
                last_retry_after = delay
                if delay is None:
                    delay = 0.5 * 2**attempt
                self._sleep(min(delay, self._max_retry_after))
                continue
            if raw.status in TERMINAL_STATUSES:
                raise HttpNotFound(raw.status, full_url, attempts=attempt + 1)
            if raw.status >= 300:
                raise HttpError(
                    raw.status,
                    full_url,
                    attempts=attempt + 1,
                    retry_after=_retry_after_seconds(raw.headers, self._now()),
                )
            if len(raw.body) > self._max_bytes:
                raise ResponseTooLarge(full_url, self._max_bytes)
            response = HttpResponse(
                status=raw.status,
                url=raw.url,
                headers=dict(raw.headers),
                body=raw.body,
                sha256=hashlib.sha256(raw.body).hexdigest(),
                fetched_at=self._now().isoformat(),
            )
            self._remember(key, response)
            return response
        if last_status is not None:
            raise HttpError(
                last_status,
                full_url,
                attempts=attempts_allowed + 1,
                retry_after=last_retry_after,
            )
        raise TransportError(full_url, attempts=attempts_allowed + 1, reason=last_error)

    def get_json(
        self,
        url: str,
        params: Mapping[str, str | int | float | None] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Fetch and parse a JSON document."""
        return self.get(url, params, headers=headers).json()

    def get_text(
        self,
        url: str,
        params: Mapping[str, str | int | float | None] | None = None,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """Fetch and decode a text document."""
        return self.get(url, params, headers=headers).text()

    def fetch_many(
        self,
        urls: Sequence[str],
        *,
        workers: int = 4,
    ) -> list[HttpResponse | IngestError]:
        """Fetch independent URLs concurrently, isolating per-URL failures.

        Pacing is per host, so workers only help across sources; a slow NCBI
        request does not hold up OpenAlex.
        """
        if not urls:
            return []
        results: list[HttpResponse | IngestError] = [
            TransportError(url, attempts=0, reason="not attempted") for url in urls
        ]

        def run(index: int, url: str) -> None:
            try:
                results[index] = self.get(url)
            except IngestError as exc:
                results[index] = exc
            except Exception as exc:  # one URL must not abort the batch
                results[index] = TransportError(
                    url, attempts=1, reason=f"{type(exc).__name__}: {exc}"
                )

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(run, index, url) for index, url in enumerate(urls)]
            for future in futures:
                future.result()
        return results

    # -- internals ------------------------------------------------------

    def _check_url(self, url: str) -> tuple[str, str]:
        return _validate_url(url, self._allowed_hosts), url

    def _pace(self, host: str) -> None:
        interval = self._policies[host].min_interval
        if interval <= 0:
            return
        with self._pace_locks[host]:
            now = self._clock()
            last = self._last_call.get(host)
            if last is not None:
                wait = interval - (now - last)
                if wait > 0:
                    self._sleep(wait)
                    now = self._clock()
            self._last_call[host] = now

    def _remember(self, key: str, response: HttpResponse) -> None:
        if self._cache_size <= 0 or self._cache_seconds <= 0:
            return
        with self._cache_lock:
            self._cache[key] = (self._clock() + self._cache_seconds, response)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
