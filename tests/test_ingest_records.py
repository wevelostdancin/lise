"""Source records, identifier parsing, license policy and the adapter base."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.ingest.cache import HttpCache
from lise.ingest.errors import HttpError, HttpNotFound
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.license import LicensePolicy, classify_license
from lise.ingest.records import SourceId, SourceRecord, parse_source_id
from lise.ingest.sources.base import FetchOutcome, SourceAdapter

NOW = datetime(2026, 1, 1, tzinfo=UTC)


# -- identifiers --------------------------------------------------------


def test_ingest_package_exports_its_public_api() -> None:
    import lise.ingest as ingest

    for name in ingest.__all__:
        assert getattr(ingest, name) is not None


def test_source_id_normalises_each_scheme() -> None:
    assert SourceId("doi", "https://doi.org/10.1000/ABC").key == "doi:10.1000/abc"
    assert SourceId("pmid", "PMID: 123").key == "pmid:123"
    assert SourceId("pmcid", "12345").key == "pmcid:PMC12345"
    assert SourceId("openalex_id", "https://openalex.org/w42").key == "openalex_id:W42"
    assert SourceId("arxiv", "arXiv:2101.00001v3").key == "arxiv:2101.00001"


def test_source_id_rejects_an_unknown_scheme() -> None:
    with pytest.raises(ValueError, match="scheme"):
        SourceId("isbn", "123")


def test_source_id_accepts_real_world_identifier_shapes() -> None:
    for scheme, value in [
        ("pmid", "9500320"),
        ("pmcid", "4221854"),
        ("openalex_id", "W2159974629"),
        ("arxiv", "2101.00001"),
        ("arxiv", "hep-th/9901001"),
        ("arxiv", "math.GT/0309136"),
        ("doi", "10.1016/S0140-6736(97)11096-0"),
        ("doi", "10.1101/2020.01.01.892620"),
    ]:
        assert SourceId(scheme, value).value


@pytest.mark.parametrize(
    ("scheme", "value"),
    [
        ("pmid", "12a"),
        ("pmcid", "PMCx"),
        ("openalex_id", "W1x"),
        ("arxiv", "not-an-id"),
        ("doi", "10.1000/x|y"),
        ("doi", '10.1000/x"y'),
    ],
)
def test_source_id_rejects_malformed_values(scheme: str, value: str) -> None:
    with pytest.raises(ValueError, match="malformed"):
        SourceId(scheme, value)


def test_parse_source_id_accepts_explicit_and_obvious_forms() -> None:
    assert parse_source_id("doi:10.1000/X").scheme == "doi"
    assert parse_source_id("10.1000/X").key == "doi:10.1000/x"
    assert parse_source_id("PMID:42").key == "pmid:42"
    assert parse_source_id("2101.00001").key == "arxiv:2101.00001"
    assert parse_source_id("PMC42").key == "pmcid:PMC42"
    assert parse_source_id("W42").key == "openalex_id:W42"

    with pytest.raises(ValueError):
        parse_source_id("not an identifier at all")


# -- license ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cc-by", "open"),
        ("CC BY 4.0", "open"),
        ("https://creativecommons.org/licenses/by/4.0/", "open"),
        ("cc0", "open"),
        ("public-domain", "open"),
        ("cc_by", "open"),
        ("cc-by-sa", "open"),
        ("cc by-nc", "non_commercial"),
        ("cc-by-nc-nd", "non_commercial"),
        ("cc_by_nc", "non_commercial"),
        ("https://creativecommons.org/licenses/by-nc/4.0/", "non_commercial"),
        ("non-commercial use only", "non_commercial"),
        ("publisher-specific-oa", "unknown"),
        ("elsevier.com/tdm/userlicense", "unknown"),
        ("", "unknown"),
        ("all rights reserved", "unknown"),
    ],
)
def test_license_classification(text: str, expected: str) -> None:
    assert classify_license(text) == expected


def test_non_commercial_is_refused_unless_explicitly_allowed() -> None:
    strict = LicensePolicy()
    allowed_use, reason = strict.decide("cc by-nc")
    assert allowed_use == "non_commercial"
    assert reason is not None and "non-commercial" in reason
    assert strict.decide("cc by") == ("open", None)
    permissive = LicensePolicy(allow_non_commercial=True)
    assert permissive.decide("cc by-nc") == ("non_commercial", None)


# -- records ------------------------------------------------------------


def record(**overrides: Any) -> SourceRecord:
    values: dict[str, Any] = {
        "source": "openalex",
        "source_id": "W1",
        "title": "A paper",
        "authors": ("Doe J",),
        "year": 2024,
        "doi": "https://doi.org/10.1000/X",
        "pmid": "PMID: 42",
        "openalex_id": "https://openalex.org/W1",
        "published_at": "2024-05-01",
        "license": "cc-by",
        "raw_sha256": "a" * 64,
        "retrieved_at": "2026-01-01T00:00:00+00:00",
    }
    values.update(overrides)
    return SourceRecord(**values)


def test_record_maps_to_a_paper_with_canonical_identifiers() -> None:
    paper = record().paper(allowed_use="open")

    assert paper.doi == "10.1000/x"
    assert paper.pmid == "42"
    assert paper.openalex_id == "W1"
    assert paper.source == "openalex"
    assert paper.allowed_use == "open"
    assert paper.license == "cc-by"
    assert paper.retrieved_at == "2026-01-01T00:00:00+00:00"


def test_record_without_a_year_falls_back_to_published_at() -> None:
    paper = record(year=0, published_at="2021-07-01").paper(allowed_use="open")
    assert paper.year == 2021


def test_record_without_any_year_is_refused() -> None:
    with pytest.raises(ValueError, match="year"):
        record(year=0, published_at="").paper(allowed_use="unknown")


def test_a_source_flag_is_not_a_retraction_check() -> None:
    paper = record(is_retracted=True).paper(allowed_use="unknown")

    assert paper.is_retracted is False
    assert paper.retraction_checked_at is None


def test_record_without_an_identifier_is_refused() -> None:
    with pytest.raises(ValueError, match="identifier"):
        record(doi=None, pmid=None, pmcid=None, openalex_id=None, arxiv_id=None).paper(
            allowed_use="unknown"
        )


def test_record_round_trips_through_its_cache_encoding() -> None:
    original = record(referenced_works=("W2", "W3"), full_text_url="https://example.org/x")

    decoded = SourceRecord.from_json(original.to_json())

    assert decoded == original


# -- adapter base -------------------------------------------------------


def make_client(handler: Any) -> HttpClient:
    def transport(request: Any) -> RawResponse:
        return handler(request)

    return HttpClient(
        policies=[HostPolicy("api.example.org", min_interval=0.0)],
        transport=transport,
        now=lambda: NOW,
    )


class FakeAdapter(SourceAdapter):
    name = "fake"
    batch_size = 2
    metadata_ttl = 3600
    negative_ttl = 60

    def __init__(self, client: HttpClient, cache: HttpCache | None = None) -> None:
        super().__init__(client, cache)
        self.calls: list[list[str]] = []
        self.records: dict[str, SourceRecord] = {}
        self.failures: set[str] = set()

    def _fetch_batch(self, ids: list[SourceId]) -> dict[str, SourceRecord]:
        self.calls.append([sid.key for sid in ids])
        if any(sid.key in self.failures for sid in ids):
            raise HttpError(503, "https://api.example.org/batch", attempts=3)
        return {sid.key: self.records[sid.key] for sid in ids if sid.key in self.records}

    def _full_text_url(self, record: SourceRecord) -> str | None:
        return record.full_text_url or None


def make_adapter(tmp_path: Path) -> tuple[FakeAdapter, HttpClient]:
    client = make_client(lambda request: RawResponse(200, {}, b"jats", request.url))
    adapter = FakeAdapter(client, HttpCache(tmp_path / "cache.db"))
    return adapter, client


def test_fetch_returns_outcomes_in_input_order_and_splits_batches(
    tmp_path: Path,
) -> None:
    adapter, _ = make_adapter(tmp_path)
    for value in ("W1", "W2", "W3"):
        adapter.records[f"openalex_id:{value}"] = record(source_id=value, openalex_id=value)

    outcomes = adapter.fetch(
        [
            SourceId("openalex_id", "W1"),
            SourceId("openalex_id", "W2"),
            SourceId("openalex_id", "W3"),
        ]
    )

    assert [outcome.status for outcome in outcomes] == ["ok", "ok", "ok"]
    assert adapter.calls == [["openalex_id:W1", "openalex_id:W2"], ["openalex_id:W3"]]


def test_second_fetch_is_served_from_the_cache(tmp_path: Path) -> None:
    adapter, _ = make_adapter(tmp_path)
    adapter.records["openalex_id:W1"] = record(openalex_id="W1")

    first = adapter.fetch([SourceId("openalex_id", "W1")])
    second = adapter.fetch([SourceId("openalex_id", "W1")])

    assert first[0].cached is False
    assert second[0].cached is True
    assert second[0].record == first[0].record
    assert len(adapter.calls) == 1


def test_missing_items_are_negative_cached(tmp_path: Path) -> None:
    adapter, _ = make_adapter(tmp_path)

    first = adapter.fetch([SourceId("openalex_id", "W9")])
    second = adapter.fetch([SourceId("openalex_id", "W9")])

    assert first[0].status == "not_found"
    assert second[0].status == "not_found"
    assert second[0].cached is True
    assert len(adapter.calls) == 1


def test_a_failed_batch_marks_its_items_as_errors(tmp_path: Path) -> None:
    adapter, _ = make_adapter(tmp_path)
    adapter.records["openalex_id:W1"] = record(openalex_id="W1")
    adapter.records["openalex_id:W2"] = record(openalex_id="W2")
    adapter.failures.add("openalex_id:W2")

    outcomes = adapter.fetch([SourceId("openalex_id", "W1"), SourceId("openalex_id", "W2")])

    assert [outcome.status for outcome in outcomes] == ["error", "error"]
    assert outcomes[0].problem


def test_not_found_from_the_source_is_not_an_error(tmp_path: Path) -> None:
    class MissingAdapter(FakeAdapter):
        def _fetch_batch(self, ids: list[SourceId]) -> dict[str, SourceRecord]:
            raise HttpNotFound(404, "https://api.example.org/x")

    adapter = MissingAdapter(make_client(lambda request: RawResponse(200, {}, b"", request.url)))
    outcomes = adapter.fetch([SourceId("openalex_id", "W1")])

    assert outcomes[0].status == "not_found"


def test_full_text_is_fetched_and_cached(tmp_path: Path) -> None:
    adapter, _ = make_adapter(tmp_path)
    record_with_text = record(openalex_id="W1", full_text_url="https://api.example.org/full")

    first = adapter.fetch_full_text(record_with_text)
    second = adapter.fetch_full_text(record_with_text)

    assert first is not None and first.raw == b"jats" and first.kind == "jats"
    assert second == first


def test_full_text_absent_when_the_record_has_no_url(tmp_path: Path) -> None:
    adapter, _ = make_adapter(tmp_path)

    assert adapter.fetch_full_text(record(openalex_id="W1")) is None


def test_outcome_carries_the_canonical_id(tmp_path: Path) -> None:
    adapter, _ = make_adapter(tmp_path)
    adapter.records["openalex_id:W1"] = record(openalex_id="W1")

    outcome = adapter.fetch([SourceId("openalex_id", "W1")])[0]

    assert isinstance(outcome, FetchOutcome)
    assert outcome.source_id.key == "openalex_id:W1"


class CountingCache(HttpCache):
    """Counts how the adapter writes, to keep cache writes batched."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.batches = 0
        self.items = 0

    def put_many(self, entries: Any) -> int:
        self.batches += 1
        self.items += len(list(entries))
        return super().put_many(entries)


def test_adapter_writes_fetched_records_in_one_cache_batch(tmp_path: Path) -> None:
    cache = CountingCache(tmp_path / "cache.db")
    adapter = FakeAdapter(
        make_client(lambda request: RawResponse(200, {}, b"", request.url)), cache
    )
    adapter.records["openalex_id:W1"] = record(openalex_id="W1")
    adapter.records["openalex_id:W2"] = record(openalex_id="W2")

    adapter.fetch([SourceId("openalex_id", "W1"), SourceId("openalex_id", "W2")])

    assert cache.batches == 1
    assert cache.items == 2


def test_local_identifier_round_trips_and_normalises() -> None:
    sid = parse_source_id("local:Case-1")
    assert (sid.scheme, sid.value, sid.key) == ("local", "case-1", "local:case-1")


def test_a_bare_slug_is_not_guessed_as_a_local_identifier() -> None:
    with pytest.raises(ValueError):
        parse_source_id("case-1")


def test_network_adapters_do_not_claim_local_identifiers() -> None:
    from lise.ingest.records import NETWORK_ID_SCHEMES
    from lise.ingest.sources.openalex import OpenAlexSource

    assert "local" not in NETWORK_ID_SCHEMES
    assert "local" not in OpenAlexSource.supported_schemes


def test_local_slug_pattern_is_the_same_object_in_both_modules() -> None:
    from lise.ingest.records import _VALUE_PATTERNS
    from lise.models import LOCAL_ID_PATTERN

    assert _VALUE_PATTERNS["local"] is LOCAL_ID_PATTERN


def test_a_doi_link_is_a_doi_only_on_a_doi_host() -> None:
    assert parse_source_id("https://doi.org/10.1000/x").scheme == "doi"
    assert parse_source_id("doi.org/10.1000/x").scheme == "doi"
    assert parse_source_id("https://dx.doi.org/10.1000/x").scheme == "doi"
    with pytest.raises(ValueError, match="cannot tell"):
        parse_source_id("https://evil.example/?next=doi.org/10.1000/x")
    with pytest.raises(ValueError, match="cannot tell"):
        parse_source_id("https://doi.org.evil.example/10.1000/x")
