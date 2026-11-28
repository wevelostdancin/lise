"""Tests for the PMC Open Access S3 importer: inventory, listing, admission."""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.license import LicensePolicy
from lise.ingest.pmc_s3 import (
    PmcOaImporter,
    list_article_prefixes,
    read_inventory,
)
from lise.kernel import SqliteKernel

HOST = "pmc-oa-opendata.s3.amazonaws.com"
NOW = datetime(2026, 1, 2, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures" / "jats_article.xml"


def _client(responder: Any):
    calls: list[str] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request.url)
        return RawResponse(status=200, headers={}, body=responder(request), url=request.url)

    client = HttpClient(
        policies=[HostPolicy(HOST, min_interval=0.0, retries=0)],
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    return client, calls


def _metadata(**changes: Any) -> bytes:
    pmcid = str(changes.get("pmcid") or "PMC1")
    data: dict[str, Any] = {
        "pmcid": pmcid,
        "version": 1,
        "pmid": int(pmcid.removeprefix("PMC")),
        "doi": f"10.1000/{pmcid.lower()}",
        "title": "A fixture article",
        "citation": "Journal. 2024 Mar;1(1):1-2.",
        "is_pmc_openaccess": True,
        "is_manuscript": False,
        "is_retracted": False,
        "license_code": "CC BY",
        "xml_url": "s3://pmc-oa-opendata/PMC1.1/PMC1.1.xml?md5=abc",
    }
    data.update(changes)
    return json.dumps(data).encode("utf-8")


def _list_xml(prefixes: list[str], token: str = "") -> bytes:
    body = "".join(f"<CommonPrefixes><Prefix>{item}</Prefix></CommonPrefixes>" for item in prefixes)
    tail = f"<NextContinuationToken>{token}</NextContinuationToken>" if token else ""
    return (
        '<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        f"{body}{tail}</ListBucketResult>"
    ).encode()


def test_read_inventory_yields_versions_from_a_gzipped_csv(tmp_path: Path) -> None:
    path = tmp_path / "inventory.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        handle.write('"pmc-oa-opendata","metadata/PMC1.1.json","2026-01-08T11:47:59.000Z","f25d"\n')
        handle.write('"pmc-oa-opendata","PMC2.1/PMC2.1.xml","2026-01-08T11:48:00.000Z","a479"\n')

    assert list(read_inventory(path)) == ["PMC1.1"]


def test_list_article_prefixes_follows_the_continuation_token() -> None:
    pages = [_list_xml(["PMC1.1/", "PMC2.1/"], token="t2"), _list_xml(["PMC3.1/"])]

    client, calls = _client(lambda _: pages.pop(0))

    assert list_article_prefixes(client) == ["PMC1.1", "PMC2.1", "PMC3.1"]
    assert len(calls) == 2


def test_import_attaches_a_paper_with_its_artifact(kernel: SqliteKernel, tmp_path: Path) -> None:
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        if "/metadata/" in request.url:
            return _metadata()
        return body

    client, _ = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    report = importer.import_versions(["PMC1.1"], session_id="s1")

    assert report.attached == 1
    assert report.failed == 0
    paper_id = kernel.corpus().resolve_paper({"pmcid": "PMC1"})
    assert paper_id is not None
    entity = kernel.corpus().get(paper_id)
    assert entity.payload["artifact_sha256"]


NO_AUTHORS = (
    b"<article><front><article-meta><title-group><article-title>Editorial</article-title>"
    b"</title-group><pub-date><year>2024</year></pub-date></article-meta></front>"
    b'<body><sec sec-type="results"><p>Text.</p></sec></body></article>'
)


def test_import_reports_an_incomplete_record_apart_from_errors(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    def responder(request: Any) -> bytes:
        return _metadata(pmcid="PMC2") if "/metadata/" in request.url else NO_AUTHORS

    client, _ = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    report = importer.import_versions(["PMC2.1"], session_id="s1")

    assert report.skipped_incomplete == 1
    assert report.failed == 0


def test_import_skips_a_retracted_article_without_fetching_the_body(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    client, calls = _client(lambda request: _metadata(is_retracted=True))
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    report = importer.import_versions(["PMC1.1"], session_id="s1")

    assert report.skipped_retracted == 1
    assert not any(url.endswith(".xml") for url in calls)


def test_import_refuses_a_non_commercial_licence(kernel: SqliteKernel, tmp_path: Path) -> None:
    client, _ = _client(lambda request: _metadata(license_code="CC BY-NC"))
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    report = importer.import_versions(["PMC1.1"], session_id="s1")

    assert report.skipped_license == 1


def test_import_admits_a_non_commercial_licence_when_allowed(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata(license_code="CC BY-NC") if "/metadata/" in request.url else body

    client, _ = _client(responder)
    importer = PmcOaImporter(
        kernel,
        FileArtifactStore(tmp_path / "artifacts"),
        client,
        policy=LicensePolicy(allow_non_commercial=True),
    )

    report = importer.import_versions(["PMC1.1"], session_id="s1")

    assert report.attached == 1


def test_importing_the_same_version_twice_reports_it_as_known(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata() if "/metadata/" in request.url else body

    client, calls = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    first = importer.import_versions(["PMC1.1"], session_id="s1")
    assert len(calls) == 2  # metadata and body: the version goes over the wire once

    # A fresh client has an empty response cache, so a transport call here is a
    # real new request and not a replay of the first import's cached response.
    again, again_calls = _client(responder)
    second = PmcOaImporter(
        kernel, FileArtifactStore(tmp_path / "artifacts"), again
    ).import_versions(["PMC1.1"], session_id="s1")

    assert first.attached == 1
    assert second.known == 1
    assert second.attached == 0
    assert again_calls == []  # S3 was asked exactly once in total
    assert [item.status for item in second.items] == ["known"]
    assert second.items[0].paper_id == first.items[0].paper_id


def test_import_discovers_supplements_from_media_urls(kernel: SqliteKernel, tmp_path: Path) -> None:
    """The metadata names the files, so discovery costs no extra request."""
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        if "/metadata/" in request.url:
            return _metadata(
                media_urls=[
                    "s3://pmc-oa-opendata/PMC1.1/fig1.jpg?md5=abc",
                    "s3://pmc-oa-opendata/PMC1.1/table%20s1.xlsx?md5=def",
                ]
            )
        return body

    client, calls = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    importer.import_versions(["PMC1.1"], session_id="s1")

    paper_id = kernel.corpus().resolve_paper({"pmcid": "PMC1"})
    rows = kernel.corpus().supplements_of(paper_id)
    assert [row["filename"] for row in rows] == ["fig1.jpg", "table s1.xlsx"]
    assert {row["status"] for row in rows} == {"discovered"}
    assert {row["allowed_use"] for row in rows} == {"open"}
    assert rows[0]["media_type"] == "image/jpeg"
    # Only the metadata and the body were fetched: no supplement bytes.
    assert not any(url.endswith((".jpg", ".xlsx")) for url in calls)


def test_reimport_of_a_known_article_still_discovers_supplements(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A known paper still awaiting its body learns what its version ships.

    A paper with a real artifact is settled before any request, so only the
    one that still needs a text reaches the metadata that names supplements.
    """
    from lise.models import Paper
    from lise.service import attach_paper

    attach_paper(
        kernel,
        Paper(title="A fixture article", authors=("A",), year=2024, pmcid="PMC1"),
        session_id="s1",
    )
    paper_id = kernel.corpus().resolve_paper({"pmcid": "PMC1"})
    assert kernel.corpus().supplements_of(paper_id) == []

    body = FIXTURE.read_bytes()

    def with_media(request: Any) -> bytes:
        if "/metadata/" in request.url:
            return _metadata(media_urls=["s3://pmc-oa-opendata/PMC1.1/s1.pdf?md5=abc"])
        return body

    client, _ = _client(with_media)
    PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client).import_versions(
        ["PMC1.1"], session_id="s1"
    )

    assert [row["filename"] for row in kernel.corpus().supplements_of(paper_id)] == ["s1.pdf"]


def test_import_batch_reports_the_manifest_and_binds_the_topic(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """The bridge needs one batch with its own manifest and its corpus thread."""
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata() if "/metadata/" in request.url else body

    client, _ = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    corpus_run, items = importer.import_batch(
        ["PMC1.1"], session_id="s1", run_id="hyd-1", topic_id="topic-1"
    )

    assert [item.status for item in items] == ["attached"]
    assert items[0].full_text is True
    manifest = kernel.get_run(corpus_run)
    assert manifest is not None
    assert manifest["payload"]["bookmark_run_id"] == "hyd-1"
    entity = kernel.corpus().get(items[0].paper_id)
    assert entity is not None and entity.topic_id == "topic-1"
    # The provenance names the door that actually admitted the paper, not the
    # bulk importer it shares its admission code with.
    assert entity.payload["lineage"]["tool"] == "hydrate-pmc"


def test_import_batch_records_a_request_that_admission_refused(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A fetched body that cannot become a paper still leaves an honest run.

    The manifest is written before admission on purpose: a crash between
    `attach_paper` and the bookmark must not leave a paper that names a run
    nobody recorded. A refusal decided before the request (no body, licence,
    retraction) still writes nothing.
    """
    body = (
        b"<article><front><article-meta><title-group>"
        b"<article-title>No year</article-title></title-group>"
        b"<contrib-group><contrib><name><surname>Doe</surname></name></contrib>"
        b"</contrib-group></article-meta></front><body><sec><p>"
        + b"Body without a publication date. " * 20
        + b"</p></sec></body></article>"
    )

    def responder(request: Any) -> bytes:
        if "/metadata/" in request.url:
            return _metadata(citation="Journal.")
        return body

    client, _ = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    corpus_run, items = importer.import_batch(["PMC1.1"], session_id="s1", run_id="hyd-1")

    assert [item.status for item in items] == ["skipped_incomplete"]
    manifest = kernel.get_run(corpus_run)
    assert manifest is not None
    assert manifest["payload"]["requested"] == 1
    assert kernel.corpus().resolve_paper({"pmcid": "PMC1"}) is None


def test_import_batch_reports_a_missing_artifact_as_an_error(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A declared body that vanished from the store is a failure, not a refusal.

    A refusal is final because the object version is immutable; a lost artifact
    is local state that can come back, so the caller must be able to retry.
    """
    from lise.models import Paper
    from lise.service import attach_paper

    full = FileArtifactStore(tmp_path / "artifacts")
    attach_paper(
        kernel,
        Paper(title="Known", authors=("A",), year=2024, doi="10.1000/pmc1"),
        session_id="s1",
        artifact_store=full,
        artifact_text="The body the quotes were checked against.",
    )
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata() if "/metadata/" in request.url else body

    client, _ = _client(responder)
    empty = FileArtifactStore(tmp_path / "empty")
    _, items = PmcOaImporter(kernel, empty, client).import_batch(
        ["PMC1.1"], session_id="s1", run_id="hyd-1"
    )

    assert [item.status for item in items] == ["error"]
    assert "missing from the store" in items[0].problem
    assert items[0].paper_id
    assert items[0].full_text is False


def test_import_batch_of_nothing_writes_no_manifest(kernel: SqliteKernel, tmp_path: Path) -> None:
    """An empty batch is not a run: nothing is asked and nothing is recorded."""
    client, calls = _client(lambda request: _metadata())
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    corpus_run, items = importer.import_batch([], session_id="s1", run_id="hyd-1")

    assert (corpus_run, items) == ("", [])
    assert calls == []


def test_import_batch_of_known_papers_writes_no_manifest(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A batch settled before any request has no run of its own to record."""
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata() if "/metadata/" in request.url else body

    client, calls = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    first_run, first_items = importer.import_batch(
        ["PMC1.1"], session_id="s1", run_id="hyd-1"
    )
    assert first_run
    assert len(calls) == 2

    again, again_calls = _client(responder)
    second_run, second_items = PmcOaImporter(
        kernel, FileArtifactStore(tmp_path / "artifacts"), again
    ).import_batch(["PMC1.1"], session_id="s1", run_id="hyd-2")

    assert second_run == ""
    assert [item.status for item in second_items] == ["known"]
    assert second_items[0].paper_id == first_items[0].paper_id
    assert again_calls == []


def test_import_of_a_paper_with_a_deleted_artifact_is_not_known(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A digest whose bytes vanished is a retry, not a settled version."""
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata() if "/metadata/" in request.url else body

    artifacts = FileArtifactStore(tmp_path / "artifacts")
    client, _ = _client(responder)
    importer = PmcOaImporter(kernel, artifacts, client)

    first = importer.import_versions(["PMC1.1"], session_id="s1")
    paper_id = first.items[0].paper_id
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    digest = entity.payload["artifact_sha256"]

    (artifacts.root / digest[:2] / f"{digest}.txt.gz").unlink()
    again, again_calls = _client(responder)
    second = PmcOaImporter(kernel, artifacts, again).import_versions(
        ["PMC1.1"], session_id="s1"
    )

    assert first.attached == 1
    assert second.known == 0
    assert second.failed == 1
    assert len(again_calls) == 2  # the version went back to the bucket
    assert second.items[0].paper_id == paper_id
    assert second.items[0].full_text is False
    assert "missing from the store" in second.items[0].problem


def test_import_batch_filling_a_known_paper_counts_the_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A paper known by DOI gains the body, and the report says so."""
    from lise.models import Paper
    from lise.service import attach_paper

    attach_paper(
        kernel,
        Paper(title="Known", authors=("A",), year=2024, doi="10.1000/pmc1"),
        session_id="s1",
    )
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        return _metadata() if "/metadata/" in request.url else body

    client, _ = _client(responder)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "artifacts"), client)

    _, items = importer.import_batch(["PMC1.1"], session_id="s1", run_id="hyd-1")

    assert [item.status for item in items] == ["known"]
    assert items[0].full_text is True
    assert kernel.corpus().get(items[0].paper_id).payload["artifact_sha256"]


def test_parallel_import_gives_the_same_report_as_sequential(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """Order and outcomes do not depend on how many fetches run at once."""
    body = FIXTURE.read_bytes()

    def responder(request: Any) -> bytes:
        if "/metadata/" in request.url:
            version = request.url.rsplit("/", 1)[-1].split(".")[0]
            return _metadata(pmcid=version)
        return body

    versions = ["PMC77401.1", "PMC77402.1", "PMC77403.1", "PMC77404.1"]
    sequential_client, _ = _client(responder)
    parallel_client, _ = _client(responder)

    with SqliteKernel(tmp_path / "sequential.db") as first:
        sequential = PmcOaImporter(
            first, FileArtifactStore(tmp_path / "a1"), sequential_client
        ).import_versions(versions, session_id="s1", workers=1)
    with SqliteKernel(tmp_path / "parallel.db") as second:
        parallel = PmcOaImporter(
            second, FileArtifactStore(tmp_path / "a2"), parallel_client
        ).import_versions(versions, session_id="s1", workers=4)

    assert [item.version for item in parallel.items] == [item.version for item in sequential.items]
    assert [item.status for item in parallel.items] == [item.status for item in sequential.items]
    assert parallel.attached == sequential.attached == 4
