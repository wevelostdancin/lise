"""The hydration bridge: planning from the catalogue and fetching through ingest."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore
from lise.cli import main
from lise.ingest.bookmark import (
    BOOKMARK_SCHEMA_VERSION,
    KIND_HYDRATION,
    BookmarkQueue,
    bookmark_path,
)
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.hydrate import (
    HydrationCandidate,
    HydrationQuery,
    _planned,
    candidate_of,
    hydrate,
    plan_hydration,
    resume_hydration,
)
from lise.ingest.pipeline import IngestItem, Ingestor, IngestPolicy, IngestReport
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.pool import Pool, init_pool
from lise.pool_build import import_works, refresh_quartiles
from lise.service import attach_paper

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _work(**changes: Any) -> dict[str, Any]:
    """One catalogue row in the shape the builders accept."""
    base: dict[str, Any] = {
        "openalex_id": "W1",
        "doi": "10.1000/x",
        "pmcid": "PMC1",
        "title": "A work",
        "year": 2024,
        "issn_l": "1111-1111",
        "journal": "Journal A",
        "domain": "Life Sciences",
        "field": "Genetics",
        "subfield": "Molecular Biology",
        "topic": "Gene regulation",
        "is_oa": True,
        "license": "cc-by",
        "cited_by_count": 10,
    }
    base.update(changes)
    return base


def _journals(pool_path: Path, quartiles: dict[str, str]) -> None:
    """Write one journal row per ISSN with the quartile the test needs."""
    with sqlite3.connect(pool_path) as connection:
        for issn, quartile in quartiles.items():
            connection.execute(
                "INSERT INTO journals(issn_l, year, field, title, sjr, quartile) "
                "VALUES (?, 2024, '1000', ?, 1.0, ?)",
                (issn, issn, quartile),
            )
        connection.commit()


def _pool_with(tmp_path: Path, works: list[dict[str, Any]], quartiles: dict[str, str]) -> Path:
    """A catalogue holding the given works, with their journal quartiles."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    _journals(pool_path, quartiles)
    import_works(pool_path, works)
    refresh_quartiles(pool_path)
    return pool_path


def test_plan_orders_by_quartile_and_marks_known_and_retracted(
    tmp_path: Path, kernel: SqliteKernel
) -> None:
    """The plan follows the catalogue order and skips what is done or refused."""
    pool_path = _pool_with(
        tmp_path,
        [
            _work(openalex_id="W1", pmcid="PMC1", doi="10.1000/a", cited_by_count=5),
            _work(openalex_id="W2", pmcid="PMC2", doi="10.1000/b", cited_by_count=50),
            _work(
                openalex_id="W3",
                pmcid="PMC3",
                doi="10.1000/c",
                issn_l="2222-2222",
                cited_by_count=99,
            ),
            _work(
                openalex_id="W4",
                pmcid="PMC4",
                doi="10.1000/d",
                issn_l="3333-3333",
                is_retracted=True,
            ),
        ],
        {"1111-1111": "Q1", "2222-2222": "Q2", "3333-3333": "Q3"},
    )
    attach_paper(
        kernel,
        Paper(title="Known", authors=("A",), year=2024, pmcid="PMC3", doi="10.1000/c"),
        session_id="s1",
    )

    planned = plan_hydration(
        Pool(pool_path),
        kernel.corpus(),
        HydrationQuery(quartile=("Q1", "Q2", "Q3")),
    )

    assert [(item.openalex_id, item.status) for item in planned] == [
        ("W2", "pending"),
        ("W1", "pending"),
        ("W3", "known"),
        ("W4", "skipped_retracted"),
    ]
    assert planned[0].identifier == "pmcid:PMC2"
    assert planned[0].quartile == "Q1"
    assert planned[2].paper_id is not None
    assert planned[3].identifier == ""


def test_plan_carries_the_version_the_catalogue_recorded(tmp_path: Path) -> None:
    """A row whose body sits in the bucket names the object, not just the PMCID."""
    from lise.pool_build import import_fulltext

    pool_path = _pool_with(
        tmp_path,
        [
            _work(openalex_id="W1", pmcid="PMC1", doi="10.1000/a", cited_by_count=50),
            _work(openalex_id="W2", pmcid="PMC2", doi="10.1000/b", cited_by_count=5),
        ],
        {"1111-1111": "Q1"},
    )
    import_fulltext(
        pool_path,
        [
            {"pmcid": "PMC1", "pmc_version": "PMC1.10", "source": "pmc-oa"},
            {"pmcid": "PMC2", "pmc_version": "latest", "source": "pmc-oa"},
        ],
    )

    planned = plan_hydration(Pool(pool_path), None, HydrationQuery())

    assert [(item.openalex_id, item.pmc_version) for item in planned] == [
        ("W1", "PMC1.10"),
        ("W2", None),
    ]
    assert planned[0].as_dict()["pmc_version"] == "PMC1.10"


def test_plan_without_a_corpus_treats_every_row_as_unknown(tmp_path: Path) -> None:
    """A dry run over a corpus that does not exist yet opens no database."""
    pool_path = _pool_with(
        tmp_path,
        [_work(openalex_id="W1")],
        {"1111-1111": "Q1"},
    )

    planned = plan_hydration(Pool(pool_path), None, HydrationQuery())

    assert [item.status for item in planned] == ["pending"]


def test_plan_routes_a_row_with_only_an_openalex_id(tmp_path: Path) -> None:
    """A work without a DOI or a PMCID is still reachable by its OpenAlex id."""
    pool_path = _pool_with(
        tmp_path,
        [_work(openalex_id="W7", doi=None, pmcid=None)],
        {"1111-1111": "Q1"},
    )

    planned = plan_hydration(Pool(pool_path), None, HydrationQuery())

    assert planned[0].identifier == "openalex_id:W7"


class _FakeIngestor:
    """An ingest pipeline that answers from a fixed table, without a network."""

    def __init__(self, items: tuple[IngestItem, ...]) -> None:
        self.items = items
        self.requested: list[str] = []
        self.batches: list[list[str]] = []
        self.policies: list[IngestPolicy] = []
        self.run_ids: list[str | None] = []

    def ingest(
        self,
        identifiers: Any,
        *,
        session_id: str,
        topic_id: str | None = None,
        run_id: str | None = None,
        policy: IngestPolicy | None = None,
    ) -> IngestReport:
        self.requested.extend(identifiers)
        self.batches.append(list(identifiers))
        self.run_ids.append(run_id)
        if policy is not None:
            self.policies.append(policy)
        return IngestReport(
            run_id="run-1",
            requested=len(identifiers),
            items=self.items,
            full_texts=1,
        )


def test_hydrate_maps_pipeline_outcomes_onto_candidates() -> None:
    """Each candidate keeps the pipeline verdict; known rows are not re-requested."""
    planned = (
        HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),
        HydrationCandidate("W2", "B", 2024, identifier="pmcid:PMC2"),
        HydrationCandidate("W3", "C", 2024, identifier="pmcid:PMC3"),
        HydrationCandidate("W4", "D", 2024, status="known", paper_id="p-4"),
    )
    fake = _FakeIngestor(
        (
            IngestItem(source="pmcid", key="pmcid:PMC1", status="attached", paper_id="p-1"),
            IngestItem(source="pmcid", key="pmcid:PMC2", status="skipped", problem="licence"),
            IngestItem(source="pmcid", key="pmcid:PMC3", status="not_found"),
        )
    )

    report = hydrate(planned, ingestor=fake, session_id="s1")  # type: ignore[arg-type]

    assert fake.requested == ["pmcid:PMC1", "pmcid:PMC2", "pmcid:PMC3"]
    assert [item.status for item in report.candidates] == [
        "attached",
        "skipped",
        "not_found",
        "known",
    ]
    assert report.counts() == {
        "planned": 4,
        "attached": 1,
        "skipped": 1,
        "not_found": 1,
        "known": 1,
    }
    assert report.candidates[0].paper_id == "p-1"
    assert report.run_id == "run-1"
    assert report.full_texts == 1


def test_hydrate_makes_no_request_when_nothing_is_pending() -> None:
    """A plan of known and retracted rows is a no-op, not an empty run."""
    fake = _FakeIngestor(())
    planned = (HydrationCandidate("W1", "A", 2024, status="known"),)

    report = hydrate(planned, ingestor=fake, session_id="s1")  # type: ignore[arg-type]

    assert fake.requested == []
    assert report.run_id == ""
    assert report.counts() == {"planned": 1, "known": 1}


def _client() -> HttpClient:
    """A client whose transport never leaves the test."""
    return HttpClient(
        policies=[HostPolicy("api.example.org")],
        transport=lambda request: RawResponse(200, {}, b"", request.url),
        now=lambda: NOW,
    )


def _record(pmcid: str) -> SourceRecord:
    """One record a stub adapter answers with."""
    return SourceRecord(
        source="europepmc",
        source_id=pmcid,
        title="A paper",
        authors=("Doe J",),
        year=2024,
        pmcid=pmcid,
        license="cc-by",
    )


class _StubAdapter(SourceAdapter):
    """A source adapter over a fixed dictionary of records."""

    batch_size = 10
    supported_schemes = frozenset({"pmcid", "doi", "pmid", "openalex_id"})

    def __init__(self, name: str, records: dict[str, SourceRecord]) -> None:
        super().__init__(_client(), None)
        self.name = name
        self.records = records

    def _fetch_batch(self, ids: list[SourceId]) -> dict[str, SourceRecord]:
        return {sid.key: self.records[sid.key] for sid in ids if sid.key in self.records}


def test_hydrate_attaches_a_paper_through_the_pipeline(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """The bridge hands identifiers to the real pipeline and the corpus keeps them."""
    adapter = _StubAdapter("europepmc", {"pmcid:PMC9": _record("PMC9")})
    ingestor = Ingestor(
        kernel,
        FileArtifactStore(tmp_path / "artifacts"),
        client=_client(),
        adapters={"europepmc": adapter},
    )
    planned = (HydrationCandidate("W9", "A paper", 2024, pmcid="PMC9", identifier="pmcid:PMC9"),)

    report = hydrate(
        planned,
        ingestor=ingestor,
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    assert report.candidates[0].status == "attached"
    assert report.candidates[0].paper_id is not None
    assert kernel.corpus().resolve_paper({"pmcid": "PMC9"}) == report.candidates[0].paper_id


def test_cli_hydrate_dry_run_does_not_create_the_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A preview over a missing corpus prints the plan and writes nothing."""
    pool_path = _pool_with(tmp_path, [_work()], {"1111-1111": "Q1"})
    db = tmp_path / "cli.db"

    code = main(
        [
            "hydrate",
            "--pool",
            str(pool_path),
            "--db",
            str(db),
            "--session",
            "s1",
            "--dry-run",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"planned": 1, "pending": 1}
    assert payload["candidates"][0]["identifier"] == "pmcid:PMC1"
    assert not db.exists()


def test_cli_hydrate_dry_run_marks_a_known_paper(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plan reads the corpus when it exists and reports what is already there."""
    pool_path = _pool_with(tmp_path, [_work()], {"1111-1111": "Q1"})
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        attach_paper(
            kernel,
            Paper(title="A work", authors=("A",), year=2024, pmcid="PMC1"),
            session_id="s1",
        )

    code = main(
        [
            "hydrate",
            "--pool",
            str(pool_path),
            "--db",
            str(db),
            "--session",
            "s1",
            "--dry-run",
            "--json",
        ]
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {"planned": 1, "known": 1}


def test_queue_records_a_run_and_only_retries_open_items(tmp_path: Path) -> None:
    """The sidecar keeps the plan, the outcomes and what a retry would pick up."""

    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        planned = (
            HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),
            HydrationCandidate("W2", "B", 2024, identifier="pmcid:PMC2"),
            HydrationCandidate("W3", "C", 2024, status="skipped_retracted"),
        )
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        sidecar.record_many(
            "r1",
            [
                ("W1", "attached", "p-1", "", "run-a"),
                ("W2", "error", None, "timeout", "run-a"),
            ],
        )

        assert [item.payload["identifier"] for item in sidecar.retryable("r1")] == ["pmcid:PMC2"]
        assert sidecar.counts("r1") == {
            "planned": 3,
            "attached": 1,
            "error": 1,
            "skipped_retracted": 1,
        }
        assert sidecar.get_run("r1")["session_id"] == "s1"
        assert sidecar.get_run("nope") is None
    finally:
        sidecar.close()


def test_hydrate_with_a_queue_does_not_request_settled_items_again(tmp_path: Path) -> None:
    """A second run over the same id continues instead of refetching everything."""

    planned = (
        HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),
        HydrationCandidate("W2", "B", 2024, identifier="pmcid:PMC2"),
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        first = _FakeIngestor(
            (
                IngestItem(source="europepmc", key="pmcid:PMC1", status="attached", paper_id="p-1"),
                IngestItem(source="europepmc", key="pmcid:PMC2", status="error", problem="boom"),
            )
        )
        hydrate(
            planned,
            ingestor=first,  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
        )
        assert first.requested == ["pmcid:PMC1", "pmcid:PMC2"]

        second = _FakeIngestor(
            (IngestItem(source="europepmc", key="pmcid:PMC2", status="attached", paper_id="p-2"),)
        )
        report = hydrate(
            planned,
            ingestor=second,  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
        )

        assert second.requested == ["pmcid:PMC2"]
        assert report.counts() == {"planned": 2, "attached": 2}
        assert report.run_id == "r1"
    finally:
        sidecar.close()


def test_hydrate_flushes_the_queue_per_chunk(tmp_path: Path) -> None:
    """A killed process loses one batch, not the whole run."""

    planned = tuple(
        HydrationCandidate(f"W{i}", "A", 2024, identifier=f"pmcid:PMC{i}") for i in range(5)
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        fake = _FakeIngestor(())
        hydrate(
            planned,
            ingestor=fake,  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
            chunk=2,
        )
        # Three batches of at most two: 2, 2, 1.
        assert [len(batch) for batch in fake.batches] == [2, 2, 1]
        assert sidecar.counts("r1")["planned"] == 5
    finally:
        sidecar.close()


def test_a_terminal_reason_survives_the_bookmark(tmp_path: Path) -> None:
    """The bookmark keeps why a row settled: a 404 is not a generic "skipped"."""
    planned = (
        HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),
        # The plan marks a row with no identifier as no_route, not as pending.
        HydrationCandidate("W2", "B", 2024, status="no_route"),
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        fake = _FakeIngestor(
            (IngestItem(source="europepmc", key="pmcid:PMC1", status="not_found"),)
        )
        report = hydrate(
            planned,
            ingestor=fake,  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
        )
        assert report.counts() == {"planned": 2, "not_found": 1, "no_route": 1}
    finally:
        sidecar.close()


def test_resume_settles_work_the_corpus_already_holds(kernel: SqliteKernel, tmp_path: Path) -> None:
    """A crash after attaching but before recording is repaired by the corpus."""

    artifacts = FileArtifactStore(tmp_path / "artifacts")
    attach_paper(
        kernel,
        Paper(title="Already", authors=("A",), year=2024, pmcid="PMC1"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text="The full text of a paper that was already hydrated.",
    )
    planned = (HydrationCandidate("W1", "Already", 2024, pmcid="PMC1", identifier="pmcid:PMC1"),)
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        fake = _FakeIngestor(())

        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=fake,  # type: ignore[arg-type]
            corpus=kernel.corpus(),
        )

        assert fake.requested == []
        assert report.counts() == {"planned": 1, "known": 1}
    finally:
        sidecar.close()


def test_resume_retries_a_paper_that_has_no_text(kernel: SqliteKernel, tmp_path: Path) -> None:
    """A paper without an artifact is asked for again, with enrichment allowed."""

    attach_paper(
        kernel,
        Paper(title="Bare", authors=("A",), year=2024, pmcid="PMC2"),
        session_id="s1",
    )
    planned = (HydrationCandidate("W2", "Bare", 2024, pmcid="PMC2", identifier="pmcid:PMC2"),)
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        sidecar.record_many("r1", [("W2", "known", "p-2", "", "run-a")])
        fake = _FakeIngestor(
            (IngestItem(source="europepmc", key="pmcid:PMC2", status="attached", paper_id="p-2"),)
        )

        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=fake,  # type: ignore[arg-type]
            corpus=kernel.corpus(),
        )

        assert fake.requested == ["pmcid:PMC2"]
        assert fake.policies[-1].enrich_known is True
        assert report.counts() == {"planned": 1, "attached": 1}
    finally:
        sidecar.close()


def test_resume_of_an_unknown_run_is_refused(kernel: SqliteKernel, tmp_path: Path) -> None:
    """Resuming a run the sidecar never recorded is an error, not an empty run."""

    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        with pytest.raises(ValueError, match="unknown hydration run"):
            resume_hydration(
                sidecar,
                "missing",
                ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
                corpus=kernel.corpus(),
            )
    finally:
        sidecar.close()


def test_two_catalogue_rows_with_one_identifier_are_requested_once() -> None:
    """A DOI shared by two rows is fetched once and recorded for both."""
    planned = (
        HydrationCandidate("W1", "A", 2024, doi="10.1/x", identifier="doi:10.1/x"),
        HydrationCandidate("W2", "B", 2024, doi="10.1/x", identifier="doi:10.1/x"),
    )
    fake = _FakeIngestor(
        (IngestItem(source="openalex", key="doi:10.1/x", status="attached", paper_id="p-1"),)
    )

    report = hydrate(planned, ingestor=fake, session_id="s1")  # type: ignore[arg-type]

    assert fake.requested == ["doi:10.1/x"]
    assert [item.status for item in report.candidates] == ["attached", "attached"]
    assert [item.paper_id for item in report.candidates] == ["p-1", "p-1"]


def test_resume_does_not_refetch_a_paper_known_under_another_identifier(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A paper the corpus holds by DOI is settled, not duplicated by its PMCID."""

    artifacts = FileArtifactStore(tmp_path / "artifacts")
    attach_paper(
        kernel,
        Paper(title="Known by doi", authors=("A",), year=2024, doi="10.1234/x"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text="The text the quotes were checked against.",
    )
    planned = (
        HydrationCandidate(
            "W1",
            "Known by doi",
            2024,
            doi="10.1234/x",
            pmcid="PMC1",
            identifier="pmcid:PMC1",
            identifiers={"doi": "10.1234/x", "pmcid": "PMC1"},
        ),
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        fake = _FakeIngestor(())

        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=fake,  # type: ignore[arg-type]
            corpus=kernel.corpus(),
        )

        assert fake.requested == []
        assert report.counts() == {"planned": 1, "known": 1}
    finally:
        sidecar.close()


def test_resume_revisits_an_enriched_paper_that_lost_its_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A settled status does not hide a paper whose artifact is gone."""

    attach_paper(
        kernel,
        Paper(title="Enriched", authors=("A",), year=2024, pmcid="PMC3"),
        session_id="s1",
    )
    planned = (HydrationCandidate("W3", "Enriched", 2024, pmcid="PMC3", identifier="pmcid:PMC3"),)
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        sidecar.record_many("r1", [("W3", "enriched", "p-3", "", "run-a")])
        fake = _FakeIngestor(
            (IngestItem(source="europepmc", key="pmcid:PMC3", status="attached", paper_id="p-3"),)
        )

        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=fake,  # type: ignore[arg-type]
            corpus=kernel.corpus(),
        )

        assert fake.requested == ["pmcid:PMC3"]
        assert report.counts()["attached"] == 1
    finally:
        sidecar.close()


def test_cli_resume_dry_run_makes_no_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--resume --dry-run prints what a resume would look at and stops there."""

    _pool_with(tmp_path, [_work()], {"1111-1111": "Q1"})
    db = tmp_path / "cli.db"
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1",
            kind=KIND_HYDRATION,
            session_id="s1",
            topic_id=None,
            planned=_planned(
                (HydrationCandidate("W1", "A", 2024, pmcid="PMC1", identifier="pmcid:PMC1"),)
            ),
        )
    finally:
        sidecar.close()
    with SqliteKernel(db):
        pass

    code = main(
        [
            "hydrate",
            "--db",
            str(db),
            "--resume",
            "r1",
            "--queue",
            str(tmp_path / "run.db"),
            "--dry-run",
            "--json",
        ]
    )

    assert code == 0
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["counts"] == {"planned": 1, "pending": 1}
    assert "resume with" not in out


def test_cli_unknown_resume_run_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Resuming a run the sidecar never saw fails with a message, not a crash."""
    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    sidecar = tmp_path / "run.db"

    code = main(
        ["hydrate", "--db", str(db), "--resume", "nope", "--queue", str(sidecar), "--dry-run"]
    )

    assert code == 1
    assert "unknown hydration run" in capsys.readouterr().err


def test_cli_refuses_a_broken_chunk(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A batch of zero candidates is a mistake, not a silent rewrite to one."""
    pool_path = _pool_with(tmp_path, [_work()], {"1111-1111": "Q1"})
    db = tmp_path / "cli.db"

    code = main(
        [
            "hydrate",
            "--pool",
            str(pool_path),
            "--db",
            str(db),
            "--session",
            "s1",
            "--chunk",
            "0",
        ]
    )

    assert code == 2
    assert "--chunk" in capsys.readouterr().err


def test_cli_reports_an_unusable_sidecar_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unwritable sidecar is a hydrate error with a message, not a traceback."""
    pool_path = _pool_with(tmp_path, [_work()], {"1111-1111": "Q1"})
    db = tmp_path / "cli.db"

    code = main(
        [
            "hydrate",
            "--pool",
            str(pool_path),
            "--db",
            str(db),
            "--session",
            "s1",
            "--queue",
            str(tmp_path / "missing-dir" / "run.db"),
        ]
    )

    assert code == 1
    assert "hydrate:" in capsys.readouterr().err


def test_plan_stores_the_known_paper_id_in_the_sidecar(tmp_path: Path) -> None:
    """A row the corpus already holds reports its paper id without a request."""

    planned = (HydrationCandidate("W1", "A", 2024, status="known", paper_id="p-1"),)
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        assert candidate_of(sidecar.items("r1")[0]).paper_id == "p-1"
    finally:
        sidecar.close()


def _write_v1_sidecar(path: Path, *, version: int = 1) -> None:
    """A bookmark written before the version column existed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL, session_id TEXT NOT NULL, topic_id TEXT
            );
            CREATE TABLE items (
                run_id TEXT NOT NULL, openalex_id TEXT NOT NULL,
                identifier TEXT NOT NULL DEFAULT '',
                identifiers TEXT NOT NULL DEFAULT '{}',
                title TEXT NOT NULL DEFAULT '', year INTEGER NOT NULL DEFAULT 0,
                quartile TEXT, status TEXT NOT NULL, paper_id TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                corpus_run_id TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (run_id, openalex_id)
            );
            """
        )
        connection.execute(
            "INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(version),)
        )
        connection.execute("INSERT INTO runs VALUES ('r1', 'now', 'now', 's1', NULL)")
        connection.execute(
            "INSERT INTO items(run_id, openalex_id, identifier, status, updated_at)"
            " VALUES ('r1', 'W1', 'pmcid:PMC1', 'pending', 'now')"
        )


def test_sidecar_migrates_a_run_recorded_before_versions(tmp_path: Path) -> None:
    """An old bookmark keeps its rows; the new column arrives empty, not invented."""

    path = tmp_path / "run.db"
    _write_v1_sidecar(path)

    sidecar = BookmarkQueue(path)
    try:
        assert [item.payload["identifier"] for item in sidecar.retryable("r1")] == ["pmcid:PMC1"]
        assert sidecar.retryable("r1")[0].payload["pmc_version"] is None
        with sqlite3.connect(path) as connection:
            stored = connection.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        assert int(stored) == BOOKMARK_SCHEMA_VERSION
    finally:
        sidecar.close()


def test_sidecar_refuses_a_schema_this_build_cannot_read(tmp_path: Path) -> None:
    """Silently rewriting a newer bookmark would lose what it recorded."""

    path = tmp_path / "run.db"
    _write_v1_sidecar(path, version=99)

    with pytest.raises(ValueError, match="schema 99"):
        BookmarkQueue(path)


def test_sidecar_keeps_the_version_a_run_was_planned_with(tmp_path: Path) -> None:
    """A resumed run must still know which bucket object to ask for."""

    path = tmp_path / "run.db"
    sidecar = BookmarkQueue(path)
    try:
        planned = (HydrationCandidate("W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2"),)
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        item = sidecar.retryable("r1")[0]
        assert item.payload["pmc_version"] == "PMC1.2"
    finally:
        sidecar.close()


def test_a_recorded_run_keeps_the_identifiers_it_was_planned_with(tmp_path: Path) -> None:
    """The sidecar stores every identifier; the report must not drop them."""

    planned = (
        HydrationCandidate(
            "W1",
            "A",
            2024,
            doi="10.1/x",
            pmid="9",
            pmcid="PMC1",
            identifier="pmcid:PMC1",
            identifiers={"doi": "10.1/x", "pmid": "9", "pmcid": "PMC1"},
        ),
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        fake = _FakeIngestor(
            (IngestItem(source="europepmc", key="pmcid:PMC1", status="attached", paper_id="p-1"),)
        )
        report = hydrate(
            planned,
            ingestor=fake,  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
        )

        candidate = report.candidates[0]
        assert (candidate.doi, candidate.pmid, candidate.pmcid) == ("10.1/x", "9", "PMC1")
    finally:
        sidecar.close()


def test_hydrate_sends_one_request_per_identifier(tmp_path: Path) -> None:
    """Two rows sharing a DOI ask the source once, even through a sidecar."""

    planned = (
        HydrationCandidate("W1", "A", 2024, doi="10.1/x", identifier="doi:10.1/x"),
        HydrationCandidate("W2", "B", 2024, doi="10.1/x", identifier="doi:10.1/x"),
    )
    fake = _FakeIngestor(
        (IngestItem(source="openalex", key="doi:10.1/x", status="attached", paper_id="p-1"),)
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        report = hydrate(
            planned,
            ingestor=fake,  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
        )
        assert fake.batches == [["doi:10.1/x"]]
        assert report.counts() == {"planned": 2, "attached": 2}
        assert sidecar.counts("r1")["attached"] == 2
    finally:
        sidecar.close()


class _FakePmc:
    """The bucket door, answering from a fixed table of versions."""

    def __init__(self, items: dict[str, Any]) -> None:
        self.items = items
        self.batches: list[list[str]] = []
        self.topics: list[str | None] = []
        self.runs: list[str] = []

    def import_batch(
        self,
        versions: Any,
        *,
        session_id: str,
        run_id: str,
        topic_id: str | None = None,
        workers: int = 1,
    ) -> tuple[str, list[Any]]:
        self.batches.append(list(versions))
        self.topics.append(topic_id)
        self.runs.append(run_id)
        return "corpus-1", [self.items[version] for version in versions if version in self.items]


def _pmc_item(version: str, status: str, paper_id: str = "", problem: str = "") -> Any:
    from lise.ingest.pmc_s3 import PmcImportItem

    return PmcImportItem(
        version=version,
        status=status,
        paper_id=paper_id,
        problem=problem,
        full_text=status == "attached",
    )


def test_hydrate_asks_the_bucket_for_a_versioned_row() -> None:
    """A row the catalogue versioned skips the API door and its supplements arrive."""
    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2", identifier="pmcid:PMC1"
        ),
        HydrationCandidate("W2", "B", 2024, doi="10.1/x", identifier="doi:10.1/x"),
    )
    fake_ingest = _FakeIngestor(
        (IngestItem(source="openalex", key="doi:10.1/x", status="attached", paper_id="p-2"),)
    )
    fake_pmc = _FakePmc({"PMC1.2": _pmc_item("PMC1.2", "attached", paper_id="p-1")})

    report = hydrate(planned, ingestor=fake_ingest, session_id="s1", pmc=fake_pmc)  # type: ignore[arg-type]

    assert fake_ingest.requested == ["doi:10.1/x"]
    assert fake_pmc.batches == [["PMC1.2"]]
    assert [item.status for item in report.candidates] == ["attached", "attached"]
    assert [item.paper_id for item in report.candidates] == ["p-1", "p-2"]
    assert report.full_texts == 2


def test_hydrate_without_a_bucket_door_keeps_the_api_route() -> None:
    """A library caller that passes no importer keeps the old behaviour."""
    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2", identifier="pmcid:PMC1"
        ),
    )
    fake = _FakeIngestor(
        (IngestItem(source="europepmc", key="pmcid:PMC1", status="attached", paper_id="p-1"),)
    )

    report = hydrate(planned, ingestor=fake, session_id="s1")  # type: ignore[arg-type]

    assert fake.requested == ["pmcid:PMC1"]
    assert report.candidates[0].status == "attached"


def test_hydrate_without_full_text_keeps_the_api_route() -> None:
    """No body was asked for, so the bucket has nothing to add."""
    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2", identifier="pmcid:PMC1"
        ),
    )
    fake = _FakeIngestor(
        (IngestItem(source="europepmc", key="pmcid:PMC1", status="attached", paper_id="p-1"),)
    )
    fake_pmc = _FakePmc({"PMC1.2": _pmc_item("PMC1.2", "attached", paper_id="p-9")})

    report = hydrate(
        planned,
        ingestor=fake,  # type: ignore[arg-type]
        session_id="s1",
        policy=IngestPolicy(full_text=False),
        pmc=fake_pmc,
    )

    assert fake.requested == ["pmcid:PMC1"]
    assert fake_pmc.batches == []
    assert report.candidates[0].paper_id == "p-1"


def test_hydrate_maps_bucket_refusals_onto_pipeline_statuses() -> None:
    """A licence, a retraction and a broken body stay distinguishable by reason."""
    planned = tuple(
        HydrationCandidate(
            f"W{index}",
            "A",
            2024,
            pmcid=f"PMC{index}",
            pmc_version=f"PMC{index}.1",
            identifier=f"pmcid:PMC{index}",
        )
        for index in range(1, 5)
    )
    fake_pmc = _FakePmc(
        {
            "PMC1.1": _pmc_item("PMC1.1", "skipped_retracted"),
            "PMC2.1": _pmc_item("PMC2.1", "skipped_license", problem="licence CC BY-NC"),
            "PMC3.1": _pmc_item("PMC3.1", "skipped_incomplete", problem="no authors"),
            "PMC4.1": _pmc_item("PMC4.1", "not_found"),
        }
    )

    report = hydrate(
        planned,
        ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
        session_id="s1",
        pmc=fake_pmc,
    )

    assert [item.status for item in report.candidates] == [
        "skipped",
        "skipped",
        "skipped",
        "not_found",
    ]
    assert report.counts()["skipped"] == 3


def test_hydrate_keeps_a_bucket_error_retryable(tmp_path: Path) -> None:
    """A lost artifact is local state, so a resume must pick the row up again."""

    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.1", identifier="pmcid:PMC1"
        ),
    )
    fake_pmc = _FakePmc(
        {"PMC1.1": _pmc_item("PMC1.1", "error", paper_id="p-1", problem="store lost it")}
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        report = hydrate(
            planned,
            ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
            session_id="s1",
            queue=sidecar,
            run_id="r1",
            pmc=fake_pmc,
        )

        assert report.counts() == {"planned": 1, "error": 1}
        assert [item.work_key for item in sidecar.retryable("r1")] == ["W1"]
        assert sidecar.items("r1")[0].last_error == "store lost it"
    finally:
        sidecar.close()


def test_hydrate_keeps_the_hydration_run_out_of_the_api_manifest() -> None:
    """Two doors, two manifests: the corpus run id must stay the pipeline's."""
    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2", identifier="pmcid:PMC1"
        ),
        HydrationCandidate("W2", "B", 2024, doi="10.1/x", identifier="doi:10.1/x"),
    )
    fake_ingest = _FakeIngestor(
        (IngestItem(source="openalex", key="doi:10.1/x", status="attached", paper_id="p-2"),)
    )
    fake_pmc = _FakePmc({"PMC1.2": _pmc_item("PMC1.2", "attached", paper_id="p-1")})

    report = hydrate(
        planned,
        ingestor=fake_ingest,  # type: ignore[arg-type]
        session_id="s1",
        run_id="R",
        pmc=fake_pmc,
    )

    # A run id is not a corpus manifest id: add_run keeps the first payload for
    # an id, so passing the hydration id to the pipeline would freeze it.
    assert fake_ingest.run_ids == [None]
    assert fake_pmc.runs == ["R"]
    assert report.run_id == "R"


def test_hydrate_asks_once_for_two_rows_sharing_a_version() -> None:
    """Two catalogue rows can name one article; the bucket is asked once."""
    planned = (
        HydrationCandidate("W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.1"),
        HydrationCandidate("W2", "B", 2024, pmcid="PMC1", pmc_version="PMC1.1"),
    )
    fake_pmc = _FakePmc({"PMC1.1": _pmc_item("PMC1.1", "attached", paper_id="p-1")})

    report = hydrate(
        planned,
        ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
        session_id="s1",
        chunk=1,
        pmc=fake_pmc,
    )

    assert fake_pmc.batches == [["PMC1.1"]]
    assert [item.paper_id for item in report.candidates] == ["p-1", "p-1"]


def test_hydrate_records_the_bucket_outcome_in_the_sidecar(tmp_path: Path) -> None:
    """A recorded run keeps the version, the corpus run and the mapped status."""

    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2", identifier="pmcid:PMC1"
        ),
        HydrationCandidate(
            "W2", "B", 2024, pmcid="PMC2", pmc_version="PMC2.1", identifier="pmcid:PMC2"
        ),
    )
    fake_pmc = _FakePmc(
        {
            "PMC1.2": _pmc_item("PMC1.2", "attached", paper_id="p-1"),
            "PMC2.1": _pmc_item("PMC2.1", "skipped_license", problem="no"),
        }
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        report = hydrate(
            planned,
            ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
            session_id="s1",
            topic_id="topic-1",
            queue=sidecar,
            run_id="r1",
            pmc=fake_pmc,
        )

        assert report.counts() == {"planned": 2, "attached": 1, "skipped": 1}
        assert fake_pmc.topics == ["topic-1"]
        rows = {item.work_key: item for item in sidecar.items("r1")}
        assert rows["W1"].status == "attached"
        assert rows["W1"].corpus_run_id == "corpus-1"
        assert rows["W1"].payload["pmc_version"] == "PMC1.2"
        assert rows["W2"].status == "skipped"
        assert rows["W2"].last_error == "no"
        assert sidecar.retryable("r1") == []
    finally:
        sidecar.close()


def test_resume_ignores_a_version_that_names_no_object(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A bookmark can be hand-edited; "latest" is not a bucket object."""

    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="latest", identifier="pmcid:PMC1"
        ),
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        fake_pmc = _FakePmc({"latest": _pmc_item("latest", "attached", paper_id="p-9")})
        fake_ingest = _FakeIngestor(
            (IngestItem(source="europepmc", key="pmcid:PMC1", status="attached", paper_id="p-1"),)
        )

        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=fake_ingest,  # type: ignore[arg-type]
            corpus=kernel.corpus(),
            pmc=fake_pmc,
        )

        assert fake_pmc.batches == []
        assert fake_ingest.requested == ["pmcid:PMC1"]
        assert report.candidates[0].paper_id == "p-1"
    finally:
        sidecar.close()


def test_resume_sends_a_recorded_version_back_to_the_bucket(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """The sidecar's version survives a restart, so the retry keeps its door."""

    planned = (
        HydrationCandidate(
            "W1", "A", 2024, pmcid="PMC1", pmc_version="PMC1.2", identifier="pmcid:PMC1"
        ),
    )
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=_planned(planned)
        )
        fake_pmc = _FakePmc({"PMC1.2": _pmc_item("PMC1.2", "attached", paper_id="p-1")})
        fake_ingest = _FakeIngestor(())

        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=fake_ingest,  # type: ignore[arg-type]
            corpus=kernel.corpus(),
            pmc=fake_pmc,
        )

        assert fake_ingest.requested == []
        assert fake_pmc.batches == [["PMC1.2"]]
        assert fake_pmc.runs == ["r1"]
        assert report.counts() == {"planned": 1, "attached": 1}
    finally:
        sidecar.close()


def test_hydrate_leaves_an_unreported_candidate_pending() -> None:
    """A pipeline that reports nothing for an identifier is not a failure."""
    planned = (HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),)
    fake = _FakeIngestor(())

    report = hydrate(planned, ingestor=fake, session_id="s1")  # type: ignore[arg-type]

    assert report.counts() == {"planned": 1, "pending": 1}


def test_cli_resume_honours_the_unknown_license_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed hydrate run rebuilds its gates with the caller's flag."""

    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    sidecar = BookmarkQueue(tmp_path / "run.db")
    sidecar.create_run("r1", kind=KIND_HYDRATION, session_id="s1", topic_id=None, planned=())
    sidecar.close()

    captured: dict[str, Any] = {}

    def fake_resume(queue: Any, run_id: str, **kwargs: Any) -> Any:
        from lise.ingest.hydrate import HydrationReport

        captured["policy"] = kwargs["policy"]
        captured["ingestor"] = kwargs["ingestor"]
        captured["pmc"] = kwargs["pmc"]
        return HydrationReport(run_id=run_id, candidates=())

    monkeypatch.setattr("lise.ingest.hydrate.resume_hydration", fake_resume)
    monkeypatch.setattr("lise.cli._build_client", lambda args: None)

    code = main(
        [
            "hydrate",
            "--db",
            str(db),
            "--resume",
            "r1",
            "--queue",
            str(tmp_path / "run.db"),
            "--allow-unknown-license",
            "--json",
        ]
    )

    assert code == 0
    assert captured["policy"].allow_unknown_license is True
    assert captured["ingestor"]._resolver._policy.allow_unknown is True
    assert captured["pmc"]._policy.allow_unknown is True


# --- the bookmark records the licence policy (schema v3) -------------------

_V2_RUNS = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE runs (run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,"
    " updated_at TEXT NOT NULL, session_id TEXT NOT NULL, topic_id TEXT)",
    "CREATE TABLE items (run_id TEXT NOT NULL, openalex_id TEXT NOT NULL,"
    " identifier TEXT NOT NULL DEFAULT '', identifiers TEXT NOT NULL DEFAULT '{}',"
    " title TEXT NOT NULL DEFAULT '', year INTEGER NOT NULL DEFAULT 0, quartile TEXT,"
    " pmc_version TEXT, status TEXT NOT NULL, paper_id TEXT,"
    " attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',"
    " corpus_run_id TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,"
    " PRIMARY KEY (run_id, openalex_id))",
)


def _v2_bookmark(path: Path) -> None:
    """A sidecar as the previous build wrote it: no policy, no pmc_version."""
    with sqlite3.connect(path) as connection:
        for statement in _V2_RUNS:
            connection.execute(statement)
        connection.execute("INSERT INTO meta(key, value) VALUES ('schema_version', '2')")
        connection.execute(
            "INSERT INTO runs(run_id, created_at, updated_at, session_id, topic_id)"
            " VALUES ('r1', '2026-01-01', '2026-01-01', 's1', NULL)"
        )
        connection.execute(
            "INSERT INTO items(run_id, openalex_id, identifier, status, updated_at)"
            " VALUES ('r1', 'W1', 'pmcid:PMC1', 'pending', '2026-01-01')"
        )
        connection.commit()


def test_a_v2_bookmark_migrates_to_v4_and_keeps_its_rows(tmp_path: Path) -> None:
    """An old sidecar is migrated in place: rows stay, the policy is simply empty."""

    path = tmp_path / "run.db"
    _v2_bookmark(path)

    sidecar = BookmarkQueue(path)
    try:
        header = sidecar.get_run("r1")
        assert header is not None
        assert header["options"] == {}
        assert [item.work_key for item in sidecar.items("r1")] == ["W1"]
        assert sidecar.items("r1")[0].payload["identifier"] == "pmcid:PMC1"
        with sqlite3.connect(path) as connection:
            stored = connection.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()[0]
        assert int(stored) == BOOKMARK_SCHEMA_VERSION == 4
    finally:
        sidecar.close()


def test_a_run_records_the_policy_it_was_planned_under(tmp_path: Path) -> None:
    """The bookmark keeps the first policy; a repeated create_run cannot rewrite it."""

    planned = (HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),)
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1",
            kind=KIND_HYDRATION,
            session_id="s1",
            topic_id=None,
            planned=_planned(planned),
            options={"allow_unknown_license": False, "full_text": True},
        )
        with pytest.raises(ValueError, match="another session, source or policy"):
            sidecar.create_run(
                "r1",
                kind=KIND_HYDRATION,
                session_id="s1",
                topic_id=None,
                planned=_planned(planned),
                options={"allow_unknown_license": True, "full_text": False},
            )

        header = sidecar.get_run("r1")
        assert header is not None
        assert header["options"] == {"allow_unknown_license": False, "full_text": True}
    finally:
        sidecar.close()


def test_resume_refuses_a_changed_licence_policy(kernel: SqliteKernel, tmp_path: Path) -> None:
    """A resume must not widen or narrow the gate the run was planned under."""

    planned = (HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),)
    sidecar = BookmarkQueue(tmp_path / "run.db")
    try:
        sidecar.create_run(
            "r1",
            kind=KIND_HYDRATION,
            session_id="s1",
            topic_id=None,
            planned=_planned(planned),
            options={
                "allow_non_commercial": False,
                "allow_unknown_license": False,
                "full_text": True,
            },
        )

        with pytest.raises(ValueError, match="planned with a different policy"):
            resume_hydration(
                sidecar,
                "r1",
                ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
                corpus=kernel.corpus(),
                policy=IngestPolicy(allow_unknown_license=True),
            )

        # The recorded policy still resumes, and an unrecorded one is not a bar.
        report = resume_hydration(
            sidecar,
            "r1",
            ingestor=_FakeIngestor(()),  # type: ignore[arg-type]
            corpus=kernel.corpus(),
        )
        assert report.counts()["planned"] == 1
    finally:
        sidecar.close()


def test_cli_resume_refuses_a_changed_licence_policy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The refused resume is a usage error: exit 2, the reason on stderr."""

    db = tmp_path / "cli.db"
    with SqliteKernel(db):
        pass
    planned = (HydrationCandidate("W1", "A", 2024, identifier="pmcid:PMC1"),)
    sidecar = BookmarkQueue(bookmark_path(db))
    try:
        sidecar.create_run(
            "r1",
            kind=KIND_HYDRATION,
            session_id="s1",
            topic_id=None,
            planned=_planned(planned),
            options={
                "allow_non_commercial": False,
                "allow_unknown_license": False,
                "full_text": True,
            },
        )
    finally:
        sidecar.close()

    code = main(["hydrate", "--db", str(db), "--resume", "r1", "--allow-unknown-license"])

    assert code == 2
    err = capsys.readouterr().err
    assert "planned with a different policy" in err
    assert "allow_unknown_license" in err
