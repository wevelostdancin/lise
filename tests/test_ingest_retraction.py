"""The retraction watcher: a three-valued verdict, never a silent clean."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import FileArtifactStore, normalize_text, sha256_of
from lise.ingest.errors import HttpError
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.records import SourceId, SourceRecord
from lise.ingest.retraction import RetractionWatcher
from lise.ingest.sources.base import SourceAdapter
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper
from lise.store import SqliteCorpusStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def make_client() -> HttpClient:
    return HttpClient(
        policies=[HostPolicy("api.example.org")],
        transport=lambda request: RawResponse(200, {}, b"", request.url),
        now=lambda: NOW,
    )


class StubAdapter(SourceAdapter):
    """A source with a fixed set of records and a fixed set of failures."""

    name = "stub"
    batch_size = 1

    def __init__(self, records: dict[str, SourceRecord], failures: set[str] | None = None) -> None:
        super().__init__(make_client(), None)
        self.records = records
        self.failures = failures or set()
        self.calls: list[list[str]] = []

    def _fetch_batch(self, ids: list[SourceId]) -> dict[str, SourceRecord]:
        self.calls.append([sid.key for sid in ids])
        for sid in ids:
            if sid.key in self.failures:
                raise HttpError(503, "https://api.example.org/x", attempts=2)
        return {sid.key: self.records[sid.key] for sid in ids if sid.key in self.records}


def record(**overrides: Any) -> SourceRecord:
    values: dict[str, Any] = {
        "source": "openalex",
        "source_id": "W1",
        "title": "Paper",
        "authors": ("Doe J",),
        "year": 2024,
        "doi": "10.1000/x",
        "pmid": "42",
        "openalex_id": "W1",
    }
    values.update(overrides)
    return SourceRecord(**values)


def paper(**overrides: Any) -> Paper:
    values: dict[str, Any] = {
        "title": "Paper",
        "authors": ("Doe J",),
        "year": 2024,
        "doi": "10.1000/x",
        "pmid": "42",
    }
    values.update(overrides)
    return Paper(**values)


IDENTIFIERS = {"doi": "10.1000/x", "pmid": "42"}


def test_a_source_retraction_makes_the_verdict_retracted() -> None:
    openalex = StubAdapter(
        {
            "doi:10.1000/x": record(
                is_retracted=True,
                retraction_notices=("10.1000/notice",),
            )
        }
    )
    watcher = RetractionWatcher({"openalex": openalex})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "retracted"
    assert verdict.notices == ("10.1000/notice",)
    assert verdict.sources_checked == ("openalex",)
    assert verdict.sources_failed == ()
    assert verdict.disputed is False


def test_a_clean_batched_answer_is_final() -> None:
    openalex = StubAdapter({"doi:10.1000/x": record()})
    crossref = StubAdapter({"doi:10.1000/x": record()})
    watcher = RetractionWatcher({"openalex": openalex, "crossref": crossref})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "clean"
    assert verdict.sources_checked == ("openalex",)
    assert verdict.notices == ()
    assert crossref.calls == []


def test_a_failed_batched_source_still_makes_the_verdict_unknown() -> None:
    openalex = StubAdapter({}, failures={"doi:10.1000/x", "pmid:42"})
    crossref = StubAdapter({"doi:10.1000/x": record()})
    watcher = RetractionWatcher({"openalex": openalex, "crossref": crossref})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "unknown"
    assert verdict.sources_failed == ("openalex",)
    assert verdict.sources_checked == ("openalex", "crossref")


def test_nothing_known_is_unknown_not_clean() -> None:
    watcher = RetractionWatcher({"openalex": StubAdapter({})})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "unknown"
    assert verdict.notices == ()


def test_a_retraction_wins_over_a_clean_source_and_is_marked_disputed() -> None:
    openalex = StubAdapter({"doi:10.1000/x": record(is_retracted=True)})
    crossref = StubAdapter({"doi:10.1000/x": record(is_retracted=False)})
    watcher = RetractionWatcher({"openalex": openalex, "crossref": crossref})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "retracted"
    assert verdict.disputed is True


def test_corrections_and_concerns_are_reported_without_becoming_retractions() -> None:
    openalex = StubAdapter(
        {
            "doi:10.1000/x": record(
                correction_notices=("10.1000/erratum",),
                concern_notices=("10.1000/concern",),
            )
        }
    )
    watcher = RetractionWatcher({"openalex": openalex})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "clean"
    assert verdict.notices == ()
    assert verdict.corrections == ("10.1000/erratum",)
    assert verdict.concerns == ("10.1000/concern",)


def test_a_gap_in_the_batched_sources_is_checked_against_the_deferred_one() -> None:
    openalex = StubAdapter({})
    crossref = StubAdapter(
        {"doi:10.1000/x": record(is_retracted=True, retraction_notices=("10.1000/notice",))}
    )
    watcher = RetractionWatcher({"openalex": openalex, "crossref": crossref})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "retracted"
    assert verdict.notices == ("10.1000/notice",)
    assert verdict.sources_checked == ("openalex", "crossref")


def test_a_retraction_still_collects_the_deferred_notices() -> None:
    openalex = StubAdapter({"doi:10.1000/x": record(is_retracted=True)})
    crossref = StubAdapter(
        {"doi:10.1000/x": record(is_retracted=True, retraction_notices=("10.1000/notice",))}
    )
    watcher = RetractionWatcher({"openalex": openalex, "crossref": crossref})

    verdict = watcher.check(IDENTIFIERS, now=NOW)

    assert verdict.status == "retracted"
    assert verdict.notices == ("10.1000/notice",)
    assert verdict.sources_checked == ("openalex", "crossref")


def test_the_deferred_source_is_asked_once_for_every_gap() -> None:
    openalex = StubAdapter({"doi:10.1000/a": record(doi="10.1000/a")})
    crossref = StubAdapter(
        {
            "doi:10.1000/b": record(doi="10.1000/b"),
            "doi:10.1000/c": record(doi="10.1000/c"),
        }
    )
    watcher = RetractionWatcher({"openalex": openalex, "crossref": crossref})

    verdicts = watcher.check_many(
        [{"doi": "10.1000/a"}, {"doi": "10.1000/b"}, {"doi": "10.1000/c"}], now=NOW
    )

    assert [verdict.status for verdict in verdicts] == ["clean", "clean", "clean"]
    asked = sorted(key for call in crossref.calls for key in call)
    assert asked == ["doi:10.1000/b", "doi:10.1000/c"]


def test_check_many_batches_each_source_once() -> None:
    openalex = StubAdapter(
        {
            "doi:10.1000/a": record(doi="10.1000/a"),
            "doi:10.1000/b": record(doi="10.1000/b"),
        }
    )
    watcher = RetractionWatcher({"openalex": openalex})

    verdicts = watcher.check_many([{"doi": "10.1000/a"}, {"doi": "10.1000/b"}], now=NOW)

    assert [verdict.status for verdict in verdicts] == ["clean", "clean"]


def test_apply_writes_retraction_state_evidence_and_audit(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    paper_id = attach_paper(kernel, paper(), session_id="s1")
    verdict = RetractionWatcher(
        {"openalex": StubAdapter({"doi:10.1000/x": record(is_retracted=True)})}
    ).check(IDENTIFIERS, now=NOW)

    action = RetractionWatcher({"openalex": StubAdapter({})}).apply(
        kernel,
        paper_id,
        verdict,
        session_id="s1",
        artifacts=artifacts,
    )

    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    assert action == "retracted"
    assert payload["is_retracted"] is True
    assert payload["retraction_checked_at"] == "2026-01-01T00:00:00+00:00"
    assert kernel.audit_page(5)[0]["action"] == "retraction_check"
    detail = json.loads(kernel.audit_page(5)[0]["detail"])
    assert detail["status"] == "retracted"
    assert artifacts.has(detail["evidence"])
    assert json.loads(artifacts.get(detail["evidence"]))["status"] == "retracted"


def test_apply_clean_records_the_check_without_a_retraction(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, paper(), session_id="s1")
    verdict = RetractionWatcher({"openalex": StubAdapter({"doi:10.1000/x": record()})}).check(
        IDENTIFIERS, now=NOW
    )

    action = RetractionWatcher({"openalex": StubAdapter({})}).apply(
        kernel, paper_id, verdict, session_id="s1"
    )

    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    assert action == "clean"
    assert payload["is_retracted"] is False
    assert payload["retraction_checked_at"] == "2026-01-01T00:00:00+00:00"


def test_apply_never_clears_an_established_retraction(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, paper(), session_id="s1")
    retracted = RetractionWatcher(
        {"openalex": StubAdapter({"doi:10.1000/x": record(is_retracted=True)})}
    ).check(IDENTIFIERS, now=NOW)
    clean_watcher = RetractionWatcher({"openalex": StubAdapter({"doi:10.1000/x": record()})})
    RetractionWatcher({"openalex": StubAdapter({})}).apply(
        kernel, paper_id, retracted, session_id="s1"
    )

    clean = clean_watcher.check({"doi": "10.1000/x"}, now=NOW + timedelta(days=1))
    action = clean_watcher.apply(kernel, paper_id, clean, session_id="s1")

    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    assert action == "kept"
    assert payload["is_retracted"] is True


def test_apply_unknown_leaves_the_payload_alone_but_audits(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, paper(), session_id="s1")
    verdict = RetractionWatcher({"openalex": StubAdapter({})}).check(IDENTIFIERS, now=NOW)

    action = RetractionWatcher({"openalex": StubAdapter({})}).apply(
        kernel, paper_id, verdict, session_id="s1"
    )

    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    assert action == "unknown"
    assert payload.get("retraction_checked_at") is None
    detail = json.loads(kernel.audit_page(5)[0]["detail"])
    assert detail["status"] == "unknown"


def test_recheck_only_touches_papers_whose_check_is_stale(kernel: SqliteKernel) -> None:
    fresh_id = attach_paper(kernel, paper(title="Fresh"), session_id="s1")
    attach_paper(kernel, paper(title="Stale", doi="10.1000/stale", pmid="43"), session_id="s1")
    watcher = RetractionWatcher(
        {
            "openalex": StubAdapter(
                {
                    "doi:10.1000/x": record(),
                    "doi:10.1000/stale": record(doi="10.1000/stale"),
                }
            )
        }
    )
    clean = watcher.check(IDENTIFIERS, now=NOW)
    watcher.apply(kernel, fresh_id, clean, session_id="s1")

    report = watcher.recheck(
        kernel, session_id="s1", max_age_seconds=3600, limit=10, now=NOW + timedelta(hours=1)
    )

    assert report.checked == 1
    assert report.clean == 1


def test_recheck_skips_a_local_paper_that_has_no_network_id(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    stale_id = attach_paper(
        kernel, paper(title="Stale", doi="10.1000/stale", pmid="43"), session_id="s1"
    )
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    text = "A local text that the store must hold."
    attach_paper(
        kernel,
        paper(
            title="Local",
            doi=None,
            pmid=None,
            local_id="case-1",
            source="local_file",
            artifact_sha256=sha256_of(normalize_text(text)),
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )
    watcher = RetractionWatcher(
        {"openalex": StubAdapter({"doi:10.1000/stale": record(doi="10.1000/stale")})}
    )

    report = watcher.recheck(kernel, session_id="s1", max_age_seconds=3600, limit=1, now=NOW)

    assert report.checked == 1
    assert report.clean == 1
    assert report.actions == ((stale_id, "clean"),)


def test_a_failure_on_one_identifier_blocks_a_clean_verdict() -> None:
    stub = StubAdapter(
        {
            "pmid:42": record(pmid="42"),
            "doi:10.1000/x": record(),
        },
        failures={"doi:10.1000/x"},
    )
    watcher = RetractionWatcher({"stub": stub}, sources=("stub",))

    verdict = watcher.check({"pmid": "42", "doi": "10.1000/x"}, now=NOW)

    assert verdict.status == "unknown"
    assert verdict.sources_failed == ("stub",)


def test_apply_does_not_rewrite_a_paper_already_in_the_verdict_state(
    kernel: SqliteKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper_id = attach_paper(kernel, paper(), session_id="s1")
    watcher = RetractionWatcher(
        {"openalex": StubAdapter({"doi:10.1000/x": record(is_retracted=True)})}
    )
    verdict = watcher.check(IDENTIFIERS, now=NOW)
    watcher.apply(kernel, paper_id, verdict, session_id="s1")

    def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a paper already in the verdict state must not be rewritten")

    monkeypatch.setattr("lise.store.SqliteCorpusStore.update_payload", boom)
    action = watcher.apply(kernel, paper_id, verdict, session_id="s1")

    assert action == "already_retracted"
