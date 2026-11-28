"""Supplementary material: discovery from metadata, lazy fetch, licence gates."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore
from lise.ingest.errors import TransportError
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.license import LicensePolicy
from lise.ingest.supplements import (
    SKIPPED_KIND,
    SupplementFetcher,
    filename_of,
    media_type_of,
    s3_https,
    supplement_entries,
)
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper, discover_supplements, supplements_of

HOST = "pmc-oa-opendata.s3.amazonaws.com"
NOW = datetime(2026, 1, 2, tzinfo=UTC)


def _client(body: bytes = b"payload", *, status: int = 200) -> tuple[HttpClient, list[str]]:
    calls: list[str] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request.url)
        return RawResponse(
            status=status, headers={"content-type": "application/pdf"}, body=body, url=request.url
        )

    client = HttpClient(
        policies=[HostPolicy(HOST, min_interval=0.0, retries=0)],
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    return client, calls


def _paper(kernel: SqliteKernel) -> str:
    return attach_paper(
        kernel,
        Paper(title="Paper", authors=("A",), year=2024, pmcid="PMC1"),
        session_id="s1",
    )


def test_supplement_entries_read_the_metadata_shape() -> None:
    """media_urls are filenames under s3:// with an md5 query; the licence is the article's."""
    entries = supplement_entries(
        [
            "s3://pmc-oa-opendata/PMC1.1/fig1.jpg?md5=abc",
            "s3://pmc-oa-opendata/PMC1.1/table%20s1.xlsx?md5=def",
            "",
            None,
        ],
        license="CC BY",
    )

    assert [entry["filename"] for entry in entries] == ["fig1.jpg", "table s1.xlsx"]
    assert entries[0]["media_type"] == "image/jpeg"
    assert entries[1]["media_type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert all(entry["allowed_use"] == "open" for entry in entries)


def test_supplement_url_and_media_helpers() -> None:
    assert s3_https("s3://pmc-oa-opendata/PMC1.1/x.pdf?md5=1") == (
        "https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/x.pdf"
    )
    assert s3_https("https://example.org/x.pdf") == "https://example.org/x.pdf"
    assert filename_of("s3://b/PMC1.1/a%20b.csv?md5=2") == "a b.csv"
    assert media_type_of("unknown.weird") == ""


def test_discover_requires_a_known_paper(kernel: SqliteKernel) -> None:
    with pytest.raises(ValueError, match="unknown paper"):
        discover_supplements(
            kernel,
            "missing",
            [{"filename": "a.pdf", "source_url": "https://example.org/a.pdf"}],
            session_id="s1",
        )


def test_discover_stores_the_promise_without_bytes(kernel: SqliteKernel) -> None:
    """Discovery is metadata work: nothing is downloaded and no artifact appears."""
    paper_id = _paper(kernel)

    recorded = discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "fig1.jpg",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/fig1.jpg?md5=abc",
                "media_type": "image/jpeg",
                "license": "CC BY",
                "allowed_use": "open",
            }
        ],
        session_id="s1",
    )

    rows = supplements_of(kernel, paper_id)
    assert recorded == 1
    assert rows[0]["status"] == "discovered"
    assert rows[0]["artifact_sha256"] is None
    assert rows[0]["allowed_use"] == "open"
    assert kernel.corpus().pending_supplements() == rows


def test_fetcher_stores_bytes_and_marks_the_row(kernel: SqliteKernel, tmp_path: Path) -> None:
    """A fetched supplement is an artifact: digest, size and status are recorded."""
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "table.xlsx",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/table.xlsx?md5=abc",
                "media_type": "",
                "license": "CC BY",
                "allowed_use": "open",
            }
        ],
        session_id="s1",
    )
    client, calls = _client(b"xlsx-bytes")
    artifacts = FileArtifactStore(tmp_path / "artifacts")

    report = SupplementFetcher(kernel, artifacts, client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1"
    )

    row = supplements_of(kernel, paper_id)[0]
    assert report.counts() == {"requested": 1, "fetched": 1}
    assert calls == ["https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/table.xlsx"]
    assert row["status"] == "fetched"
    assert row["bytes"] == len(b"xlsx-bytes")
    assert artifacts.get_bytes(row["artifact_sha256"]) == b"xlsx-bytes"
    assert kernel.corpus().pending_supplements() == []


def test_fetcher_refuses_a_non_commercial_supplement_without_opt_in(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "video.mp4",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/video.mp4",
                "media_type": "video/mp4",
                "license": "CC BY-NC",
                "allowed_use": "non_commercial",
            }
        ],
        session_id="s1",
    )
    client, calls = _client(b"video")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1"
    )

    assert report.counts() == {"requested": 1, "skipped_license": 1}
    assert calls == []
    assert supplements_of(kernel, paper_id)[0]["status"] == "skipped_license"


def test_fetcher_admits_non_commercial_with_opt_in(kernel: SqliteKernel, tmp_path: Path) -> None:
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "video.mp4",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/video.mp4",
                "media_type": "video/mp4",
                "license": "CC BY-NC",
                "allowed_use": "non_commercial",
            }
        ],
        session_id="s1",
    )
    client, _ = _client(b"video")

    report = SupplementFetcher(
        kernel,
        FileArtifactStore(tmp_path / "a"),
        client,
        policy=LicensePolicy(allow_non_commercial=True),
    ).fetch(kernel.corpus().pending_supplements(), run_id="r1", include_figures=True)

    assert report.counts() == {"requested": 1, "fetched": 1}
    assert supplements_of(kernel, paper_id)[0]["status"] == "fetched"


def test_fetcher_refuses_an_unknown_licence(kernel: SqliteKernel, tmp_path: Path) -> None:
    """An unknown licence is not open: the bytes stay where they are."""
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "x.pdf",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/x.pdf",
                "media_type": "",
                "license": "TDM",
                "allowed_use": "unknown",
            }
        ],
        session_id="s1",
    )
    client, calls = _client(b"pdf")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1"
    )

    assert report.counts() == {"requested": 1, "skipped_license": 1}
    assert calls == []
    assert supplements_of(kernel, paper_id)[0]["status"] == "skipped_license"


def test_fetcher_admits_unknown_with_opt_in(kernel: SqliteKernel, tmp_path: Path) -> None:
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "x.pdf",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/x.pdf",
                "media_type": "",
                "license": "TDM",
                "allowed_use": "unknown",
            }
        ],
        session_id="s1",
    )
    rows = kernel.corpus().pending_supplements()
    client, calls = _client(b"pdf")
    artifacts = FileArtifactStore(tmp_path / "a")

    refused = SupplementFetcher(kernel, artifacts, client).fetch(rows, run_id="r1")
    assert refused.counts() == {"requested": 1, "skipped_license": 1}
    assert calls == []
    assert supplements_of(kernel, paper_id)[0]["status"] == "skipped_license"

    fetched = SupplementFetcher(
        kernel, artifacts, client, policy=LicensePolicy(allow_unknown=True)
    ).fetch(rows, run_id="r2")

    assert fetched.counts() == {"requested": 1, "fetched": 1}
    assert calls == ["https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/x.pdf"]
    assert supplements_of(kernel, paper_id)[0]["status"] == "fetched"


def test_fetcher_refuses_an_oversized_supplement(kernel: SqliteKernel, tmp_path: Path) -> None:
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "big.mov",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/big.mov",
                "media_type": "video/quicktime",
                "license": "CC BY",
                "allowed_use": "open",
            }
        ],
        session_id="s1",
    )
    client, _ = _client(b"x" * 100)

    report = SupplementFetcher(
        kernel, FileArtifactStore(tmp_path / "a"), client, max_bytes=10
    ).fetch(kernel.corpus().pending_supplements(), run_id="r1", include_figures=True)

    assert report.counts() == {"requested": 1, "error": 1}
    assert "over the 10 limit" in report.items[0].problem
    assert supplements_of(kernel, paper_id)[0]["status"] == "error"


def test_fetcher_reports_a_transport_error_and_keeps_the_run(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "a.pdf",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/a.pdf",
                "media_type": "",
                "license": "CC BY",
                "allowed_use": "open",
            }
        ],
        session_id="s1",
    )

    def failing(request: Any) -> RawResponse:
        raise TransportError(request.url, attempts=1, reason="connection reset")

    client = HttpClient(
        policies=[HostPolicy(HOST, min_interval=0.0, retries=0)],
        transport=failing,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1"
    )

    assert report.counts() == {"requested": 1, "error": 1}
    row = supplements_of(kernel, paper_id)[0]
    assert row["status"] == "error"
    assert "connection reset" in row["problem"]


def test_fetcher_filters_by_kind(kernel: SqliteKernel, tmp_path: Path) -> None:
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "a.pdf",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/a.pdf",
                "license": "CC BY",
                "allowed_use": "open",
            },
            {
                "filename": "b.xlsx",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/b.xlsx",
                "license": "CC BY",
                "allowed_use": "open",
            },
        ],
        session_id="s1",
    )
    client, calls = _client(b"data")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1", kinds=["xlsx"]
    )

    assert report.counts() == {"requested": 1, "fetched": 1}
    assert len(calls) == 1
    assert calls[0].endswith("b.xlsx")


def test_default_fetch_skips_figures_and_takes_tables(kernel: SqliteKernel, tmp_path: Path) -> None:
    """Only the table is requested; the figure is reported and left pending."""
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "fig1.jpg",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/fig1.jpg",
                "license": "CC BY",
                "allowed_use": "open",
            },
            {
                "filename": "data.zip",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/data.zip",
                "license": "CC BY",
                "allowed_use": "open",
            },
        ],
        session_id="s1",
    )
    client, calls = _client(b"zip-bytes")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1"
    )

    assert report.counts() == {"requested": 2, SKIPPED_KIND: 1, "fetched": 1}
    items = {item.filename: item for item in report.items}
    assert items["fig1.jpg"].status == SKIPPED_KIND
    assert "jpg" in items["fig1.jpg"].problem
    assert items["data.zip"].status == "fetched"
    assert calls == ["https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/data.zip"]
    # skipped_kind is only a report status; the promise stays discovered so an
    # opt-in can fetch the figure later (the schema cannot store that status).
    rows = {row["filename"]: row for row in supplements_of(kernel, paper_id)}
    assert rows["fig1.jpg"]["status"] == "discovered"
    assert rows["data.zip"]["status"] == "fetched"


def test_include_figures_fetches_a_jpeg(kernel: SqliteKernel, tmp_path: Path) -> None:
    """An explicit opt-in downloads a figure the default rule left alone."""
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "fig1.jpg",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/fig1.jpg",
                "license": "CC BY",
                "allowed_use": "open",
            }
        ],
        session_id="s1",
    )
    client, calls = _client(b"jpeg-bytes")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1", include_figures=True
    )

    assert report.counts() == {"requested": 1, "fetched": 1}
    assert calls == ["https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/fig1.jpg"]
    assert supplements_of(kernel, paper_id)[0]["status"] == "fetched"


def test_explicit_kind_filter_wins_over_the_default(kernel: SqliteKernel, tmp_path: Path) -> None:
    """Naming .jpg is a decision, not a default, so it is still fetched."""
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {
                "filename": "fig1.jpg",
                "source_url": "s3://pmc-oa-opendata/PMC1.1/fig1.jpg",
                "license": "CC BY",
                "allowed_use": "open",
            }
        ],
        session_id="s1",
    )
    client, calls = _client(b"jpeg-bytes")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1", kinds=[".jpg"]
    )

    assert report.counts() == {"requested": 1, "fetched": 1}
    assert calls == ["https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/fig1.jpg"]


def test_parallel_fetch_gives_the_same_report(kernel: SqliteKernel, tmp_path: Path) -> None:
    """The number of downloads in flight does not change what is recorded."""
    paper_id = _paper(kernel)
    rows = [
        {
            "filename": f"f{index}.pdf",
            "source_url": f"s3://pmc-oa-opendata/PMC1.1/f{index}.pdf",
            "media_type": "application/pdf",
            "license": "CC BY",
            "allowed_use": "open",
        }
        for index in range(4)
    ]
    discover_supplements(kernel, paper_id, rows, session_id="s1")
    client, _ = _client(b"pdf-bytes")

    report = SupplementFetcher(kernel, FileArtifactStore(tmp_path / "a"), client).fetch(
        kernel.corpus().pending_supplements(), run_id="r1", workers=4
    )

    assert report.counts() == {"requested": 4, "fetched": 4}
    assert [item.filename for item in report.items] == [f"f{index}.pdf" for index in range(4)]
    assert all(row["status"] == "fetched" for row in supplements_of(kernel, paper_id))


def test_discovery_derives_allowed_use_and_ignores_the_caller(tmp_path: Path) -> None:
    """A caller cannot declare a closed file open."""
    with SqliteKernel(tmp_path / "cli.db") as kernel:
        paper_id = _paper(kernel)

        discover_supplements(
            kernel,
            paper_id,
            [
                {
                    "filename": "x.pdf",
                    "source_url": "https://example.org/x.pdf",
                    "license": "TDM",
                    "allowed_use": "open",
                }
            ],
            session_id="s1",
        )

        assert supplements_of(kernel, paper_id)[0]["allowed_use"] == "unknown"


def test_rediscovery_drops_a_file_the_source_no_longer_lists(kernel: SqliteKernel) -> None:
    """A promise that vanished from the metadata stops being a row."""
    paper_id = _paper(kernel)
    discover_supplements(
        kernel,
        paper_id,
        [
            {"filename": "a.pdf", "source_url": "https://e.org/a.pdf", "license": "CC BY"},
            {"filename": "b.pdf", "source_url": "https://e.org/b.pdf", "license": "CC BY"},
        ],
        session_id="s1",
    )

    discover_supplements(
        kernel,
        paper_id,
        [{"filename": "a.pdf", "source_url": "https://e.org/a.pdf", "license": "CC BY"}],
        session_id="s1",
    )

    assert [row["filename"] for row in supplements_of(kernel, paper_id)] == ["a.pdf"]
