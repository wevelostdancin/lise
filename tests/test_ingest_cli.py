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


# -- local file import ----------------------------------------------------


@pytest.fixture
def local_text_file(tmp_path: Path) -> Path:
    path = tmp_path / "paper.txt"
    path.write_text("ROCK inhibition raised phagocytosis in the retina.", encoding="utf-8")
    return path


def _no_client(args: Any) -> HttpClient:
    raise AssertionError("a local file import must not build an HTTP client")


def _local_argv(path: Path, db: Path, **kw: Any) -> list[str]:
    argv = ["ingest", "--db", str(db), "--session", "s1", "--file", str(path)]
    for ident in kw.get("ids", ["local:case-1"]):
        argv += ["--id", ident]
    title = kw.get("title", "Synthetic")
    if title is not None:
        argv += ["--title", title]
    for author in kw.get("authors", ["A"]):
        argv += ["--author", author]
    year = kw.get("year", "2024")
    if year is not None:
        argv += ["--year", year]
    argv += kw.get("extra", [])
    return argv


def test_ingest_file_writes_a_paper_artifact_and_verifies_a_quote(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    local_text_file: Path,
) -> None:
    from lise.artifacts import FileArtifactStore, normalize_text, sha256_of
    from lise.models import Claim
    from lise.service import attach_claim

    monkeypatch.setattr("lise.cli._build_client", _no_client)
    db = tmp_path / "lise.db"
    text = local_text_file.read_text(encoding="utf-8")

    code = main(_local_argv(local_text_file, db, extra=["--json"]))

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["attached"] == 1
    with SqliteKernel(db) as kernel:
        paper = SqliteCorpusStore(kernel).page(kind="paper", limit=1)[0]
        assert paper.payload["local_id"] == "case-1"
        assert paper.payload["source"] == "local_file"
        assert paper.payload["artifact_sha256"] == sha256_of(normalize_text(text))
        quote = "raised phagocytosis"
        start = text.find(quote)
        claim_id = attach_claim(
            kernel,
            Claim(
                text="ROCK inhibition raises phagocytosis",
                paper_id=paper.id,
                locator="p.1",
                quote=quote,
                quote_offsets=(start, start + len(quote)),
            ),
            session_id="s1",
            artifact_store=FileArtifactStore(Path(f"{db}.artifacts")),
        )
        assert claim_id


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ids": ["doi:10.1000/x"]},
        {"ids": ["local:a", "local:b"]},
        {"title": None},
        {"authors": []},
        {"year": None},
        {"extra": ["--source", "openalex"]},
        {"extra": ["--enrich-known"]},
        {"extra": ["--no-full-text"]},
    ],
)
def test_file_import_rejects_contradictory_or_incomplete_flags(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    local_text_file: Path,
    kwargs: Any,
) -> None:
    monkeypatch.setattr("lise.cli._build_client", _no_client)

    code = main(_local_argv(local_text_file, tmp_path / "lise.db", **kwargs))

    assert code == 2
    assert "ingest:" in capsys.readouterr().err


def test_file_import_reports_a_missing_file_as_an_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("lise.cli._build_client", _no_client)

    code = main(_local_argv(tmp_path / "missing.txt", tmp_path / "lise.db"))

    assert code == 1
    assert "ingest:" in capsys.readouterr().err


def test_file_import_prints_the_standard_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    local_text_file: Path,
) -> None:
    monkeypatch.setattr("lise.cli._build_client", _no_client)

    code = main(_local_argv(local_text_file, tmp_path / "lise.db"))

    assert code == 0
    out = capsys.readouterr().out
    assert "run " in out and "attached" in out and "freshness " in out


def test_fetch_supplements_downloads_and_reports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The command fetches discovered bytes, records them and prints a report."""
    from lise.ingest.http import DEFAULT_POLICIES, HttpClient, RawResponse
    from lise.models import Paper
    from lise.service import attach_paper, discover_supplements

    db = tmp_path / "cli.db"
    calls: list[str] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request.url)
        return RawResponse(200, {"content-type": "application/pdf"}, b"%PDF-1.4", request.url)

    def client(args: Any, max_bytes: int | None = None) -> HttpClient:
        policies = [replace(policy, min_interval=0.0) for policy in DEFAULT_POLICIES]
        extra = {"max_bytes": max_bytes} if max_bytes is not None else {}
        return HttpClient(policies=policies, transport=transport, now=lambda: NOW, **extra)

    monkeypatch.setattr("lise.cli._build_client", client)
    with SqliteKernel(db) as kernel:
        paper_id = attach_paper(
            kernel,
            Paper(title="Paper", authors=("A",), year=2024, pmcid="PMC1"),
            session_id="s1",
        )
        discover_supplements(
            kernel,
            paper_id,
            [
                {
                    "filename": "s1.pdf",
                    "source_url": "s3://pmc-oa-opendata/PMC1.1/s1.pdf?md5=abc",
                    "media_type": "application/pdf",
                    "license": "CC BY",
                    "allowed_use": "open",
                }
            ],
            session_id="s1",
        )

    code = main(["fetch-supplements", "--db", str(db), "--all", "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"requested": 1, "fetched": 1}
    assert payload["items"][0]["filename"] == "s1.pdf"
    assert calls == ["https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/s1.pdf"]
    with SqliteKernel(db) as kernel:
        assert kernel.corpus().supplements_of(paper_id)[0]["status"] == "fetched"


def test_fetch_supplements_needs_a_selector(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without --paper or --all the command refuses instead of fetching everything."""
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass

    code = main(["fetch-supplements", "--db", str(db)])

    assert code == 2
    assert "--paper" in capsys.readouterr().err


def test_ingest_flag_reaches_the_ingest_and_fulltext_policies(
    tmp_path: Path, cli_client: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ingest doors are built from the same parser flag."""
    from lise.ingest.fulltext import PmcFullTextResolver
    from lise.ingest.pipeline import IngestPolicy

    seen: dict[str, Any] = {}

    def policy(**kwargs: Any) -> IngestPolicy:
        seen["policy"] = kwargs
        return IngestPolicy(**kwargs)

    def resolver(client: Any, **kwargs: Any) -> PmcFullTextResolver:
        seen["resolver"] = kwargs
        return PmcFullTextResolver(client, **kwargs)

    monkeypatch.setattr("lise.ingest.pipeline.IngestPolicy", policy)
    monkeypatch.setattr("lise.cli.PmcFullTextResolver", resolver)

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
            "--allow-unknown-license",
        ]
    )

    assert code == 0
    assert seen["policy"]["allow_unknown_license"] is True
    assert seen["resolver"]["allow_unknown"] is True


def test_fetch_supplements_flag_reaches_the_license_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supplement door gets the same opt-in, not a hard-coded policy."""
    seen: dict[str, Any] = {}
    from lise.ingest.license import LicensePolicy

    original = LicensePolicy

    def policy(**kwargs: Any) -> LicensePolicy:
        seen.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr("lise.ingest.license.LicensePolicy", policy)
    monkeypatch.setattr("lise.cli._build_client", lambda args, **kwargs: fake_client(args))

    code = main(
        [
            "fetch-supplements",
            "--db",
            str(tmp_path / "lise.db"),
            "--all",
            "--allow-unknown-license",
        ]
    )

    assert code == 0
    assert seen["allow_unknown"] is True

