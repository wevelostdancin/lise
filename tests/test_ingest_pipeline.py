"""The ingest pipeline: routing, licence gate, full text, retractions, report."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore
from lise.ingest.errors import HttpError, SourceError
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.pipeline import Ingestor, IngestPolicy, ParsedFullText
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.sources.base import FullTextPayload, SourceAdapter
from lise.kernel import SqliteKernel
from lise.store import SqliteCorpusStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def make_client() -> HttpClient:
    return HttpClient(
        policies=[HostPolicy("api.example.org")],
        transport=lambda request: RawResponse(200, {}, b"", request.url),
        now=lambda: NOW,
    )


class StubAdapter(SourceAdapter):
    name = "stub"
    batch_size = 10

    def __init__(
        self,
        name: str,
        records: dict[str, SourceRecord],
        *,
        full_text: bytes | None = None,
        failures: set[str] | None = None,
    ) -> None:
        super().__init__(make_client(), None)
        self.name = name
        self.records = records
        self.full_text = full_text
        self.failures = failures or set()
        self.fetch_calls: list[list[str]] = []

    def _fetch_batch(self, ids: list[SourceId]) -> dict[str, SourceRecord]:
        self.fetch_calls.append([sid.key for sid in ids])
        if any(sid.key in self.failures for sid in ids):
            raise HttpError(503, "https://api.example.org/batch", attempts=2)
        return {sid.key: self.records[sid.key] for sid in ids if sid.key in self.records}

    def fetch_full_text(self, record: SourceRecord, *, now: Any = None) -> FullTextPayload | None:
        if self.full_text is None:
            return None
        return FullTextPayload(
            kind="jats",
            raw=self.full_text,
            url="https://api.example.org/full",
            sha256="f" * 64,
        )


def record(**overrides: Any) -> SourceRecord:
    values: dict[str, Any] = {
        "source": "openalex",
        "source_id": "W1",
        "title": "A paper",
        "authors": ("Doe J",),
        "year": 2024,
        "doi": "10.1000/x",
        "openalex_id": "W1",
        "license": "cc-by",
    }
    values.update(overrides)
    return SourceRecord(**values)


def fake_parser(raw: bytes) -> ParsedFullText:
    return ParsedFullText(
        text="Canonical full text.",
        offset_map={
            "schema": "lise.fulltext/1",
            "raw_sha256": "f" * 64,
            "text_sha256": "e" * 64,
            "chars": 20,
            "runs": [],
            "blocks": [],
        },
    )


def build(
    kernel: SqliteKernel,
    tmp_path: Path,
    adapters: dict[str, SourceAdapter],
    *,
    parser: Any = fake_parser,
) -> tuple[Ingestor, FileArtifactStore]:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    ingestor = Ingestor(
        kernel,
        artifacts,
        client=make_client(),
        adapters=adapters,
        full_text_parser=parser,
    )
    return ingestor, artifacts


class StubResolver:
    def __init__(self, payload: FullTextPayload | None) -> None:
        self.payload = payload
        self.calls: list[SourceRecord] = []

    def resolve(self, record: SourceRecord) -> FullTextPayload | None:
        self.calls.append(record)
        return self.payload


def test_resolver_attaches_full_text_when_the_adapter_has_none(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    payload = FullTextPayload(
        kind="jats", raw=b"<article/>", url="https://api.example.org/full", sha256="f" * 64
    )
    resolver = StubResolver(payload)
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    ingestor = Ingestor(
        kernel,
        artifacts,
        client=make_client(),
        adapters={"openalex": adapter},
        full_text_parser=fake_parser,
        full_text_resolver=resolver,
    )

    report = ingestor.ingest(["doi:10.1000/x"], session_id="s1")

    assert report.full_texts == 1
    assert [item.doi for item in resolver.calls] == ["10.1000/x"]


def test_resolver_is_not_asked_when_the_adapter_already_has_the_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()}, full_text=b"<article/>")
    resolver = StubResolver(FullTextPayload(kind="jats", raw=b"<other/>", url="u", sha256="a" * 64))
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    ingestor = Ingestor(
        kernel,
        artifacts,
        client=make_client(),
        adapters={"openalex": adapter},
        full_text_parser=fake_parser,
        full_text_resolver=resolver,
    )

    report = ingestor.ingest(["doi:10.1000/x"], session_id="s1")

    assert report.full_texts == 1
    assert resolver.calls == []


def test_ingest_attaches_a_paper_from_a_source(kernel: SqliteKernel, tmp_path: Path) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    assert report.requested == 1
    item = report.items[0]
    assert item.status == "attached"
    assert item.paper_id is not None
    payload = SqliteCorpusStore(kernel).get(item.paper_id).payload
    assert payload["title"] == "A paper"
    assert payload["allowed_use"] == "open"
    assert payload["source"] == "openalex"
    assert report.counts()["attached"] == 1


def test_second_ingest_reuses_the_known_paper_without_fetching(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})
    policy = IngestPolicy(full_text=False, retraction_check=False)
    first = ingestor.ingest(["doi:10.1000/x"], session_id="s1", policy=policy)

    second = ingestor.ingest(["doi:10.1000/x"], session_id="s1", policy=policy)

    assert second.items[0].status == "known"
    assert second.items[0].paper_id == first.items[0].paper_id
    assert len(adapter.fetch_calls) == 1


def test_non_commercial_license_is_skipped_unless_allowed(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record(license="cc by-nc")})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})
    policy = IngestPolicy(full_text=False, retraction_check=False)

    skipped = ingestor.ingest(["doi:10.1000/x"], session_id="s1", policy=policy)
    admitted = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False, allow_non_commercial=True),
    )

    assert skipped.items[0].status == "skipped"
    assert "non-commercial" in skipped.items[0].problem
    assert admitted.items[0].status == "attached"
    payload = SqliteCorpusStore(kernel).get(admitted.items[0].paper_id).payload
    assert payload["allowed_use"] == "non_commercial"


def test_full_text_is_attached_with_its_offset_map(kernel: SqliteKernel, tmp_path: Path) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()}, full_text=b"<article/>")
    ingestor, artifacts = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    payload = SqliteCorpusStore(kernel).get(report.items[0].paper_id).payload
    assert payload["artifact_sha256"]
    assert payload["artifact_map_sha256"]
    assert artifacts.has(payload["artifact_sha256"])
    assert artifacts.has(payload["artifact_map_sha256"])
    assert report.full_texts == 1


def test_full_text_metadata_fills_a_thin_source_record(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter(
        "openalex", {"doi:10.1000/x": record(authors=(), title="")}, full_text=b"<article/>"
    )

    def parser(raw: bytes) -> ParsedFullText:
        return ParsedFullText(
            text="Body text.",
            offset_map={"schema": "lise.fulltext/1"},
            authors=("From Body B",),
            title="Title from the body",
        )

    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter}, parser=parser)

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    assert report.items[0].status == "attached"
    payload = SqliteCorpusStore(kernel).get(report.items[0].paper_id).payload
    assert payload["authors"] == ["From Body B"]
    assert payload["title"] == "Title from the body"


def test_unparseable_full_text_still_attaches_metadata(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()}, full_text=b"<broken>")

    def parser(raw: bytes) -> ParsedFullText:
        raise SourceError("jats", "malformed XML at line 1")

    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter}, parser=parser)

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    item = report.items[0]
    assert item.status == "attached"
    assert "full text" in item.problem
    payload = SqliteCorpusStore(kernel).get(item.paper_id).payload
    assert payload["artifact_sha256"] is None


def test_retraction_verdict_is_applied_to_the_paper(kernel: SqliteKernel, tmp_path: Path) -> None:
    adapter = StubAdapter(
        "openalex",
        {"doi:10.1000/x": record(is_retracted=True, retraction_notices=("10.1000/notice",))},
    )
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False),
        now=NOW,
    )

    payload = SqliteCorpusStore(kernel).get(report.items[0].paper_id).payload
    assert payload["is_retracted"] is True
    assert payload["retraction_checked_at"] == NOW.isoformat()
    assert report.retractions == 1
    audits = [row for row in kernel.audit_page(10) if row["action"] == "retraction_check"]
    assert audits


def test_one_bad_record_does_not_abort_the_others(kernel: SqliteKernel, tmp_path: Path) -> None:
    adapter = StubAdapter(
        "openalex",
        {
            "doi:10.1000/x": record(),
            "doi:10.1000/bad": record(doi="10.1000/bad", authors=()),
        },
    )
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x", "doi:10.1000/bad"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    assert [item.status for item in report.items] == ["attached", "error"]
    assert report.counts()["attached"] == 1


def test_not_found_falls_back_to_the_second_route(kernel: SqliteKernel, tmp_path: Path) -> None:
    openalex = StubAdapter("openalex", {})
    crossref = StubAdapter(
        "crossref", {"doi:10.1000/x": record(source="crossref", source_id="10.1000/x")}
    )
    ingestor, _ = build(kernel, tmp_path, {"openalex": openalex, "crossref": crossref})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    assert report.items[0].status == "attached"
    payload = SqliteCorpusStore(kernel).get(report.items[0].paper_id).payload
    assert payload["source"] == "crossref"
    assert crossref.fetch_calls


def test_freshness_manifest_is_written_and_the_run_is_recorded(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, artifacts = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    assert report.freshness_sha256
    assert artifacts.has(report.freshness_sha256)
    manifest = json.loads(artifacts.get(report.freshness_sha256))
    assert manifest["schema"] == "lise.freshness/1"
    assert manifest["sources"][0]["source"] == "openalex"
    run = kernel.get_run(report.run_id)
    assert run is not None
    assert run["payload"]["tool"] == "lise.ingest"


def test_report_counts_add_up(kernel: SqliteKernel, tmp_path: Path) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x", "doi:10.1000/missing"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    counts = report.counts()
    assert counts["requested"] == 2
    assert counts["attached"] == 1
    assert counts["not_found"] == 1


def test_a_retraction_failure_does_not_lose_the_attached_paper(
    kernel: SqliteKernel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    def boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("watcher bug")

    monkeypatch.setattr("lise.ingest.pipeline.RetractionWatcher.apply", boom)

    report = ingestor.ingest(
        ["doi:10.1000/x"], session_id="s1", policy=IngestPolicy(full_text=False)
    )

    item = report.items[0]
    assert item.status == "attached"
    assert "retraction" in item.problem
    assert item.paper_id is not None


def test_a_source_error_is_not_masked_by_a_fallback_not_found(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    openalex = StubAdapter("openalex", {}, failures={"doi:10.1000/x"})
    crossref = StubAdapter("crossref", {})
    ingestor, _ = build(kernel, tmp_path, {"openalex": openalex, "crossref": crossref})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    assert report.items[0].status == "error"
    assert "HTTP 503" in report.items[0].problem
    assert crossref.fetch_calls == []


def test_a_malformed_identifier_does_not_abort_the_run(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x", "not an identifier"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    assert report.requested == 2
    assert [item.status for item in report.items] == ["attached", "error"]
    assert "cannot tell what kind of identifier" in report.items[1].problem


def test_enrich_known_reports_enriched_and_fills_missing_fields(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record(abstract="")})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})
    plain = IngestPolicy(full_text=False, retraction_check=False)
    first = ingestor.ingest(["doi:10.1000/x"], session_id="s1", policy=plain)

    adapter.records["doi:10.1000/x"] = record(abstract="Richer abstract.")
    second = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False, enrich_known=True),
    )

    assert second.items[0].status == "enriched"
    assert second.items[0].paper_id == first.items[0].paper_id
    payload = SqliteCorpusStore(kernel).get(first.items[0].paper_id).payload
    assert payload["abstract"] == "Richer abstract."


def test_a_retraction_failure_still_commits_the_retracted_state(
    kernel: SqliteKernel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record(is_retracted=True)})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    def boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("watcher bug")

    monkeypatch.setattr("lise.ingest.pipeline.RetractionWatcher.apply", boom)

    report = ingestor.ingest(
        ["doi:10.1000/x"], session_id="s1", policy=IngestPolicy(full_text=False)
    )

    payload = SqliteCorpusStore(kernel).get(report.items[0].paper_id).payload
    assert payload["is_retracted"] is True
    assert payload["retraction_checked_at"]
    assert "retraction check failed" in report.items[0].problem


def test_freshness_manifest_records_every_attempted_source(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    openalex = StubAdapter("openalex", {})
    crossref = StubAdapter(
        "crossref", {"doi:10.1000/x": record(source="crossref", source_id="10.1000/x")}
    )
    ingestor, artifacts = build(kernel, tmp_path, {"openalex": openalex, "crossref": crossref})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False),
    )

    manifest = json.loads(artifacts.get(report.freshness_sha256))
    by_source = {entry["source"]: entry for entry in manifest["sources"]}
    assert by_source["openalex"]["not_found"] == 1
    assert by_source["crossref"]["ok"] == 1


# -- local text import ---------------------------------------------------


def _local(**overrides: Any) -> Any:
    from lise.ingest.pipeline import LocalText

    values: dict[str, Any] = {
        "identifier": "local:case-1",
        "text": "A synthetic article about ROCK inhibition in the retina.",
        "title": "Synthetic",
        "authors": ("A",),
        "year": 2024,
        "license": "cc-by",
    }
    values.update(overrides)
    return LocalText(**values)


def test_ingest_local_attaches_a_verified_artifact(kernel: SqliteKernel, tmp_path: Path) -> None:
    from lise.artifacts import normalize_text, sha256_of
    from lise.models import Claim
    from lise.service import attach_claim

    ingestor, artifacts = build(kernel, tmp_path, {})
    text = "ROCK inhibition raised phagocytosis in the retina."
    report = ingestor.ingest_local([_local(text=text)], session_id="s1", now=NOW)

    assert report.requested == 1
    item = report.items[0]
    assert item.status == "attached"
    assert item.full_text is True
    payload = SqliteCorpusStore(kernel).get(item.paper_id).payload
    assert payload["local_id"] == "case-1"
    assert payload["source"] == "local_file"
    expected = sha256_of(normalize_text(text))
    assert payload["artifact_sha256"] == expected

    quote = "raised phagocytosis"
    start = text.find(quote)
    claim_id = attach_claim(
        kernel,
        Claim(
            text="ROCK inhibition raises phagocytosis",
            paper_id=item.paper_id,
            locator="p.1",
            quote=quote,
            quote_offsets=(start, start + len(quote)),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    assert claim_id


def test_ingest_local_is_idempotent(kernel: SqliteKernel, tmp_path: Path) -> None:
    ingestor, _ = build(kernel, tmp_path, {})
    entry = _local()
    first = ingestor.ingest_local([entry], session_id="s1", now=NOW)

    second = ingestor.ingest_local([entry], session_id="s2", now=NOW)

    assert second.items[0].status == "known"
    assert SqliteCorpusStore(kernel).page(kind="paper", limit=10)[0].id == first.items[0].paper_id
    with kernel.locked() as conn:
        papers = conn.execute("SELECT COUNT(*) FROM corpus_entities WHERE kind='paper'").fetchone()[
            0
        ]
        texts = conn.execute(
            "SELECT COUNT(*) FROM corpus_artifacts WHERE sha256 NOT IN (?, ?)",
            (first.freshness_sha256, second.freshness_sha256),
        ).fetchone()[0]
    assert papers == 1
    assert texts == 1


def test_ingest_local_refuses_a_different_text_under_the_same_id(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    ingestor, artifacts = build(kernel, tmp_path, {})
    first = ingestor.ingest_local([_local()], session_id="s1", now=NOW)
    digest = SqliteCorpusStore(kernel).get(first.items[0].paper_id).payload["artifact_sha256"]

    report = ingestor.ingest_local(
        [_local(text="A completely different article under the same slug.")],
        session_id="s2",
        now=NOW,
    )

    item = report.items[0]
    assert item.status == "error"
    assert "case-1" in item.problem
    assert "new local id" in item.problem
    assert (
        SqliteCorpusStore(kernel).get(first.items[0].paper_id).payload["artifact_sha256"] == digest
    )
    from lise.artifacts import normalize_text, sha256_of

    assert (
        artifacts.has(
            sha256_of(normalize_text("A completely different article under the same slug."))
        )
        is False
    )


def test_ingest_local_reports_bad_identifiers_and_empty_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    ingestor, _ = build(kernel, tmp_path, {})

    report = ingestor.ingest_local(
        [_local(identifier="doi:10.1000/x"), _local(text="   ")],
        session_id="s1",
        now=NOW,
    )

    assert [item.status for item in report.items] == ["error", "error"]
    assert "doi" in report.items[0].problem
    assert not SqliteCorpusStore(kernel).page(kind="paper", limit=10)


def test_ingest_local_gates_non_commercial_licenses(kernel: SqliteKernel, tmp_path: Path) -> None:
    ingestor, _ = build(kernel, tmp_path, {})

    report = ingestor.ingest_local([_local(license="cc-by-nc")], session_id="s1", now=NOW)

    assert report.items[0].status == "skipped"
    assert not SqliteCorpusStore(kernel).page(kind="paper", limit=10)


def test_ingest_local_writes_a_local_only_freshness_manifest(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    ingestor, artifacts = build(kernel, tmp_path, {})
    entries = [_local(), _local(identifier="local:case-2", title="Another")]

    report = ingestor.ingest_local(entries, session_id="s1", now=NOW)

    manifest = json.loads(artifacts.get(report.freshness_sha256))
    by_source = {entry["source"]: entry for entry in manifest["sources"]}
    assert set(by_source) == {"local_file"}
    tally = by_source["local_file"]
    assert tally["requested"] == tally["ok"] == 2
    assert tally["response_digest"]
    from lise.artifacts import normalize_text, sha256_of

    assert set(manifest["full_texts"]) == {
        sha256_of(normalize_text(entry.text)) for entry in entries
    }
    run = kernel.get_run(report.run_id)
    assert run is not None
    assert run["payload"]["tool"] == "lise.ingest.local"


def test_a_local_ingestor_has_no_network_client(kernel: SqliteKernel, tmp_path: Path) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    ingestor = Ingestor(kernel, artifacts, client=None)

    with pytest.raises(ValueError, match="no HTTP client"):
        ingestor.ingest(["doi:10.1000/x"], session_id="s1", now=NOW)


def test_a_missing_full_text_is_named_and_counted_as_metadata(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    """A paper that enters without its body says so, and counts as metadata."""
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()})
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    (item,) = report.items
    assert item.status == "attached"
    assert item.full_text is False
    assert item.problem == "no open full text available"
    counts = report.counts()
    assert counts["attached"] == 1
    assert counts["full_texts"] == 0
    assert counts["metadata_only"] == 1


def test_a_parser_failure_keeps_its_own_reason(kernel: SqliteKernel, tmp_path: Path) -> None:
    def broken(raw: bytes) -> ParsedFullText:
        raise SourceError("openalex", "bad JATS")

    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()}, full_text=b"<bad/>")
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter}, parser=broken)

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    (item,) = report.items
    assert item.full_text is False
    assert "bad JATS" in item.problem
    assert "no open full text available" not in item.problem


def test_a_full_text_attachment_is_counted_as_proof(kernel: SqliteKernel, tmp_path: Path) -> None:
    adapter = StubAdapter("openalex", {"doi:10.1000/x": record()}, full_text=b"<jats/>")
    ingestor, _ = build(kernel, tmp_path, {"openalex": adapter})

    report = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(retraction_check=False),
    )

    (item,) = report.items
    assert item.full_text is True
    assert item.problem == ""
    counts = report.counts()
    assert counts["full_texts"] == 1
    assert counts["metadata_only"] == 0
