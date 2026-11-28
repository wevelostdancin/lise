"""HTTP layer of the ingestion pipeline: policy, retries, cache, safety."""

from __future__ import annotations

import hashlib
import threading
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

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
from lise.ingest.http import (
    HostPolicy,
    HttpClient,
    HttpRequest,
    HttpResponse,
    RawResponse,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)
HOST = "api.example.org"


def policy(**overrides: Any) -> HostPolicy:
    values: dict[str, Any] = {"host": HOST, "min_interval": 0.0, "retries": 2, "timeout": 5.0}
    values.update(overrides)
    return HostPolicy(**values)


def raw(
    status: int = 200,
    body: bytes = b"{}",
    *,
    url: str = f"https://{HOST}/works",
    headers: dict[str, str] | None = None,
) -> RawResponse:
    return RawResponse(
        status=status,
        headers=headers or {"Content-Type": "application/json"},
        body=body,
        url=url,
    )


class FakeClock:
    """A monotonic clock whose sleep moves time forward."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class FakeTransport:
    """A transport that replays prepared responses and records requests."""

    responses: list[Any] = field(default_factory=list)
    calls: list[HttpRequest] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, request: HttpRequest) -> RawResponse:
        with self.lock:
            self.calls.append(request)
            if not self.responses:
                raise AssertionError(f"unexpected request to {request.url}")
            item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def make_client(
    transport: FakeTransport,
    *,
    clock: FakeClock | None = None,
    policies: list[HostPolicy] | None = None,
    **kwargs: Any,
) -> HttpClient:
    return HttpClient(
        policies=policies or [policy()],
        transport=transport,
        clock=clock.clock if clock else None,
        sleep=clock.sleep if clock else None,
        now=lambda: NOW,
        **kwargs,
    )


def test_ncbi_api_key_is_appended_to_eutils_requests() -> None:
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    transport = FakeTransport(responses=[raw(url=url)])
    client = make_client(
        transport,
        policies=[HostPolicy("eutils.ncbi.nlm.nih.gov", min_interval=0.0)],
        ncbi_api_key="secret",
    )

    client.get(url)

    assert "api_key=secret" in transport.calls[0].url


def test_ncbi_api_key_is_not_sent_to_other_hosts() -> None:
    transport = FakeTransport(responses=[raw()])
    client = make_client(transport, ncbi_api_key="secret")

    client.get(f"https://{HOST}/works")

    assert "api_key" not in transport.calls[0].url


def test_a_key_lifts_the_eutils_pace_to_ten_per_second() -> None:
    from lise.ingest.http import default_policies

    keyed = {item.host: item for item in default_policies("secret")}
    plain = {item.host: item for item in default_policies()}

    assert keyed["eutils.ncbi.nlm.nih.gov"].min_interval == 0.1
    assert plain["eutils.ncbi.nlm.nih.gov"].min_interval == 0.4


def test_host_outside_allow_list_is_refused_before_any_request() -> None:
    transport = FakeTransport()
    client = make_client(transport)

    with pytest.raises(HostNotAllowed) as caught:
        client.get("https://evil.example.org/works")

    assert caught.value.host == "evil.example.org"
    assert transport.calls == []


def test_host_comparison_is_exact_and_case_insensitive() -> None:
    transport = FakeTransport(responses=[raw()])
    client = make_client(transport)

    client.get(f"https://{HOST.upper()}/works")

    with pytest.raises(HostNotAllowed):
        client.get(f"https://{HOST}.evil.example/works")


def test_non_http_scheme_is_refused() -> None:
    client = make_client(FakeTransport())

    with pytest.raises(UnsupportedScheme):
        client.get(f"ftp://{HOST}/works")


def test_url_with_credentials_is_refused() -> None:
    client = make_client(FakeTransport())

    with pytest.raises(IngestError):
        client.get(f"https://user:secret@{HOST}/works")


def test_redirect_to_foreign_host_is_refused() -> None:
    transport = FakeTransport(responses=[raw(url="https://evil.example.org/works")])
    client = make_client(transport)

    with pytest.raises(HostNotAllowed):
        client.get(f"https://{HOST}/works")


def test_response_carries_digest_and_fetch_time() -> None:
    body = b'{"count": 1}'
    transport = FakeTransport(responses=[raw(body=body)])
    client = make_client(transport)

    response = client.get(f"https://{HOST}/works")

    assert response.status == 200
    assert response.body == body
    assert response.sha256 == hashlib.sha256(body).hexdigest()
    assert response.fetched_at == "2026-01-01T00:00:00+00:00"
    assert response.from_cache is False


def test_repeated_request_is_served_from_memory_cache() -> None:
    transport = FakeTransport(responses=[raw()])
    client = make_client(transport)

    first = client.get(f"https://{HOST}/works")
    second = client.get(f"https://{HOST}/works")

    assert first.body == second.body
    assert second.from_cache is True
    assert len(transport.calls) == 1


def test_memory_cache_expires_after_its_ttl() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(), raw()])
    client = make_client(transport, clock=clock, cache_seconds=900.0)

    client.get(f"https://{HOST}/works")
    clock.now = 901.0
    client.get(f"https://{HOST}/works")

    assert len(transport.calls) == 2


def test_memory_cache_evicts_the_oldest_entry() -> None:
    transport = FakeTransport(responses=[raw(), raw(), raw()])
    client = make_client(transport, cache_size=1)

    client.get(f"https://{HOST}/a")
    client.get(f"https://{HOST}/b")
    client.get(f"https://{HOST}/a")

    assert len(transport.calls) == 3


def test_params_are_encoded_and_none_is_dropped() -> None:
    transport = FakeTransport(responses=[raw()])
    client = make_client(transport)

    client.get(
        f"https://{HOST}/works",
        {"filter": "doi:10.1/x", "page": 2, "mailto": None},
    )

    url = transport.calls[0].url
    assert "filter=doi%3A10.1%2Fx" in url
    assert "page=2" in url
    assert "mailto" not in url


def test_user_agent_names_the_tool_and_contact() -> None:
    transport = FakeTransport(responses=[raw()])
    client = make_client(transport, user_agent="lise-test/1.0", contact="dev@example.org")

    client.get(f"https://{HOST}/works")

    assert transport.calls[0].headers["User-Agent"] == "lise-test/1.0 (mailto:dev@example.org)"


def test_client_exposes_its_contact_address() -> None:
    client = make_client(FakeTransport(), contact="dev@example.org")

    assert client.contact == "dev@example.org"


def test_pacing_waits_between_calls_to_the_same_host() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(), raw()])
    client = make_client(transport, clock=clock, policies=[policy(min_interval=0.4)])

    client.get(f"https://{HOST}/a")
    client.get(f"https://{HOST}/b")

    assert clock.sleeps == [0.4]


def test_pacing_is_per_host() -> None:
    clock = FakeClock()
    other = HostPolicy(host="api.other.org", min_interval=0.4, retries=2, timeout=5.0)
    transport = FakeTransport(
        responses=[
            raw(url=f"https://{HOST}/a"),
            raw(url="https://api.other.org/b"),
        ]
    )
    client = make_client(transport, clock=clock, policies=[policy(min_interval=0.4), other])

    client.get(f"https://{HOST}/a")
    client.get("https://api.other.org/b")

    assert clock.sleeps == []


def test_request_timeout_comes_from_the_host_policy() -> None:
    transport = FakeTransport(responses=[raw()])
    client = make_client(transport, policies=[policy(timeout=7.5)])

    client.get(f"https://{HOST}/works")

    assert transport.calls[0].timeout == 7.5


def test_retry_after_seconds_is_honoured() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(status=429, headers={"Retry-After": "2"}), raw()])
    client = make_client(transport, clock=clock)

    response = client.get(f"https://{HOST}/works")

    assert response.status == 200
    assert clock.sleeps == [2.0]


def test_retry_after_http_date_is_honoured() -> None:
    clock = FakeClock()
    transport = FakeTransport(
        responses=[
            raw(status=503, headers={"Retry-After": "Thu, 01 Jan 2026 00:00:07 GMT"}),
            raw(),
        ]
    )
    client = make_client(transport, clock=clock)

    client.get(f"https://{HOST}/works")

    assert clock.sleeps == [7.0]


def test_retry_after_is_capped() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(status=429, headers={"Retry-After": "3600"}), raw()])
    client = make_client(transport, clock=clock, max_retry_after=30.0)

    client.get(f"https://{HOST}/works")

    assert clock.sleeps == [30.0]


def test_transient_status_is_retried_with_backoff() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(status=503), raw(status=502), raw()])
    client = make_client(transport, clock=clock)

    client.get(f"https://{HOST}/works")

    assert clock.sleeps == [0.5, 1.0]


def test_retries_exhausted_raises_http_error() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(status=503), raw(status=503)])
    client = make_client(transport, clock=clock, policies=[policy(retries=1)])

    with pytest.raises(HttpError) as caught:
        client.get(f"https://{HOST}/works")

    assert caught.value.status == 503
    assert caught.value.attempts == 2


def test_not_found_is_terminal_and_not_retried() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(status=404)])
    client = make_client(transport, clock=clock)

    with pytest.raises(HttpNotFound) as caught:
        client.get(f"https://{HOST}/works")

    assert caught.value.status == 404
    assert len(transport.calls) == 1
    assert clock.sleeps == []


def test_client_error_is_not_retried() -> None:
    transport = FakeTransport(responses=[raw(status=400)])
    client = make_client(transport)

    with pytest.raises(HttpError) as caught:
        client.get(f"https://{HOST}/works")

    assert caught.value.status == 400
    assert len(transport.calls) == 1


def test_transport_error_is_retried_then_wrapped() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[OSError("boom"), OSError("boom")])
    client = make_client(transport, clock=clock, policies=[policy(retries=1)])

    with pytest.raises(TransportError) as caught:
        client.get(f"https://{HOST}/works")

    assert caught.value.attempts == 2
    assert clock.sleeps == [0.5]


def test_response_larger_than_the_limit_is_refused() -> None:
    transport = FakeTransport(responses=[raw(body=b"x" * 11)])
    client = make_client(transport, max_bytes=10)

    with pytest.raises(ResponseTooLarge):
        client.get(f"https://{HOST}/works")


def test_json_is_parsed_and_bad_json_is_refused() -> None:
    transport = FakeTransport(responses=[raw(body=b'{"ok": true}')])
    client = make_client(transport)

    assert client.get_json(f"https://{HOST}/works") == {"ok": True}

    broken = FakeTransport(responses=[raw(body=b"{not json")])
    with pytest.raises(MalformedResponse):
        make_client(broken).get_json(f"https://{HOST}/works")

    nan = FakeTransport(responses=[raw(body=b'{"x": NaN}')])
    with pytest.raises(MalformedResponse):
        make_client(nan).get_json(f"https://{HOST}/works")


def test_text_is_decoded_with_the_declared_charset() -> None:
    transport = FakeTransport(
        responses=[
            raw(
                body="café".encode("iso-8859-1"),
                headers={"Content-Type": "text/plain; charset=iso-8859-1"},
            )
        ]
    )
    client = make_client(transport)

    assert client.get_text(f"https://{HOST}/works") == "café"


def test_fetch_many_keeps_order_and_isolates_failures() -> None:
    clock = FakeClock()

    def transport(request: HttpRequest) -> RawResponse:
        if request.url.endswith("/b"):
            return raw(status=400, url=request.url)
        return raw(url=request.url)

    client = HttpClient(
        policies=[policy()],
        transport=transport,
        clock=clock.clock,
        sleep=clock.sleep,
        now=lambda: NOW,
    )

    results = client.fetch_many(
        [f"https://{HOST}/a", f"https://{HOST}/b", f"https://{HOST}/c"], workers=2
    )

    assert isinstance(results[0], HttpResponse)
    assert isinstance(results[1], HttpError)
    assert isinstance(results[2], HttpResponse)
    assert results[0].url.endswith("/a")


def test_fetch_many_wraps_an_unexpected_transport_error() -> None:
    def transport(request: HttpRequest) -> RawResponse:
        raise ValueError("a transport bug must not escape the batch")

    client = HttpClient(policies=[policy()], transport=transport, now=lambda: NOW)

    results = client.fetch_many([f"https://{HOST}/a"])

    assert isinstance(results[0], TransportError)


def test_transport_protocol_returns_raw_response() -> None:
    seen: list[HttpRequest] = []

    def transport(request: HttpRequest) -> RawResponse:
        seen.append(request)
        return raw(body=b"plain")

    client = HttpClient(policies=[policy()], transport=transport, now=lambda: NOW)
    response = client.get(f"https://{HOST}/works")

    assert response.body == b"plain"
    assert seen[0].url.startswith(f"https://{HOST}/works")


def test_non_finite_retry_after_falls_back_to_backoff() -> None:
    clock = FakeClock()
    transport = FakeTransport(responses=[raw(status=429, headers={"Retry-After": "inf"}), raw()])
    client = make_client(transport, clock=clock)

    client.get(f"https://{HOST}/works")

    assert clock.sleeps == [0.5]


def test_the_memory_cache_key_includes_request_headers() -> None:
    def transport(request: HttpRequest) -> RawResponse:
        accept = request.headers.get("Accept", "")
        return raw(body=accept.encode(), url=request.url)

    client = HttpClient(
        policies=[policy()],
        transport=transport,
        now=lambda: NOW,
        user_agent="test",
    )

    first = client.get(f"https://{HOST}/works", headers={"Accept": "application/json"})
    second = client.get(f"https://{HOST}/works", headers={"Accept": "application/xml"})

    assert first.body != second.body


def test_redirect_handler_rejects_credentials_and_ports() -> None:
    from lise.ingest.http import _AllowListRedirectHandler

    handler = _AllowListRedirectHandler(frozenset({HOST}))
    request = urllib.request.Request(f"https://{HOST}/a")

    with pytest.raises(HostNotAllowed):
        handler.redirect_request(request, None, 302, "Found", {}, f"https://user:pass@{HOST}/b")
    with pytest.raises(HostNotAllowed):
        handler.redirect_request(request, None, 302, "Found", {}, f"https://{HOST}:8443/b")


def test_the_stdlib_transport_refuses_a_non_http_url_directly() -> None:
    from lise.ingest.http import UrllibTransport

    transport = UrllibTransport([HOST])

    with pytest.raises(IngestError):
        transport(HttpRequest("file:///dev/null"))
