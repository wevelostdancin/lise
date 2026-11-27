"""The network-facing CLI commands, with the HTTP seam replaced by a fake."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.cli import main
from lise.ingest.cache import HttpCache
from lise.ingest.http import DEFAULT_POLICIES, HttpClient, RawResponse
from lise.kernel import SqliteKernel
from lise.store import SqliteCorpusStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)

_WORK = {
    "id": "https://openalex.org/W1",
    "doi": "https://doi.org/10.1000/x",
    "title": "A CLI Ingested Paper",
    "publication_year": 2024,
    "publication_date": "2024-05-01",
    "ids": {"openalex": "https://openalex.org/W1", "doi": "https://doi.org/10.1000/x"},
    "authorships": [{"author": {"display_name": "Doe J"}}],
    "primary_location": {"license": "cc-by"},
    "is_retracted": False,
    "referenced_works": [],
}


def _transport(request: Any) -> RawResponse:
    host = request.url.split("/")[2]
    if host == "api.openalex.org":
        body = json.dumps({"meta": {"count": 1}, "results": [_WORK]}).encode()
    elif host == "api.crossref.org":
        body = json.dumps(
            {"message": {"DOI": "10.1000/x", "title": ["A CLI Ingested Paper"]}}
        ).encode()
    elif host == "eutils.ncbi.nlm.nih.gov":
        body = b"<PubmedArticleSet></PubmedArticleSet>"
    elif host == "www.ebi.ac.uk":
        body = json.dumps({"resultList": {"result": []}}).encode()
    else:
        body = b"{}"
    return RawResponse(200, {"Content-Type": "application/json"}, body, request.url)


def fake_client(args: Any) -> HttpClient:
    policies = [replace(policy, min_interval=0.0) for policy in DEFAULT_POLICIES]
    return HttpClient(policies=policies, transport=_transport, now=lambda: NOW)


@pytest.fixture
def cli_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lise.cli._build_client", fake_client)


def test_local_identifier_without_a_file_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_client(args: Any) -> HttpClient:
        raise AssertionError("a local id must be refused before any client is built")

    monkeypatch.setattr("lise.cli._build_client", no_client)

    code = main(
        [
            "ingest",
            "--db",
            str(tmp_path / "lise.db"),
            "--id",
            "local:case-1",
            "--session",
            "s1",
        ]
    )

    assert code == 2
    assert "ingest: local identifiers need --file PATH" in capsys.readouterr().err


def test_ingest_command_writes_a_paper_and_prints_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], cli_client: None
) -> None:
    db = tmp_path / "lise.db"

    code = main(
        [
            "ingest",
            "--db",
            str(db),
            "--id",
            "doi:10.1000/x",
            "--session",
            "s1",
            "--no-full-text",
            "--no-retraction-check",
            "--json",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["attached"] == 1
    with SqliteKernel(db) as kernel:
        paper = SqliteCorpusStore(kernel).page(kind="paper", limit=1)[0]
        assert paper.payload["title"] == "A CLI Ingested Paper"
        assert paper.payload["allowed_use"] == "open"


def test_ingest_reports_a_skipped_non_commercial_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    work = {**_WORK, "primary_location": {"license": "cc by-nc"}}

    def transport(request: Any) -> RawResponse:
        return RawResponse(
            200,
            {"Content-Type": "application/json"},
            json.dumps({"results": [work]}).encode(),
            request.url,
        )

    def client(args: Any) -> HttpClient:
        policies = [replace(policy, min_interval=0.0) for policy in DEFAULT_POLICIES]
        return HttpClient(policies=policies, transport=transport, now=lambda: NOW)

    monkeypatch.setattr("lise.cli._build_client", client)

    code = main(
        [
            "ingest",
            "--db",
            str(tmp_path / "lise.db"),
            "--id",
            "doi:10.1000/x",
            "--session",
            "s1",
            "--no-full-text",
            "--no-retraction-check",
            "--json",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["skipped"] == 1


def test_ingest_exits_non_zero_when_a_source_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def transport(request: Any) -> RawResponse:
        return RawResponse(500, {}, b"boom", request.url)

    def client(args: Any) -> HttpClient:
        policies = [replace(policy, min_interval=0.0, retries=0) for policy in DEFAULT_POLICIES]
        return HttpClient(policies=policies, transport=transport, now=lambda: NOW)

    monkeypatch.setattr("lise.cli._build_client", client)

    code = main(
        [
            "ingest",
            "--db",
            str(tmp_path / "lise.db"),
            "--id",
            "doi:10.1000/x",
            "--session",
            "s1",
            "--no-full-text",
            "--no-retraction-check",
        ]
    )

    assert code == 1


def test_cache_command_reports_stats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cache_path = tmp_path / "cache.db"
    with HttpCache(cache_path) as cache:
        cache.store(
            source="openalex",
            item_key="doi:10.1000/x",
            status="ok",
            body=b"{}",
            url="https://api.openalex.org/works",
            content_type="application/json",
            ttl_seconds=60,
            now=NOW,
        )

    code = main(["cache", "--cache", str(cache_path), "--json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["entries"] == 1


def test_sources_command_lists_the_registry(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["sources", "--json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert "openalex" in report["sources"]
    assert "europepmc" in report["sources"]
    assert any(host["host"] == "eutils.ncbi.nlm.nih.gov" for host in report["hosts"])


def test_refresh_command_rechecks_the_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], cli_client: None
) -> None:
    db = tmp_path / "lise.db"
    main(
        [
            "ingest",
            "--db",
            str(db),
            "--id",
            "doi:10.1000/x",
            "--session",
            "s1",
            "--no-full-text",
            "--no-retraction-check",
        ]
    )
    capsys.readouterr()

    code = main(
        [
            "refresh",
            "--db",
            str(db),
            "--session",
            "s1",
            "--max-age-days",
            "0",
            "--json",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["checked"] == 1
    assert report["clean"] == 1
