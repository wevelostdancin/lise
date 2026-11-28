"""An unknown licence is not open: fail closed on the network, vouch for local."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lise.artifacts import FileArtifactStore
from lise.ingest.http import HostPolicy, HttpClient, RawResponse
from lise.ingest.license import LicensePolicy, classify_license
from lise.ingest.pipeline import Ingestor, IngestPolicy, LocalText
from lise.ingest.records import SourceRecord
from lise.ingest.sources.base import SourceAdapter
from lise.kernel import SqliteKernel
from lise.store import SqliteCorpusStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)
UNKNOWN_REASON = "license 'TDM' is unknown and not open; pass allow_unknown_license to admit it"


def _client() -> HttpClient:
    return HttpClient(
        policies=[HostPolicy("api.example.org")],
        transport=lambda request: RawResponse(200, {}, b"", request.url),
        now=lambda: NOW,
    )


class StubAdapter(SourceAdapter):
    name = "openalex"
    batch_size = 10

    def __init__(self, license_text: str) -> None:
        super().__init__(_client(), None)
        self.record = SourceRecord(
            source="openalex",
            source_id="W1",
            title="A paper",
            authors=("Doe J",),
            year=2024,
            doi="10.1000/x",
            openalex_id="W1",
            license=license_text,
        )

    def _fetch_batch(self, ids: Any) -> dict[str, SourceRecord]:
        found = any(sid.key == "doi:10.1000/x" for sid in ids)
        return {"doi:10.1000/x": self.record} if found else {}


def _network_ingestor(kernel: SqliteKernel, tmp_path: Path, license_text: str) -> Ingestor:
    return Ingestor(
        kernel,
        FileArtifactStore(tmp_path / "artifacts"),
        client=_client(),
        adapters={"openalex": StubAdapter(license_text)},
    )


def _local_ingestor(kernel: SqliteKernel, tmp_path: Path) -> Ingestor:
    return Ingestor(kernel, FileArtifactStore(tmp_path / "artifacts"), client=None)


def _local(license_text: str, identifier: str = "local:case-1") -> LocalText:
    return LocalText(
        identifier=identifier,
        text="A synthetic article about ROCK inhibition in the retina.",
        title="Synthetic",
        authors=("A",),
        year=2024,
        license=license_text,
    )


def test_classify_license_keeps_known_open_and_non_commercial() -> None:
    assert classify_license("CC BY 4.0") == "open"
    assert classify_license("cc by-nc") == "non_commercial"


def test_unknown_license_is_refused_by_default() -> None:
    allowed_use, reason = LicensePolicy().decide("TDM")
    assert allowed_use == "unknown"
    assert reason == UNKNOWN_REASON


def test_unknown_license_can_be_admitted_explicitly() -> None:
    allowed_use, reason = LicensePolicy(allow_unknown=True).decide("TDM")
    assert allowed_use == "unknown"
    assert reason is None


def test_empty_license_reports_unknown_and_names_the_flag() -> None:
    for text in (None, "", "   "):
        allowed_use, reason = LicensePolicy().decide(text)
        assert allowed_use == "unknown"
        assert reason is not None
        assert "license 'unknown'" in reason
        assert "allow_unknown_license" in reason


def test_non_commercial_still_needs_its_own_flag() -> None:
    allowed_use, reason = LicensePolicy(allow_unknown=True).decide("cc by-nc")
    assert allowed_use == "non_commercial"
    assert reason is not None
    assert "allow_non_commercial" in reason


def test_network_door_refuses_unknown_then_admits_with_the_flag(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    ingestor = _network_ingestor(kernel, tmp_path, "TDM")
    plain = IngestPolicy(full_text=False, retraction_check=False)

    skipped = ingestor.ingest(["doi:10.1000/x"], session_id="s1", policy=plain)
    assert skipped.items[0].status == "skipped"
    assert skipped.items[0].problem == UNKNOWN_REASON

    admitted = ingestor.ingest(
        ["doi:10.1000/x"],
        session_id="s1",
        policy=IngestPolicy(full_text=False, retraction_check=False, allow_unknown_license=True),
    )
    assert admitted.items[0].status == "attached"
    payload = SqliteCorpusStore(kernel).get(admitted.items[0].paper_id).payload
    assert payload["allowed_use"] == "unknown"


def test_local_door_admits_an_empty_license(kernel: SqliteKernel, tmp_path: Path) -> None:
    ingestor = _local_ingestor(kernel, tmp_path)

    report = ingestor.ingest_local([_local("")], session_id="s1", now=NOW)

    assert report.items[0].status == "attached"
    payload = SqliteCorpusStore(kernel).get(report.items[0].paper_id).payload
    assert payload["allowed_use"] == "unknown"


def test_local_door_still_gates_non_commercial(kernel: SqliteKernel, tmp_path: Path) -> None:
    ingestor = _local_ingestor(kernel, tmp_path)

    skipped = ingestor.ingest_local([_local("cc by-nc")], session_id="s1", now=NOW)
    assert skipped.items[0].status == "skipped"

    admitted = ingestor.ingest_local(
        [_local("cc by-nc")],
        session_id="s1",
        now=NOW,
        policy=IngestPolicy(allow_non_commercial=True),
    )
    assert admitted.items[0].status == "attached"
    payload = SqliteCorpusStore(kernel).get(admitted.items[0].paper_id).payload
    assert payload["allowed_use"] == "non_commercial"
