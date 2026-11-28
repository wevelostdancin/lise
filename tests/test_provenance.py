"""Tests for artifact binding: a quote must read where it claims to read."""

from __future__ import annotations

import pytest

from lise.artifacts import FileArtifactStore, InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, ValidationError, canonical_payload
from lise.service import (
    add_evidence,
    attach_claim,
    attach_paper,
    citecheck,
    create_hypothesis,
    update_hypothesis,
)

TEXT = "ROCK inhibition raised phagocytosis in RPE cells. The effect was dose dependent."
QUOTE = TEXT[0:35]
PAPER = Paper(
    title="ROCK inhibition in the retinal pigment epithelium",
    authors=("Doe J",),
    year=2026,
    doi="10.1000/rock",
)


def _claim(paper_id: str, *, quote: str = QUOTE, start: int = 0) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(start, start + len(quote)),
    )


def _paper_with_text(kernel: SqliteKernel, store: InMemoryArtifactStore) -> tuple[str, str]:
    paper_id = attach_paper(
        kernel, PAPER, session_id="s1", artifact_store=store, artifact_text=TEXT
    )
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    return paper_id, str(entity.payload["artifact_sha256"])


def test_attach_paper_registers_the_artifact(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, sha = _paper_with_text(kernel, store)
    record = kernel.get_artifact(sha)
    assert record is not None
    assert record["chars"] == len(TEXT)
    entity = kernel.corpus().get(paper_id)
    assert entity is not None
    assert entity.payload["artifact_uri"].startswith("memory:")
    assert store.get(sha) == TEXT


def test_artifact_text_needs_a_store(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="artifact store"):
        attach_paper(kernel, PAPER, session_id="s1", artifact_text=TEXT)


def test_artifact_uri_without_digest_is_refused() -> None:
    with pytest.raises(ValidationError, match="artifact_uri needs artifact_sha256"):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "doi": "10.1/x",
                "artifact_uri": "file:///tmp/x.txt",
            },
        )


def test_artifact_digest_must_be_sha256() -> None:
    with pytest.raises(ValidationError, match="sha256 hex digest"):
        canonical_payload(
            "paper",
            {
                "title": "T",
                "authors": ["A"],
                "year": 2024,
                "doi": "10.1/x",
                "artifact_sha256": "not-a-digest",
            },
        )


def test_a_claim_that_reads_at_its_span_is_accepted(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, _ = _paper_with_text(kernel, store)
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
    entity = kernel.corpus().get(claim_id)
    assert entity is not None
    assert entity.payload["quote"] == QUOTE


def test_a_hallucinated_quote_of_the_right_length_is_refused(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, _ = _paper_with_text(kernel, store)
    forged = "ROCK inhibition RAISED phagocytosis"
    assert len(forged) == len(QUOTE)
    with pytest.raises(ValidationError, match="does not match paper"):
        attach_claim(kernel, _claim(paper_id, quote=forged), session_id="s1", artifact_store=store)


def test_a_quote_at_the_wrong_span_is_refused(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, _ = _paper_with_text(kernel, store)
    with pytest.raises(ValidationError, match="does not match paper"):
        attach_claim(kernel, _claim(paper_id, start=1), session_id="s1", artifact_store=store)


def test_a_paper_with_an_artifact_needs_the_store_to_attach_claims(
    kernel: SqliteKernel,
) -> None:
    store = InMemoryArtifactStore()
    paper_id, _ = _paper_with_text(kernel, store)
    with pytest.raises(ValidationError, match="pass artifact_store"):
        attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)


def test_a_missing_artifact_is_refused(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, _sha = _paper_with_text(kernel, store)
    other = InMemoryArtifactStore()
    with pytest.raises(ValidationError, match="is missing"):
        attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=other)


def test_citecheck_verifies_the_artifact(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, _ = _paper_with_text(kernel, store)
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    update_hypothesis(kernel, hypothesis_id, status="supported", session_id="s1")

    assert citecheck(kernel, hypothesis_id, artifact_store=store).ok


def test_citecheck_reports_an_unchecked_artifact(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, sha = _paper_with_text(kernel, store)
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )

    report = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert not report.ok
    assert any("was not checked" in problem and sha in problem for problem in report.problems)


def test_citecheck_reports_a_missing_artifact(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, _sha = _paper_with_text(kernel, store)
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )

    report = citecheck(kernel, hypothesis_id, artifact_store=InMemoryArtifactStore())
    assert any("is missing" in problem for problem in report.problems)


class _TamperedStore:
    """An artifact store whose text no longer matches the registered digest."""

    def __init__(self, text: str) -> None:
        self._text = text

    def put(self, text: str) -> object:
        raise AssertionError("a tampered store is read-only")

    def get(self, sha256: str) -> str:
        return self._text

    def has(self, sha256: str) -> bool:
        return True


def test_citecheck_reports_a_tampered_artifact(kernel: SqliteKernel) -> None:
    store = InMemoryArtifactStore()
    paper_id, sha = _paper_with_text(kernel, store)
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )

    tampered = _TamperedStore("X" * len(TEXT))
    report = citecheck(kernel, hypothesis_id, artifact_store=tampered)
    assert not report.ok
    assert any(
        "does not match artifact" in problem and sha in problem for problem in report.problems
    )


def test_file_store_works_end_to_end(kernel: SqliteKernel, tmp_path: object) -> None:
    store = FileArtifactStore(tmp_path)  # type: ignore[arg-type]
    paper_id = attach_paper(
        kernel, PAPER, session_id="s1", artifact_store=store, artifact_text=TEXT
    )
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", artifact_store=store)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    assert citecheck(kernel, hypothesis_id, artifact_store=store).ok


def test_citecheck_can_require_a_checked_artifact(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, PAPER, session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )

    # Legacy mode: a paper without an artifact is not a failure by itself.
    assert citecheck(kernel, hypothesis_id, require_artifact=False).ok
    # Strict mode: a quote nobody checked against a text is a problem.
    report = citecheck(kernel, hypothesis_id, require_artifact=True)
    assert not report.ok
    assert any("without an artifact" in problem for problem in report.problems)
