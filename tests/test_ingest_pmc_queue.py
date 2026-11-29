"""Tests for the bulk-import bookmark: planning, resume, and honest counts."""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore
from lise.cli import main
from lise.ingest.bookmark import KIND_PMC, BookmarkQueue, bookmark_path
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.pmc_s3 import PmcOaImporter, count_versions
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper

HOST = "pmc-oa-opendata.s3.amazonaws.com"
NOW = datetime(2026, 1, 2, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures" / "jats_article.xml"
SOURCE = {"kind": "inventory", "path": "/tmp/inventory.csv.gz", "limit": None}


def _metadata(version: str, **changes: Any) -> bytes:
    pmcid = version.split(".")[0]
    data: dict[str, Any] = {
        "pmcid": pmcid,
        "version": 1,
        "pmid": int(pmcid.removeprefix("PMC")),
        "doi": f"10.1000/{pmcid.lower()}",
        "title": f"Article {pmcid}",
        "citation": "Journal. 2024 Mar;1(1):1-2.",
        "is_pmc_openaccess": True,
        "is_manuscript": False,
        "is_retracted": False,
        "license_code": "CC BY",
        "xml_url": f"s3://pmc-oa-opendata/{version}/{version}.xml?md5=abc",
    }
    data.update(changes)
    return json.dumps(data).encode("utf-8")


def _ok(request: Any) -> RawResponse:
    """Metadata and body for any version, as the bucket would answer."""
    if "/metadata/" in request.url:
        version = request.url.rsplit("/", 1)[-1].removesuffix(".json")
        return RawResponse(200, {}, _metadata(version), request.url)
    return RawResponse(200, {}, FIXTURE.read_bytes(), request.url)


def _client(handler: Any = _ok) -> tuple[HttpClient, list[str]]:
    calls: list[str] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request.url)
        return handler(request)

    client = HttpClient(
        policies=[HostPolicy(HOST, min_interval=0.0, retries=0)],
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    return client, calls


def _attempts(path: Path) -> dict[str, int]:
    with sqlite3.connect(path) as connection:
        rows = connection.execute("SELECT work_key, attempts FROM items").fetchall()
    return {str(version): int(attempts) for version, attempts in rows}


def _inventory(path: Path, versions: list[str]) -> Path:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        for version in versions:
            handle.write(
                f'"pmc-oa-opendata","metadata/{version}.json","2026-01-08T11:47:59.000Z","f25d"\n'
            )
    return path


def test_queue_settles_finished_versions_and_keeps_errors_retryable(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    queue.plan("r1", ["PMC1.1", "PMC2.1", "PMC3.1"])

    assert queue.settled_among("r1", ["PMC1.1", "PMC2.1", "PMC3.1", "PMC4.1"]) == set()

    queue.record_many(
        "r1",
        [
            ("PMC1.1", "attached", "p1", "", "r1"),
            ("PMC2.1", "skipped_license", None, "non-commercial", "r1"),
            ("PMC3.1", "error", None, "HTTP 500", "r1"),
        ],
    )

    assert queue.settled_among("r1", ["PMC1.1", "PMC2.1", "PMC3.1"]) == {"PMC1.1", "PMC2.1"}
    assert queue.counts("r1") == {
        "planned": 3,
        "attached": 1,
        "skipped_license": 1,
        "error": 1,
    }
    queue.close()


def test_replanning_a_failed_version_keeps_its_outcome_and_counts_attempts(
    tmp_path: Path,
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    queue.plan("r1", ["PMC1.1"])
    queue.record_many("r1", [("PMC1.1", "error", None, "boom", "r1")])

    # A resumed batch plans again before fetching; the pending insert must not
    # erase the failure or the attempt that produced it.
    queue.plan("r1", ["PMC1.1"])
    assert queue.counts("r1") == {"planned": 1, "error": 1}
    assert _attempts(queue.path) == {"PMC1.1": 1}

    queue.record_many("r1", [("PMC1.1", "attached", "p1", "", "r1")])
    assert _attempts(queue.path) == {"PMC1.1": 2}
    queue.close()


def test_batch_lookup_probes_the_work_key_instead_of_scanning_status(
    tmp_path: Path,
) -> None:
    """A status filter in this query scanned the run and cost 32 ms per batch.

    The bookmark is asked about every batch of a resume, so the lookup must probe
    (run_id, work_key), not sift the finished rows of the whole run.
    """
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    queue.close()

    with sqlite3.connect(queue.path) as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT work_key, status FROM items"
            " WHERE run_id = ? AND work_key IN (?, ?)",
            ("r1", "PMC1.1", "PMC2.1"),
        ).fetchall()

    detail = " ".join(str(row[-1]) for row in plan)
    assert "work_key=?" in detail
    assert "items_status" not in detail


def test_a_run_cannot_be_reused_for_another_source_or_session(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    first = queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)

    again = queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    assert again["created_at"] == first["created_at"]

    with pytest.raises(ValueError, match="another session, source or policy"):
        queue.create_run("r1", kind=KIND_PMC, session_id="s1", source={**SOURCE, "limit": 10})
    with pytest.raises(ValueError, match="another session, source or policy"):
        queue.create_run("r1", kind=KIND_PMC, session_id="s2", source=SOURCE)
    with pytest.raises(ValueError, match="another session, source or policy"):
        queue.create_run(
            "r1",
            kind=KIND_PMC,
            session_id="s1",
            source=SOURCE,
            options={"allow_non_commercial": True},
        )
    queue.close()


def test_bookmark_path_sits_next_to_the_corpus(tmp_path: Path) -> None:
    assert bookmark_path(tmp_path / "lise.db") == Path(f"{tmp_path / 'lise.db'}.bookmark.db")


def test_importing_twice_with_a_bookmark_spends_no_second_request(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    client, calls = _client()
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client)
    versions = ["PMC1.1", "PMC2.1"]

    first = importer.import_versions(versions, session_id="s1", run_id="r1", queue=queue)

    assert first.attached == 2
    assert first.skipped_recorded == 0
    assert _attempts(queue.path) == {"PMC1.1": 1, "PMC2.1": 1}
    spent = len(calls)

    second = importer.import_versions(versions, session_id="s1", run_id="r1", queue=queue)

    assert second.requested == 0
    assert second.skipped_recorded == 2
    assert len(calls) == spent
    assert _attempts(queue.path) == {"PMC1.1": 1, "PMC2.1": 1}
    queue.close()


def test_resume_retries_only_the_failed_version(kernel: SqliteKernel, tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    healing = {"PMC2.1": False}

    def flaky(request: Any) -> RawResponse:
        if "/metadata/PMC2.1.json" in request.url and not healing["PMC2.1"]:
            return RawResponse(500, {}, b"boom", request.url)
        return _ok(request)

    client, _ = _client(flaky)
    importer = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client)
    versions = ["PMC1.1", "PMC2.1", "PMC3.1"]

    first = importer.import_versions(versions, session_id="s1", run_id="r1", queue=queue, chunk=3)

    assert [item.status for item in first.items] == ["attached", "error", "attached"]
    assert first.skipped_recorded == 0

    healing["PMC2.1"] = True
    resumed_client, calls = _client(flaky)
    resumed = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), resumed_client)
    second = resumed.import_versions(versions, session_id="s1", run_id="r1", queue=queue, chunk=3)

    assert second.requested == 1
    assert second.attached == 1
    # The retry handles PMC2.1 first; the stream then skips the two settled
    # versions and does not re-fetch the one this run already attempted.
    assert second.skipped_recorded == 2
    assert all("PMC2.1" in url for url in calls)
    assert _attempts(queue.path) == {"PMC1.1": 1, "PMC2.1": 2, "PMC3.1": 1}

    third_client, calls_third = _client()
    third = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), third_client).import_versions(
        versions, session_id="s1", run_id="r1", queue=queue
    )
    assert third.requested == 0
    assert third.skipped_recorded == 3
    assert calls_third == []
    queue.close()


def test_a_planned_but_unfetched_version_is_picked_up_on_resume(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A kill between plan and fetch leaves a pending row, not lost work."""
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    queue.plan("r1", ["PMC9.1"])
    assert queue.counts("r1") == {"planned": 1, "pending": 1}

    client, calls = _client()
    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC9.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert report.attached == 1
    assert len(calls) == 2
    assert _attempts(queue.path) == {"PMC9.1": 1}
    queue.close()


def test_count_versions_splits_what_the_bookmark_already_settled(tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    queue.plan("r1", ["PMC1.1", "PMC2.1"])
    queue.record_many("r1", [("PMC1.1", "attached", "p1", "", "r1")])

    counts = count_versions(["PMC1.1", "PMC2.1", "PMC3.1"], queue=queue, run_id="r1", chunk=1)

    assert counts == {"versions": 3, "recorded": 1, "retryable": 1, "todo": 2}
    assert count_versions(["PMC1.1", "PMC2.1"]) == {
        "versions": 2,
        "recorded": 0,
        "retryable": 0,
        "todo": 2,
    }
    queue.close()


def test_dry_run_counts_without_creating_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1", "PMC2.1"])
    db = tmp_path / "lise.db"

    def no_client(args: Any) -> HttpClient:
        client, _ = _client()
        return client

    monkeypatch.setattr("lise.cli._build_client", no_client)

    code = main(
        ["ingest-pmc", "--db", str(db), "--inventory", str(inventory), "--dry-run", "--json"]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["versions"] == 2
    assert payload["recorded"] == 0
    assert payload["todo"] == 2
    assert not db.exists()
    assert not bookmark_path(db).exists()
    assert not Path(f"{db}.artifacts").exists()


def test_cli_resume_of_a_finished_run_touches_no_network(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1", "PMC2.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)

    first = main(
        [
            "ingest-pmc",
            "--db",
            str(db),
            "--session",
            "s1",
            "--inventory",
            str(inventory),
            "--run-id",
            "r1",
            "--json",
        ]
    )
    assert first == 0
    assert json.loads(capsys.readouterr().out)["attached"] == 2

    def refusing(args: Any) -> HttpClient:
        client, _ = _client(lambda request: pytest.fail(f"unexpected request: {request.url}"))
        return client

    monkeypatch.setattr("lise.cli._build_client", refusing)

    code = main(["ingest-pmc", "--db", str(db), "--resume", "r1", "--json"])

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["requested"] == 0
    assert report["skipped_recorded"] == 2


def test_cli_resume_reports_a_missing_inventory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
            ]
        )
        == 0
    )
    inventory.unlink()

    code = main(["ingest-pmc", "--db", str(db), "--resume", "r1"])

    assert code == 1
    assert "ingest-pmc:" in capsys.readouterr().err


def test_cli_resume_rejects_a_second_source_and_an_unknown_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "lise.db"

    assert main(["ingest-pmc", "--db", str(db), "--resume", "r1", "--limit", "3"]) == 2
    assert "--resume replays the recorded source" in capsys.readouterr().err

    assert main(["ingest-pmc", "--db", str(db), "--resume", "nope"]) == 1
    assert "unknown run 'nope'" in capsys.readouterr().err
    assert not db.exists()
    assert not bookmark_path(db).exists()


def test_cli_requires_a_session_for_a_fresh_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])

    code = main(["ingest-pmc", "--db", str(tmp_path / "lise.db"), "--inventory", str(inventory)])

    assert code == 2
    assert "--session is required" in capsys.readouterr().err


def test_cli_rejects_a_chunk_smaller_than_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])

    code = main(
        [
            "ingest-pmc",
            "--db",
            str(tmp_path / "lise.db"),
            "--inventory",
            str(inventory),
            "--session",
            "s1",
            "--chunk",
            "0",
        ]
    )

    assert code == 2
    assert "--chunk must be at least 1" in capsys.readouterr().err


NO_AUTHORS_BODY = (
    b"<article><front><article-meta><title-group><article-title>Editorial</article-title>"
    b"</title-group><pub-date><year>2024</year></pub-date></article-meta></front>"
    b"<body><sec><p>" + b"Text of an authorless record. " * 20 + b"</p></sec></body></article>"
)


NO_YEAR = (
    b"<article><front><article-meta><title-group><article-title>Dateless</article-title>"
    b'</title-group><contrib-group><contrib contrib-type="author"><name>'
    b"<surname>Doe</surname><given-names>J</given-names></name></contrib></contrib-group>"
    b"</article-meta></front><body><sec><p>"
    + b"Text of the dateless record. " * 20
    + b"</p></sec></body></article>"
)


def test_resume_retries_a_recorded_failure_the_source_no_longer_lists(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A snapshot moves on: a failed version must not become unreachable."""
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    queue.plan("r1", ["PMC7.1"])
    queue.record_many("r1", [("PMC7.1", "error", None, "HTTP 500", "r1")])
    client, calls = _client()

    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC1.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert report.attached == 2
    assert {item.version for item in report.items} == {"PMC7.1", "PMC1.1"}
    assert _attempts(queue.path) == {"PMC7.1": 2, "PMC1.1": 1}
    assert "error" not in queue.counts("r1")
    assert len(calls) == 4
    queue.close()


def test_duplicate_versions_in_one_batch_are_one_request(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    client, calls = _client()

    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC1.1", "PMC1.1"], session_id="s1", run_id="r1", queue=queue, chunk=10
    )

    assert len(report.items) == 1
    assert report.attached == 1
    assert len(calls) == 2
    assert _attempts(queue.path) == {"PMC1.1": 1}
    queue.close()


def test_a_missing_object_is_terminal_and_never_asked_again(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)

    def gone(request: Any) -> RawResponse:
        return RawResponse(404, {}, b"no such object", request.url)

    client, _ = _client(gone)
    first = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC404.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert first.not_found == 1
    assert first.failed == 0
    assert queue.counts("r1") == {"planned": 1, "not_found": 1}

    quiet, calls = _client()
    second = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), quiet).import_versions(
        ["PMC404.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert second.requested == 0
    assert second.skipped_recorded == 1
    assert calls == []
    queue.close()


def test_a_record_without_a_year_is_incomplete_not_an_error(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)

    def responder(request: Any) -> RawResponse:
        if "/metadata/" in request.url:
            return RawResponse(
                200,
                {},
                _metadata("PMC3.1", citation="Journal of Nothing."),
                request.url,
            )
        return RawResponse(200, {}, NO_YEAR, request.url)

    client, _ = _client(responder)
    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC3.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert report.skipped_incomplete == 1
    assert report.failed == 0
    assert queue.counts("r1")["skipped_incomplete"] == 1
    queue.close()


def test_a_known_paper_without_text_gets_the_body(kernel: SqliteKernel, tmp_path: Path) -> None:
    """The bridge can attach a paper by DOI and no body; the bulk import fills it."""
    paper = Paper(
        title="Article PMC1",
        authors=("Doe J",),
        year=2024,
        pmid="1",
        pmcid="PMC1",
        doi="10.1000/pmc1",
        source="crossref",
        retrieved_at=NOW.isoformat(),
    )
    paper_id = attach_paper(kernel, paper, session_id="s1")
    assert kernel.corpus().get(paper_id).payload.get("artifact_sha256") is None

    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    client, _ = _client()
    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC1.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert report.known == 1
    assert report.attached == 0
    assert kernel.corpus().get(paper_id).payload["artifact_sha256"]
    queue.close()


def test_a_new_version_does_not_rewrite_the_first_artifact(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    first_client, _ = _client()
    first = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), first_client).import_versions(
        ["PMC1.1"], session_id="s1", run_id="r1", queue=queue
    )
    paper_id = first.items[0].paper_id
    digest = kernel.corpus().get(paper_id).payload["artifact_sha256"]

    second_client, calls = _client()
    second = PmcOaImporter(
        kernel, FileArtifactStore(tmp_path / "a"), second_client
    ).import_versions(["PMC1.2"], session_id="s1", run_id="r1", queue=queue)

    assert second.known == 1
    # The paper's body is already stored, so a newer version of the same PMCID is
    # answered from the corpus alone: no request at all, and the first artifact
    # still stands (a newer version never rewrites it).
    assert calls == []
    assert kernel.corpus().get(paper_id).payload["artifact_sha256"] == digest
    queue.close()


def test_each_batch_registers_its_own_corpus_run(kernel: SqliteKernel, tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)
    client, _ = _client()

    PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC1.1", "PMC2.1", "PMC3.1"], session_id="s1", run_id="r1", queue=queue, chunk=1
    )

    with sqlite3.connect(queue.path) as connection:
        runs = [row[0] for row in connection.execute("SELECT DISTINCT corpus_run_id FROM items")]
    assert len(runs) == 3
    for run_id in runs:
        assert kernel.get_run(run_id) is not None
        assert run_id.startswith("r1-")
    queue.close()


def test_cli_resume_hint_keeps_a_custom_bookmark_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    custom = tmp_path / "custom-queue.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)

    code = main(
        [
            "ingest-pmc",
            "--db",
            str(db),
            "--session",
            "s1",
            "--inventory",
            str(inventory),
            "--run-id",
            "r1",
            "--queue",
            str(custom),
        ]
    )

    assert code == 0
    err = capsys.readouterr().err
    assert f"--queue {custom}" in err
    assert not bookmark_path(db).exists()


def test_cli_resume_cannot_change_the_licence_policy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
            ]
        )
        == 0
    )
    capsys.readouterr()

    code = main(["ingest-pmc", "--db", str(db), "--resume", "r1", "--allow-non-commercial"])

    assert code == 2
    assert "contradicts the recorded run" in capsys.readouterr().err


def test_cli_dry_run_reads_an_existing_bookmark_without_writing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1", "PMC2.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
            ]
        )
        == 0
    )
    capsys.readouterr()
    bookmark = bookmark_path(db)
    before = hashlib.sha256(bookmark.read_bytes()).hexdigest()

    code = main(
        [
            "ingest-pmc",
            "--db",
            str(db),
            "--inventory",
            str(inventory),
            "--run-id",
            "r1",
            "--dry-run",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["recorded"] == 2
    assert payload["todo"] == 0
    assert hashlib.sha256(bookmark.read_bytes()).hexdigest() == before


def test_cli_resume_refuses_a_corrupt_source_instead_of_listing_the_bucket(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
            ]
        )
        == 0
    )
    capsys.readouterr()
    with sqlite3.connect(bookmark_path(db)) as connection:
        connection.execute("UPDATE runs SET source = '{}'")
        connection.commit()

    def refusing(args: Any) -> HttpClient:
        client, _ = _client(lambda request: pytest.fail(f"unexpected request: {request.url}"))
        return client

    monkeypatch.setattr("lise.cli._build_client", refusing)

    code = main(["ingest-pmc", "--db", str(db), "--resume", "r1"])

    assert code == 1
    assert "no readable source" in capsys.readouterr().err


def test_cli_rejects_a_non_positive_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["ingest-pmc", "--db", str(tmp_path / "lise.db"), "--limit", "0"])

    assert code == 2
    assert "--limit must be at least 1" in capsys.readouterr().err


def test_a_known_textless_paper_that_cannot_be_filled_is_not_called_known(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """Closing a textless paper as "known" would hide it forever."""
    paper = Paper(
        title="Article PMC1",
        authors=("Doe J",),
        year=2024,
        pmid="1",
        pmcid="PMC1",
        doi="10.1000/pmc1",
        source="crossref",
        retrieved_at=NOW.isoformat(),
    )
    paper_id = attach_paper(kernel, paper, session_id="s1")
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)

    def no_authors(request: Any) -> RawResponse:
        if "/metadata/" in request.url:
            return RawResponse(200, {}, _metadata("PMC1.1"), request.url)
        return RawResponse(200, {}, NO_AUTHORS_BODY, request.url)

    client, _ = _client(no_authors)
    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC1.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert report.skipped_incomplete == 1
    assert report.known == 0
    assert report.items[0].paper_id == paper_id
    assert "no authors" in report.items[0].problem
    assert queue.counts("r1") == {"planned": 1, "skipped_incomplete": 1}
    queue.close()


def test_a_retry_that_fails_again_is_not_fetched_twice_in_one_resume(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)

    def broken(request: Any) -> RawResponse:
        if "/metadata/" in request.url:
            return RawResponse(500, {}, b"boom", request.url)
        return _ok(request)

    first_client, _ = _client(broken)
    first = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), first_client).import_versions(
        ["PMC1.1"], session_id="s1", run_id="r1", queue=queue
    )
    assert first.failed == 1
    assert _attempts(queue.path) == {"PMC1.1": 1}

    again_client, calls = _client(broken)
    second = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), again_client).import_versions(
        ["PMC1.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert second.failed == 1
    assert len(second.items) == 1
    assert _attempts(queue.path) == {"PMC1.1": 2}
    assert len(calls) == 1  # metadata only, the body is never requested
    queue.close()


def test_the_report_caps_its_rows_but_not_its_counts(kernel: SqliteKernel, tmp_path: Path) -> None:
    client, _ = _client()
    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC1.1", "PMC2.1", "PMC3.1"], session_id="s1", max_items=1
    )

    assert len(report.items) == 1
    assert report.requested == 3
    assert report.attached == 3
    assert report.omitted == 2
    assert report.as_dict()["omitted"] == 2


def test_a_batch_of_refusals_writes_no_manifest(kernel: SqliteKernel, tmp_path: Path) -> None:
    queue = BookmarkQueue(tmp_path / "q.db")
    queue.create_run("r1", kind=KIND_PMC, session_id="s1", source=SOURCE)

    def refused(request: Any) -> RawResponse:
        return RawResponse(200, {}, _metadata("PMC9.1", license_code="CC BY-NC"), request.url)

    client, _ = _client(refused)
    report = PmcOaImporter(kernel, FileArtifactStore(tmp_path / "a"), client).import_versions(
        ["PMC9.1"], session_id="s1", run_id="r1", queue=queue
    )

    assert report.skipped_license == 1
    with sqlite3.connect(tmp_path / "lise.db") as connection:
        assert connection.execute("SELECT COUNT(*) FROM corpus_runs").fetchone()[0] == 0
    with sqlite3.connect(queue.path) as connection:
        assert connection.execute("SELECT corpus_run_id FROM items").fetchone()[0] == ""
    queue.close()


def test_a_bookmark_of_another_schema_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "q.db"
    queue = BookmarkQueue(path)
    queue.close()
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
        connection.commit()

    with pytest.raises(ValueError, match="has schema 99"):
        BookmarkQueue(path)
    with pytest.raises(ValueError, match="has schema 99"):
        BookmarkQueue(path, writable=False)


def test_a_read_only_open_refuses_a_plain_sqlite_file(tmp_path: Path) -> None:
    path = tmp_path / "not-a-bookmark.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE something (id TEXT)")
        connection.commit()

    with pytest.raises(ValueError, match="not a bookmark file"):
        BookmarkQueue(path, writable=False)


def test_cli_exit_code_is_one_when_a_version_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"

    def failing(args: Any) -> HttpClient:
        client, _ = _client(lambda request: RawResponse(500, {}, b"boom", request.url))
        return client

    monkeypatch.setattr("lise.cli._build_client", failing)

    code = main(
        [
            "ingest-pmc",
            "--db",
            str(db),
            "--session",
            "s1",
            "--inventory",
            str(inventory),
            "--run-id",
            "r1",
        ]
    )

    assert code == 1
    assert "failed 1" in capsys.readouterr().out


def test_cli_resume_rejects_another_session(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
            ]
        )
        == 0
    )
    capsys.readouterr()

    code = main(["ingest-pmc", "--db", str(db), "--resume", "r1", "--session", "s2"])

    assert code == 2
    assert "recorded for session 's1'" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("first_flags", "resume_flags"),
    [([], ["--allow-unknown-license"]), (["--allow-unknown-license"], [])],
    ids=["widening", "narrowing"],
)
def test_cli_resume_refuses_a_changed_unknown_license_rule(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    first_flags: list[str],
    resume_flags: list[str],
) -> None:
    """A resumed run keeps the licence rule it was planned under."""
    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
                *first_flags,
            ]
        )
        == 0
    )
    capsys.readouterr()
    queue = BookmarkQueue(bookmark_path(db), writable=False)
    try:
        options = queue.get_run("r1")["options"]
    finally:
        queue.close()

    code = main(["ingest-pmc", "--db", str(db), "--resume", "r1", *resume_flags])

    assert options["allow_unknown_license"] is bool(first_flags)
    assert code == 2
    assert "--allow-unknown-license contradicts the recorded run" in capsys.readouterr().err


def test_cli_resume_replays_the_recorded_unknown_license_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A matching resume feeds the flag to the bulk importer's policy."""
    from lise.ingest.license import LicensePolicy

    inventory = _inventory(tmp_path / "inventory.csv.gz", ["PMC1.1"])
    db = tmp_path / "lise.db"
    working, _ = _client()
    monkeypatch.setattr("lise.cli._build_client", lambda args: working)
    assert (
        main(
            [
                "ingest-pmc",
                "--db",
                str(db),
                "--session",
                "s1",
                "--inventory",
                str(inventory),
                "--run-id",
                "r1",
                "--allow-unknown-license",
            ]
        )
        == 0
    )

    seen: dict[str, Any] = {}
    original = LicensePolicy

    def policy(**kwargs: Any) -> LicensePolicy:
        seen.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr("lise.ingest.license.LicensePolicy", policy)
    code = main(
        ["ingest-pmc", "--db", str(db), "--resume", "r1", "--allow-unknown-license", "--json"]
    )

    assert code == 0
    assert seen["allow_unknown"] is True


def test_the_old_import_sidecar_is_adopted_once(tmp_path: Path) -> None:
    """A bookmark from before version 4 is copied, not rewritten."""
    from lise.cli import _adopt_legacy_bookmark

    db = tmp_path / "corpus.db"
    legacy = Path(f"{db}.ingest-pmc.db")
    with sqlite3.connect(legacy) as connection:
        connection.executescript(
            "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "CREATE TABLE runs (run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,"
            " updated_at TEXT NOT NULL, session_id TEXT NOT NULL,"
            " source TEXT NOT NULL DEFAULT '{}', options TEXT NOT NULL DEFAULT '{}');"
            "CREATE TABLE items (run_id TEXT NOT NULL, version TEXT NOT NULL,"
            " status TEXT NOT NULL, paper_id TEXT, attempts INTEGER NOT NULL DEFAULT 0,"
            " last_error TEXT NOT NULL DEFAULT '', corpus_run_id TEXT NOT NULL DEFAULT '',"
            " updated_at TEXT NOT NULL, PRIMARY KEY (run_id, version));"
        )
        connection.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '1')")
        connection.execute(
            "INSERT INTO runs(run_id, created_at, updated_at, session_id)"
            " VALUES ('r1', '2026-01-01', '2026-01-02', 's1')"
        )
        connection.execute(
            "INSERT INTO items(run_id, version, status, updated_at)"
            " VALUES ('r1', 'PMC1.1', 'pending', '2026-01-02')"
        )
        connection.commit()

    path = bookmark_path(db)
    _adopt_legacy_bookmark(db, path)
    _adopt_legacy_bookmark(db, path)  # idempotent

    queue = BookmarkQueue(path, writable=False)
    try:
        assert queue.get_run("r1")["kind"] == KIND_PMC  # type: ignore[index]
        assert [item.work_key for item in queue.retryable("r1")] == ["PMC1.1"]
    finally:
        queue.close()
    # The old file still carries its own schema and rows.
    with sqlite3.connect(legacy) as connection:
        stored = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        assert stored[0] == "1"
