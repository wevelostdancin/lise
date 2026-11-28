"""Tests for the bulk-import bookmark: planning, resume, and honest counts."""

from __future__ import annotations

import gzip
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore
from lise.cli import main
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.pmc_queue import PmcQueue, queue_path
from lise.ingest.pmc_s3 import PmcOaImporter, count_versions
from lise.kernel import SqliteKernel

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
        rows = connection.execute("SELECT version, attempts FROM items").fetchall()
    return {str(version): int(attempts) for version, attempts in rows}


def _inventory(path: Path, versions: list[str]) -> Path:
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        for version in versions:
            handle.write(
                f'"pmc-oa-opendata","metadata/{version}.json","2026-01-08T11:47:59.000Z","f25d"\n'
            )
    return path


def test_queue_settles_finished_versions_and_keeps_errors_retryable(tmp_path: Path) -> None:
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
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
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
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


def test_batch_lookup_probes_the_version_key_instead_of_scanning_status(
    tmp_path: Path,
) -> None:
    """A status filter in this query scanned the run and cost 32 ms per batch.

    The bookmark is asked about every batch of a resume, so the lookup must probe
    (run_id, version), not sift the finished rows of the whole run.
    """
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
    queue.close()

    with sqlite3.connect(queue.path) as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT version, status FROM items"
            " WHERE run_id = ? AND version IN (?, ?)",
            ("r1", "PMC1.1", "PMC2.1"),
        ).fetchall()

    detail = " ".join(str(row[-1]) for row in plan)
    assert "version=?" in detail
    assert "items_status" not in detail


def test_a_run_cannot_be_reused_for_another_source_or_session(tmp_path: Path) -> None:
    queue = PmcQueue(tmp_path / "q.db")
    first = queue.create_run("r1", session_id="s1", source=SOURCE)

    again = queue.create_run("r1", session_id="s1", source=SOURCE)
    assert again["created_at"] == first["created_at"]

    with pytest.raises(ValueError, match="another session or source"):
        queue.create_run("r1", session_id="s1", source={**SOURCE, "limit": 10})
    with pytest.raises(ValueError, match="another session or source"):
        queue.create_run("r1", session_id="s2", source=SOURCE)
    queue.close()


def test_queue_path_sits_next_to_the_corpus(tmp_path: Path) -> None:
    assert queue_path(tmp_path / "lise.db") == Path(f"{tmp_path / 'lise.db'}.ingest-pmc.db")


def test_importing_twice_with_a_bookmark_spends_no_second_request(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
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
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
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
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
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
    queue = PmcQueue(tmp_path / "q.db")
    queue.create_run("r1", session_id="s1", source=SOURCE)
    queue.plan("r1", ["PMC1.1", "PMC2.1"])
    queue.record_many("r1", [("PMC1.1", "attached", "p1", "", "r1")])

    counts = count_versions(["PMC1.1", "PMC2.1", "PMC3.1"], queue=queue, run_id="r1", chunk=1)

    assert counts == {"versions": 3, "recorded": 1, "todo": 2}
    assert count_versions(["PMC1.1", "PMC2.1"]) == {
        "versions": 2,
        "recorded": 0,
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
    assert not queue_path(db).exists()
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
    assert not queue_path(db).exists()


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
