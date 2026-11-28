"""Tests for PMC full-text resolution: id conversion, licence gate, fetch."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from lise.ingest.fulltext import PmcFullTextResolver, resolve_pmcids
from lise.ingest.http import HttpClient, RawResponse, default_policies
from lise.ingest.records import SourceRecord

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
JATS = b"<article><title>Full text</title></article>"


def _client(responder: Any, *, contact: str = "probe@example.org"):
    calls: list[str] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request.url)
        return RawResponse(status=200, headers={}, body=responder(request), url=request.url)

    policies = list(default_policies())
    client = HttpClient(
        policies=policies,
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
        contact=contact,
    )
    return client, calls


def _record(**changes: Any) -> SourceRecord:
    base: dict[str, Any] = {
        "source": "openalex",
        "source_id": "W1",
        "title": "A study",
        "authors": ("Doe J",),
        "year": 2024,
    }
    base.update(changes)
    return SourceRecord(**base)


def _idconv_body(pmcid: str, **ids: str) -> bytes:
    record = {"pmcid": pmcid, **ids}
    return json.dumps({"records": [record]}).encode("utf-8")


def test_resolve_pmcids_maps_both_doi_and_pmid() -> None:
    client, calls = _client(lambda _: _idconv_body("PMC9", doi="10.1/x", pmid="42"))

    mapping = resolve_pmcids(client, ["10.1/x", "42"])

    assert mapping == {"10.1/x": "PMC9", "42": "PMC9"}
    assert "idconv" in calls[0]
    assert "format=json" in calls[0]


def test_resolve_pmcids_ignores_unresolved_records() -> None:
    body = json.dumps({"records": [{"doi": "10.1/x", "pmcid": None}]}).encode("utf-8")
    client, _ = _client(lambda _: body)

    assert resolve_pmcids(client, ["10.1/x"]) == {}


def test_resolver_fetches_when_the_source_says_open_access() -> None:
    client, calls = _client(lambda _: JATS)

    payload = PmcFullTextResolver(client).resolve(_record(pmcid="PMC9", is_open_access=True))

    assert payload is not None
    assert payload.raw == JATS
    assert payload.kind == "jats"
    assert "efetch.fcgi" in calls[0]
    assert "id=PMC9" in calls[0]


def test_resolver_refuses_an_unknown_licence() -> None:
    client, calls = _client(lambda _: JATS)

    assert PmcFullTextResolver(client).resolve(_record(pmcid="PMC9")) is None
    assert calls == []


def test_resolver_accepts_a_known_open_licence() -> None:
    client, _ = _client(lambda _: JATS)

    payload = PmcFullTextResolver(client).resolve(_record(pmcid="PMC9", license="cc by"))

    assert payload is not None


def test_resolver_refuses_non_commercial_without_opt_in() -> None:
    client, calls = _client(lambda _: JATS)

    assert PmcFullTextResolver(client).resolve(_record(pmcid="PMC9", license="cc by-nc")) is None
    assert calls == []


def test_resolver_accepts_non_commercial_with_opt_in() -> None:
    client, _ = _client(lambda _: JATS)

    payload = PmcFullTextResolver(client, allow_non_commercial=True).resolve(
        _record(pmcid="PMC9", license="cc by-nc")
    )

    assert payload is not None


def test_resolver_unknown_licence_needs_allow_unknown() -> None:
    client, calls = _client(lambda _: JATS)
    record = _record(pmcid="PMC9", license="proprietary")

    assert PmcFullTextResolver(client).resolve(record) is None
    assert calls == []

    payload = PmcFullTextResolver(client, allow_unknown=True).resolve(record)

    assert payload is not None
    assert payload.raw == JATS
    assert "efetch.fcgi" in calls[0]


def test_resolver_resolves_a_doi_to_pmcid_before_fetching() -> None:
    def responder(request: Any) -> bytes:
        if "idconv" in request.url:
            return _idconv_body("PMC9", doi="10.1/x")
        return JATS

    client, calls = _client(responder)

    payload = PmcFullTextResolver(client).resolve(_record(doi="10.1/x", is_open_access=True))

    assert payload is not None
    assert "idconv" in calls[0]
    assert "efetch.fcgi" in calls[1]


def test_resolver_asks_unpaywall_when_the_licence_is_unknown() -> None:
    def responder(request: Any) -> bytes:
        if "unpaywall" in request.url:
            return json.dumps({"is_oa": True, "best_oa_location": {"license": "cc-by"}}).encode(
                "utf-8"
            )
        return JATS

    client, calls = _client(responder)

    payload = PmcFullTextResolver(client).resolve(_record(pmcid="PMC9", doi="10.1/x"))

    assert payload is not None
    assert any("unpaywall" in url for url in calls)


def test_resolver_refuses_when_unpaywall_says_not_open() -> None:
    def responder(request: Any) -> bytes:
        if "unpaywall" in request.url:
            return json.dumps({"is_oa": False}).encode("utf-8")
        return JATS

    client, _ = _client(responder)

    assert PmcFullTextResolver(client).resolve(_record(pmcid="PMC9", doi="10.1/x")) is None


def test_resolver_without_contact_does_not_call_unpaywall() -> None:
    client, calls = _client(lambda _: JATS, contact="")

    assert PmcFullTextResolver(client).resolve(_record(pmcid="PMC9", doi="10.1/x")) is None
    assert calls == []
