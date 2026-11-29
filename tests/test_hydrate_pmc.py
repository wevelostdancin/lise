"""The hydration bridge's bucket route: a versioned row brings its supplements."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore
from lise.cli import main
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.hydrate import HydrationQuery, hydrate, plan_hydration
from lise.ingest.pipeline import Ingestor
from lise.ingest.pmc_s3 import PMC_OA_HOST, PmcOaImporter
from lise.kernel import SqliteKernel
from lise.pool import Pool, init_pool
from lise.pool_build import import_fulltext, import_works

NOW = datetime(2026, 1, 2, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "fixtures" / "jats_article.xml"
MEDIA = "s3://pmc-oa-opendata/PMC1.1/s1.pdf?md5=abc"


def _client(responder: Any) -> tuple[HttpClient, list[str]]:
    """A client whose transport answers from the test and records the URLs."""
    calls: list[str] = []

    def transport(request: Any) -> RawResponse:
        calls.append(request.url)
        return RawResponse(status=200, headers={}, body=responder(request), url=request.url)

    client = HttpClient(
        policies=[HostPolicy(PMC_OA_HOST, min_interval=0.0, retries=0)],
        transport=transport,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now=lambda: NOW,
    )
    return client, calls


def _metadata(**changes: Any) -> bytes:
    data: dict[str, Any] = {
        "pmcid": "PMC1",
        "version": 1,
        "pmid": 1,
        "doi": "10.1000/pmc1",
        "title": "A fixture article",
        "citation": "Journal. 2024 Mar;1(1):1-2.",
        "is_pmc_openaccess": True,
        "is_retracted": False,
        "license_code": "CC BY",
        "xml_url": "s3://pmc-oa-opendata/PMC1.1/PMC1.1.xml?md5=abc",
        "media_urls": [MEDIA],
    }
    data.update(changes)
    return json.dumps(data).encode("utf-8")


def _responder(request: Any) -> bytes:
    if "/metadata/" in request.url:
        return _metadata()
    return FIXTURE.read_bytes()


def _pool(tmp_path: Path, *, version: str = "PMC1.1") -> Path:
    """A catalogue that knows the article and the object version it lives at."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(
        pool_path,
        [
            {
                "openalex_id": "W1",
                "doi": "10.1000/pmc1",
                "pmcid": "PMC1",
                "title": "A fixture article",
                "year": 2024,
                "is_oa": True,
                "license": "cc-by",
            }
        ],
    )
    import_fulltext(pool_path, [{"pmcid": "PMC1", "pmc_version": version, "source": "pmc-oa"}])
    return pool_path


def test_hydrate_brings_the_body_and_its_supplements(kernel: SqliteKernel, tmp_path: Path) -> None:
    """The bridge now reads the version metadata, so supplements are discovered."""
    pool = Pool(_pool(tmp_path))
    client, calls = _client(_responder)
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    importer = PmcOaImporter(kernel, artifacts, client)
    planned = plan_hydration(pool, kernel.corpus(), HydrationQuery())

    report = hydrate(
        planned,
        ingestor=Ingestor(kernel, artifacts, client=client),
        session_id="s1",
        pmc=importer,
    )

    assert [item.status for item in report.candidates] == ["attached"]
    assert report.full_texts == 1
    paper_id = report.candidates[0].paper_id
    assert paper_id
    entity = kernel.corpus().get(paper_id)
    assert entity is not None and entity.payload["artifact_sha256"]
    assert [row["filename"] for row in kernel.corpus().supplements_of(paper_id)] == ["s1.pdf"]
    # The body came from the versioned object, not from an ARTICLE-efetch call.
    assert any("/metadata/PMC1.1.json" in url for url in calls)
    assert any("/PMC1.1/PMC1.1.xml" in url for url in calls)


def test_hydrating_the_same_row_again_asks_the_bucket_nothing(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A second run sees the paper in the corpus and keeps its supplements."""
    pool_path = _pool(tmp_path)
    pool = Pool(pool_path)
    client, calls = _client(_responder)
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    first = hydrate(
        plan_hydration(pool, kernel.corpus(), HydrationQuery()),
        ingestor=Ingestor(kernel, artifacts, client=client),
        session_id="s1",
        pmc=PmcOaImporter(kernel, artifacts, client),
    )
    paper_id = first.candidates[0].paper_id
    calls.clear()

    planned = plan_hydration(pool, kernel.corpus(), HydrationQuery())
    second = hydrate(
        planned,
        ingestor=Ingestor(kernel, artifacts, client=client),
        session_id="s1",
        pmc=PmcOaImporter(kernel, artifacts, client),
    )

    assert planned[0].status == "known"
    assert second.candidates[0].status == "known"
    assert calls == []
    assert len(kernel.corpus().supplements_of(paper_id)) == 1


def test_resume_heals_a_missing_artifact_when_the_store_returns(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A lost artifact is retryable; once it is back the row settles without work."""
    from lise.ingest.bookmark import KIND_HYDRATION, BookmarkQueue
    from lise.ingest.hydrate import _planned, resume_hydration
    from lise.models import Paper
    from lise.service import attach_paper

    artifacts = FileArtifactStore(tmp_path / "artifacts")
    attach_paper(
        kernel,
        Paper(title="A fixture article", authors=("A",), year=2024, doi="10.1000/pmc1"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text="The body the quotes were checked against.",
    )
    planned = plan_hydration(Pool(_pool(tmp_path)), None, HydrationQuery())
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        gone = FileArtifactStore(tmp_path / "empty")
        client, calls = _client(_responder)

        first = resume_hydration(
            sidecar,
            "r1",
            ingestor=Ingestor(kernel, gone, client=client),
            corpus=kernel.corpus(),
            artifacts=gone,
            pmc=PmcOaImporter(kernel, gone, client),
        )
        assert first.counts()["error"] == 1
        calls.clear()

        second = resume_hydration(
            sidecar,
            "r1",
            ingestor=Ingestor(kernel, artifacts, client=client),
            corpus=kernel.corpus(),
            artifacts=artifacts,
            pmc=PmcOaImporter(kernel, artifacts, client),
        )

        assert second.counts()["known"] == 1
        assert calls == []
    finally:
        sidecar.close()


def test_cli_hydrate_uses_the_bucket_and_records_supplements(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command a user runs gets the body and the supplements it names."""
    pool_path = _pool(tmp_path)
    db = tmp_path / "cli.db"
    client, _ = _client(_responder)
    monkeypatch.setattr("lise.cli._build_client", lambda args: client)

    code = main(
        [
            "hydrate",
            "--pool",
            str(pool_path),
            "--db",
            str(db),
            "--session",
            "s1",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"planned": 1, "attached": 1}
    with SqliteKernel(db) as kernel:
        paper_id = payload["candidates"][0]["paper_id"]
        assert kernel.corpus().resolve_paper({"pmcid": "PMC1"}) == paper_id
        assert [row["filename"] for row in kernel.corpus().supplements_of(paper_id)] == ["s1.pdf"]
