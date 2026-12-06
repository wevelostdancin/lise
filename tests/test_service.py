"""Tests for the provenance-checked service layer."""

from __future__ import annotations

import gzip
import json
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from lise.artifacts import FileArtifactStore, InMemoryArtifactStore, normalize_text, sha256_of
from lise.kernel import LiseStore, SqliteKernel
from lise.models import (
    Claim,
    CorpusEntity,
    EntityNode,
    Method,
    Paper,
    ValidationError,
    canonical_payload,
    citation_token,
)
from lise.service import (
    CITATION_OUTCOMES,
    add_evidence,
    attach_claim,
    attach_entity,
    attach_method,
    attach_paper,
    citation_outcome,
    citecheck,
    create_hypothesis,
    evidence_of,
    evidence_tier,
    expire_edges_of,
    hypothesis_history,
    link_mention,
    list_entities,
    update_hypothesis,
)
from lise.store import SqliteCorpusStore

_QUOTE = "ROCK inhibition raised phagocytosis"


def _paper(title: str = "Paper", *, retracted: bool = False) -> Paper:
    return Paper(
        title=title,
        authors=("Doe J",),
        year=2026,
        pmid=f"pmid-{title}",
        is_retracted=retracted,
        retraction_checked_at="2026-01-01T00:00:00Z" if retracted else None,
    )


def _claim(paper_id: str) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=_QUOTE,
        quote_offsets=(812, 812 + len(_QUOTE)),
    )


def _chain(store: LiseStore) -> tuple[str, str, str]:
    paper_id = attach_paper(store, _paper(), session_id="s1")
    claim_id = attach_claim(store, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(store, "Inhibition helps", session_id="s1")
    return paper_id, claim_id, hypothesis_id


def _retract(store: LiseStore, paper_id: str, paper: Paper) -> None:
    """Simulate a later retraction without going through attach_claim."""
    body = canonical_payload(
        "paper",
        asdict(replace(paper, is_retracted=True, retraction_checked_at="2026-02-01T00:00:00Z")),
    )
    SqliteCorpusStore(store).update_payload(paper_id, body)


def test_attach_paper_claim_method_and_claim_of_link(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    paper_id = attach_paper(kernel, _paper(), session_id="s1", topic_id="t1")
    claim = _claim(paper_id)
    claim_id = attach_claim(kernel, claim, session_id="s1", topic_id="t1", require_artifact=False)
    method_id = attach_method(
        kernel, Method("A protocol", paper_id, "p.2:methods"), session_id="s1"
    )

    assert corpus.get(paper_id) is not None
    assert corpus.get(claim_id) is not None
    assert corpus.get(method_id) is not None
    links = corpus.links_of(claim_id)
    assert [(link.dst_id, link.rel) for link in links] == [(paper_id, "claim_of")]
    assert links[0].justification == claim.quote
    assert links[0].source == claim.paper_id


def test_attach_claim_unknown_paper_fails(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="claim cites unknown paper missing"):
        attach_claim(kernel, _claim("missing"), session_id="s1", require_artifact=False)


def test_attach_claim_retracted_paper_fails(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(retracted=True), session_id="s1")
    with pytest.raises(ValidationError, match="is retracted"):
        attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)


def test_attach_method_unknown_paper_fails(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="method cites unknown paper missing"):
        attach_method(kernel, Method("A protocol", "missing", "p.2"), session_id="s1")


def test_create_hypothesis_starts_at_version_one(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(
        kernel, "Inhibition helps", session_id="s1", topic_id="t1", note="initial"
    )
    entity = SqliteCorpusStore(kernel).get(hypothesis_id)
    assert entity is not None
    assert entity.payload["status"] == "open"
    assert entity.payload["version"] == 1
    assert entity.payload["note"] == "initial"

    history = hypothesis_history(kernel, hypothesis_id)
    assert len(history) == 1
    assert set(history[0]) == {
        "version",
        "status",
        "note",
        "evidence_count",
        "actor",
        "run_id",
        "created_at",
    }
    assert history[0]["version"] == 1
    assert history[0]["status"] == "open"
    assert history[0]["evidence_count"] == 0


def _claim_and_hypothesis(kernel: SqliteKernel) -> tuple[str, str]:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    return hypothesis_id, claim_id


def test_add_evidence_requires_justification(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _claim_and_hypothesis(kernel)
    with pytest.raises(ValidationError, match="justification"):
        add_evidence(kernel, hypothesis_id, claim_id, justification="", session_id="s1")


def test_evidence_rows_carry_edge_provenance(kernel: SqliteKernel) -> None:
    hypothesis_id, claim_id = _claim_and_hypothesis(kernel)
    add_evidence(
        kernel, hypothesis_id, claim_id, justification="the trial supports it", session_id="s1"
    )
    (row,) = evidence_of(kernel, hypothesis_id)
    paper_id = kernel.corpus().get(claim_id).payload["paper_id"]
    assert row["justification"] == "the trial supports it"
    assert row["source"] == paper_id
    assert row["resolve_method"] is None


def test_add_evidence_rejects_unknown_relation(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    with pytest.raises(ValidationError, match="expected one of"):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="causes",
            session_id="s1",
            justification="the claim supports the hypothesis",
        )


@pytest.mark.parametrize("confidence", [-0.1, 1.1, True, "0.5"])
def test_add_evidence_rejects_invalid_confidence(kernel: SqliteKernel, confidence: object) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    with pytest.raises(ValidationError, match="confidence"):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            confidence=confidence,
            session_id="s1",
            justification="the claim supports the hypothesis",
        )


def test_add_evidence_unknown_claim_fails(kernel: SqliteKernel) -> None:
    _, _, hypothesis_id = _chain(kernel)
    with pytest.raises(ValidationError, match="not a claim"):
        add_evidence(
            kernel,
            hypothesis_id,
            "missing",
            session_id="s1",
            justification="the claim supports the hypothesis",
        )


def test_add_evidence_retracted_paper_fails(kernel: SqliteKernel) -> None:
    corpus = SqliteCorpusStore(kernel)
    paper_id = attach_paper(kernel, _paper(retracted=True), session_id="s1")
    claim_id = corpus.add_entity(
        "claim", canonical_payload("claim", asdict(_claim(paper_id))), session_id="s1"
    )
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    with pytest.raises(ValidationError, match="retracted"):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            session_id="s1",
            justification="the claim supports the hypothesis",
        )


def test_add_evidence_is_idempotent_and_updates_confidence(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    first = add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        confidence=0.4,
        reviewer="reviewer-1",
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    second = add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        confidence=0.9,
        reviewer="reviewer-2",
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    links = SqliteCorpusStore(kernel).links_of(hypothesis_id)
    assert len(links) == 1
    assert links[0].confidence == pytest.approx(0.9)
    assert links[0].reviewer_id == "reviewer-2"
    assert first["confidence"] == pytest.approx(0.4)
    assert second == {
        "hypothesis_id": hypothesis_id,
        "claim_id": claim_id,
        "relation": "supports",
        "confidence": pytest.approx(0.9),
        "certainty": "high",
        "certainty_reasons": [],
        "reviewer": "reviewer-2",
        "justification": "the claim supports the hypothesis",
    }


def test_add_evidence_records_the_run_on_the_edge(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        confidence=0.5,
        session_id="s1",
        run_id="run-1",
        justification="the claim supports the hypothesis",
    )
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        confidence=0.5,
        session_id="s1",
        run_id="run-2",
        justification="the claim supports the hypothesis",
    )

    corpus = SqliteCorpusStore(kernel)
    versions = corpus.link_versions(hypothesis_id, claim_id, "supports")
    assert [link.run_id for link in versions] == ["run-1", "run-2"]
    assert corpus.links_of(hypothesis_id)[0].run_id == "run-2"


def test_supported_requires_supports_edge(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="neutral",
        session_id="s1",
        justification="the claim is neutral evidence",
    )
    with pytest.raises(ValidationError, match="supports"):
        update_hypothesis(kernel, hypothesis_id, status="supported", session_id="s1")


def test_supported_appends_second_version(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="supports",
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    result = update_hypothesis(
        kernel, hypothesis_id, status="supported", note="checked", session_id="s1"
    )

    assert result["version"] == 2
    assert result["status"] == "supported"
    assert result["note"] == "checked"
    assert result["evidence_count"] == 1
    history = hypothesis_history(kernel, hypothesis_id)
    assert [row["version"] for row in history] == [1, 2]
    assert [row["status"] for row in history] == ["open", "supported"]
    assert history[0]["note"] is None

    entity = SqliteCorpusStore(kernel).get(hypothesis_id)
    assert entity is not None
    assert entity.payload["version"] == 2
    assert entity.payload["status"] == "supported"


def test_refuted_requires_refutes_edge(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="supports",
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    with pytest.raises(ValidationError, match="refutes"):
        update_hypothesis(kernel, hypothesis_id, status="refuted", session_id="s1")

    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="refutes",
        session_id="s1",
        justification="the claim refutes the hypothesis",
    )
    result = update_hypothesis(kernel, hypothesis_id, status="refuted", session_id="s1")
    assert result["version"] == 2
    assert result["evidence_count"] == 2


def test_blocked_without_reason_fails(kernel: SqliteKernel) -> None:
    _, _, hypothesis_id = _chain(kernel)
    with pytest.raises(ValidationError, match="blocked_reason"):
        update_hypothesis(kernel, hypothesis_id, status="blocked", session_id="s1")


def test_blocked_with_reason_sets_payload(kernel: SqliteKernel) -> None:
    _, _, hypothesis_id = _chain(kernel)
    result = update_hypothesis(
        kernel,
        hypothesis_id,
        status="blocked",
        blocked_reason="  awaiting full text  ",
        session_id="s1",
        actor="human",
    )
    assert result["blocked_reason"] == "awaiting full text"
    assert result["version"] == 2

    entity = SqliteCorpusStore(kernel).get(hypothesis_id)
    assert entity is not None
    assert entity.payload["status"] == "blocked"
    assert entity.payload["blocked_reason"] == "awaiting full text"
    assert hypothesis_history(kernel, hypothesis_id)[-1]["actor"] == "human"


def test_non_blocked_rejects_blocked_reason(kernel: SqliteKernel) -> None:
    _, _, hypothesis_id = _chain(kernel)
    with pytest.raises(ValidationError, match="only a blocked hypothesis"):
        update_hypothesis(
            kernel,
            hypothesis_id,
            status="open",
            blocked_reason="not needed",
            session_id="s1",
        )


def test_closing_rechecks_paper_retraction(kernel: SqliteKernel) -> None:
    paper = _paper()
    paper_id = attach_paper(kernel, paper, session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="supports",
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    _retract(kernel, paper_id, paper)

    with pytest.raises(ValidationError, match="retracted"):
        update_hypothesis(kernel, hypothesis_id, status="supported", session_id="s1")
    assert [row["version"] for row in hypothesis_history(kernel, hypothesis_id)] == [1]


def test_failed_attach_claim_leaves_no_entity(kernel: SqliteKernel) -> None:
    before = list_entities(kernel, session_id="s1")
    with pytest.raises(ValidationError):
        attach_claim(kernel, _claim("missing"), session_id="s1", require_artifact=False)
    assert list_entities(kernel, session_id="s1") == before


def test_evidence_of_exposes_citation_token_and_paper_title(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    rows = evidence_of(kernel, hypothesis_id)

    assert len(rows) == 1
    row = rows[0]
    assert set(row) == {
        "claim_id",
        "relation",
        "confidence",
        "certainty",
        "certainty_reasons",
        "reviewer_id",
        "created_at",
        "version",
        "run_id",
        "citation_token",
        "paper_id",
        "paper_title",
        "locator",
        "quote_offsets",
        "is_retracted",
        "artifact_sha256",
        "justification",
        "source",
        "resolve_method",
    }
    assert row["claim_id"] == claim_id
    assert row["relation"] == "supports"
    assert str(row["citation_token"]).startswith("c")
    assert row["paper_title"] == "Paper"
    assert row["locator"] == "p.3:fig2"
    assert row["quote_offsets"] == [812, 812 + len(_QUOTE)]
    assert row["version"] == 1
    assert row["run_id"] is None
    assert row["is_retracted"] is False


def test_citecheck_ok_on_valid_chain(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    report = citecheck(kernel, hypothesis_id, require_artifact=False)

    assert report.ok
    assert report.problems == ()
    assert len(report.evidence) == 1
    assert report.as_dict() == {
        "hypothesis_id": hypothesis_id,
        "ok": True,
        "problems": [],
        "evidence": [report.evidence[0]],
    }


def test_citecheck_reports_empty_hypothesis(kernel: SqliteKernel) -> None:
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    report = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert not report.ok
    assert report.problems == ("the hypothesis cites no evidence",)
    assert report.evidence == ()


def test_citecheck_reports_retracted_paper(kernel: SqliteKernel) -> None:
    paper = _paper()
    paper_id = attach_paper(kernel, paper, session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(kernel, "H", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    _retract(kernel, paper_id, paper)

    report = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert not report.ok
    assert f"evidence {claim_id} cites retracted paper {paper_id}" in report.problems


def test_list_entities_filters_by_topic_and_kind(kernel: SqliteKernel) -> None:
    paper_one = attach_paper(kernel, _paper("P1"), session_id="s1", topic_id="t1")
    claim_one = attach_claim(
        kernel, _claim(paper_one), session_id="s1", topic_id="t1", require_artifact=False
    )
    paper_two = attach_paper(kernel, _paper("P2"), session_id="s1", topic_id="t2")

    assert [e["id"] for e in list_entities(kernel, topic_id="t1", kind="paper")] == [paper_one]
    assert [e["id"] for e in list_entities(kernel, session_id="s1", kind="claim")] == [claim_one]
    assert {e["id"] for e in list_entities(kernel, session_id="s1")} == {
        paper_one,
        claim_one,
        paper_two,
    }
    assert [e["id"] for e in list_entities(kernel, topic_id="t1", limit=1)] == [claim_one]


def test_status_change_is_audited_under_the_actor(kernel: SqliteKernel) -> None:
    _, _, hypothesis_id = _chain(kernel)
    update_hypothesis(
        kernel,
        hypothesis_id,
        status="blocked",
        blocked_reason="needs the full text",
        session_id="s1",
        actor="reviewer-1",
    )
    with kernel.locked() as conn:
        row = conn.execute(
            "SELECT actor FROM audit WHERE action = 'update_hypothesis' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row is not None
    assert row["actor"] == "reviewer-1"


def test_evidence_on_a_closed_hypothesis_is_refused(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        relation="supports",
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    update_hypothesis(kernel, hypothesis_id, status="supported", session_id="s1")

    with pytest.raises(ValidationError, match="reopen it"):
        add_evidence(
            kernel,
            hypothesis_id,
            claim_id,
            relation="refutes",
            session_id="s1",
            justification="the claim refutes the hypothesis",
        )


def test_a_claim_cannot_be_rewritten_in_place(kernel: SqliteKernel) -> None:
    _, claim_id, _ = _chain(kernel)
    entity = SqliteCorpusStore(kernel).get(claim_id)
    assert entity is not None
    with pytest.raises(ValidationError, match="append-only"):
        SqliteCorpusStore(kernel).update_payload(claim_id, entity.payload)


def test_citecheck_detects_a_forged_citation_token(kernel: SqliteKernel) -> None:
    import json

    _, claim_id, hypothesis_id = _chain(kernel)
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    entity = SqliteCorpusStore(kernel).get(claim_id)
    assert entity is not None
    payload = dict(entity.payload)
    payload["citation_token"] = "cdeadbeef000"
    with kernel.write_transaction() as conn:
        conn.execute(
            "UPDATE corpus_entities SET payload = ? WHERE id = ?",
            (json.dumps(payload, sort_keys=True), claim_id),
        )
    report = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert not report.ok
    assert any("citation token does not match" in problem for problem in report.problems)


def _offset_map(text: str) -> dict[str, object]:
    return {
        "schema": "lise.fulltext/1",
        "chars": len(text),
        "runs": [[0, len(text), 0, len(text), True]],
        "blocks": [{"locator": "title", "kind": "title", "start": 0, "end": len(text)}],
    }


def test_attach_paper_stores_the_offset_map_artifact(kernel: SqliteKernel, tmp_path: Path) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    text = "Nanometre-scale thermometry in a living cell"
    offset_map = _offset_map(text)

    paper_id = attach_paper(
        kernel,
        _paper(),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
        artifact_map=offset_map,
    )

    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    map_digest = payload["artifact_map_sha256"]
    assert isinstance(map_digest, str) and len(map_digest) == 64
    assert map_digest != payload["artifact_sha256"]
    assert artifacts.has(map_digest)
    assert json.loads(artifacts.get(map_digest)) == offset_map
    assert kernel.get_artifact(map_digest) is not None


def test_offset_map_digest_does_not_depend_on_key_order(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    text = "Text"
    first = attach_paper(
        kernel,
        _paper("First"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
        artifact_map={"schema": "lise.fulltext/1", "chars": 4},
    )
    second = attach_paper(
        kernel,
        _paper("Second"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
        artifact_map={"chars": 4, "schema": "lise.fulltext/1"},
    )
    corpus = SqliteCorpusStore(kernel)
    assert (
        corpus.get(first).payload["artifact_map_sha256"]
        == corpus.get(second).payload["artifact_map_sha256"]
    )


def test_artifact_map_without_text_is_refused(kernel: SqliteKernel, tmp_path: Path) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")

    with pytest.raises(ValidationError, match="artifact_map"):
        attach_paper(
            kernel,
            _paper(),
            session_id="s1",
            artifact_store=artifacts,
            artifact_map=_offset_map("x"),
        )


def test_attach_paper_enriches_a_known_paper_with_the_map(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    first = attach_paper(kernel, _paper(), session_id="s1")
    text = "Full text"

    second = attach_paper(
        kernel,
        _paper(),
        session_id="s2",
        artifact_store=artifacts,
        artifact_text=text,
        artifact_map=_offset_map(text),
    )

    assert first == second
    payload = SqliteCorpusStore(kernel).get(first).payload
    assert payload["artifact_sha256"]
    assert payload["artifact_map_sha256"]


def test_attach_paper_does_not_leak_a_second_artifact_for_a_known_paper(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    first_text = "The first full text."
    paper_id = attach_paper(
        kernel,
        _paper(),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=first_text,
    )
    second_text = "A different text that cannot replace the first."

    again = attach_paper(
        kernel,
        _paper(),
        session_id="s2",
        artifact_store=artifacts,
        artifact_text=second_text,
        artifact_map=_offset_map(second_text),
    )

    assert again == paper_id
    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    from lise.artifacts import normalize_text, sha256_of

    assert payload["artifact_sha256"] == sha256_of(normalize_text(first_text))
    second_digest = sha256_of(normalize_text(second_text))
    assert artifacts.has(second_digest) is False
    assert kernel.get_artifact(second_digest) is None


def test_attach_paper_refuses_to_swap_a_local_papers_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    from lise.artifacts import normalize_text, sha256_of

    artifacts = FileArtifactStore(tmp_path / "artifacts")
    first_text = "The first local text."
    local = Paper(
        title="Local",
        authors=("A",),
        year=2024,
        local_id="case-1",
        source="local_file",
        artifact_sha256=sha256_of(normalize_text(first_text)),
    )
    paper_id = attach_paper(
        kernel, local, session_id="s1", artifact_store=artifacts, artifact_text=first_text
    )
    different = "A different text that must never become this paper's artifact."

    with pytest.raises(ValidationError, match="new local id"):
        attach_paper(
            kernel, local, session_id="s2", artifact_store=artifacts, artifact_text=different
        )

    digest = sha256_of(normalize_text(first_text))
    assert SqliteCorpusStore(kernel).get(paper_id).payload["artifact_sha256"] == digest
    swapped = sha256_of(normalize_text(different))
    assert artifacts.has(swapped) is False
    assert kernel.get_artifact(swapped) is None


def test_attach_paper_derives_a_local_digest_from_its_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    text = "The only text this local paper will ever have."

    paper_id = attach_paper(
        kernel,
        Paper(title="Local", authors=("A",), year=2024, local_id="case-3", source="local_file"),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )

    digest = sha256_of(normalize_text(text))
    payload = SqliteCorpusStore(kernel).get(paper_id).payload
    assert payload["artifact_sha256"] == digest
    assert artifacts.has(digest) is True


def test_a_local_paper_cannot_declare_a_digest_the_store_does_not_hold(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    ghost = Paper(
        title="Ghost",
        authors=("A",),
        year=2024,
        local_id="ghost",
        artifact_sha256="a" * 64,
    )

    with pytest.raises(ValidationError, match="text in the artifact store"):
        attach_paper(kernel, ghost, session_id="s1", artifact_store=artifacts)
    with pytest.raises(ValidationError, match="text in the artifact store"):
        attach_paper(kernel, ghost, session_id="s1")


def test_a_local_paper_refuses_a_conflicting_digest_without_a_text(
    kernel: SqliteKernel, tmp_path: Path
) -> None:
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    text = "The first local text, which must not be replaced."
    digest = sha256_of(normalize_text(text))
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Local",
            authors=("A",),
            year=2024,
            local_id="case-4",
            artifact_sha256=digest,
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )

    with pytest.raises(ValidationError, match="new local id"):
        attach_paper(
            kernel,
            Paper(
                title="Local",
                authors=("A",),
                year=2024,
                local_id="case-4",
                artifact_sha256="b" * 64,
            ),
            session_id="s1",
        )

    again = attach_paper(
        kernel,
        Paper(
            title="Local",
            authors=("A",),
            year=2024,
            local_id="case-4",
            artifact_sha256=digest,
        ),
        session_id="s1",
    )
    assert again == paper_id
    assert SqliteCorpusStore(kernel).get(paper_id).payload["artifact_sha256"] == digest


def test_enrich_leaves_an_owned_arxiv_id_for_a_human_gate(kernel: SqliteKernel) -> None:
    first = attach_paper(
        kernel, Paper(title="A", authors=("A",), year=2024, pmid="1"), session_id="s1"
    )
    arxiv = "2101.00001"
    attach_paper(
        kernel,
        Paper(title="B", authors=("B",), year=2024, pmid="2", arxiv_id=arxiv),
        session_id="s1",
    )

    attach_paper(
        kernel,
        Paper(title="A", authors=("A",), year=2024, pmid="1", arxiv_id=arxiv),
        session_id="s2",
    )

    assert SqliteCorpusStore(kernel).get(first).payload["arxiv_id"] is None
    assert any("arxiv:" + arxiv in row["detail"] for row in kernel.audit_page(10))


class CountingArtifactStore(FileArtifactStore):
    """Counts artifact reads, to pin how often citecheck touches the disk."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.reads = 0

    def get(self, sha256: str) -> str:
        self.reads += 1
        return super().get(sha256)


def test_citecheck_reads_each_paper_artifact_once(kernel: SqliteKernel, tmp_path: Path) -> None:
    artifacts = CountingArtifactStore(tmp_path / "artifacts")
    text = "ROCK inhibition raised phagocytosis in RPE cells. The effect was dose dependent."
    paper_id = attach_paper(
        kernel,
        _paper(),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )
    first = attach_claim(
        kernel,
        Claim(
            "ROCK inhibition raises phagocytosis",
            paper_id,
            "sec:results/p:1",
            text[:30],
            (0, 30),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    second = attach_claim(
        kernel,
        Claim(
            "The effect is dose dependent",
            paper_id,
            "sec:results/p:2",
            text[46:72],
            (46, 72),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    hypothesis = create_hypothesis(kernel, "ROCK inhibition helps RPE", session_id="s1")
    add_evidence(
        kernel,
        hypothesis,
        first,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    add_evidence(
        kernel,
        hypothesis,
        second,
        session_id="s1",
        justification="the claim supports the hypothesis",
    )
    artifacts.reads = 0

    report = citecheck(kernel, hypothesis, artifact_store=artifacts)

    assert report.ok
    assert artifacts.reads == 1


def test_citecheck_flags_a_source_that_is_not_the_claim_paper(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _chain(kernel)
    SqliteCorpusStore(kernel).link(
        hypothesis_id, claim_id, "supports", justification="why", source="not-the-paper"
    )
    check = citecheck(kernel, hypothesis_id, require_artifact=False)
    assert not check.ok
    assert any("source" in problem for problem in check.problems)


_LEGACY_SOURCE_TRIGGER = """CREATE TRIGGER IF NOT EXISTS corpus_links_require_provenance
BEFORE INSERT ON corpus_links
WHEN NEW.justification IS NULL OR trim(NEW.justification) = ''
  OR NEW.source IS NULL OR trim(NEW.source) = ''
BEGIN
  SELECT RAISE(ABORT, 'corpus_links requires non-empty justification and source');
END"""


def _legacy_edge(kernel: SqliteKernel, src: str, dst: str, rel: str) -> None:
    """Insert a pre-v4 edge whose source was never recorded."""
    with kernel.write_transaction() as conn:
        conn.execute("DROP TRIGGER corpus_links_require_provenance")
        conn.execute(
            "INSERT INTO corpus_links (src_id, dst_id, rel, version, confidence, reviewer_id,"
            " run_id, created_at, justification, source, resolve_method, valid_from, valid_to)"
            " VALUES (?, ?, ?, 1, 1.0, 'agent', NULL, '2020-01-01T00:00:00+00:00',"
            " 'legacy quote', NULL, NULL, NULL, NULL)",
            (src, dst, rel),
        )
        conn.execute(_LEGACY_SOURCE_TRIGGER)


def _dated_chain(kernel: SqliteKernel, day: str = "2020-01-01") -> tuple[str, str, str]:
    paper_id = attach_paper(kernel, replace(_paper(), published_at=day), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    hypothesis_id = create_hypothesis(kernel, "Inhibition helps", session_id="s1")
    return paper_id, claim_id, hypothesis_id


def _expire_audit(kernel: SqliteKernel) -> str:
    rows = [row for row in kernel.audit_page(50) if row["action"] == "expire_edges_of"]
    assert rows
    return str(rows[0]["detail"])


def test_link_mention_dates_the_edge_from_the_paper(kernel: SqliteKernel) -> None:
    paper_id, claim_id, _ = _dated_chain(kernel, "2020-03-05")
    node, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    link_mention(kernel, claim_id, node, resolve_method=method, session_id="s1")

    (link,) = kernel.corpus().links_of(claim_id, rel="mentions")
    assert link.source == paper_id
    assert link.valid_from == "2020-03-05"


@pytest.mark.parametrize("published_at", ["", "2026", "in press", "2026-1-1"])
def test_link_mention_with_an_unusable_published_at_has_no_bound(
    kernel: SqliteKernel, published_at: str
) -> None:
    _, claim_id, _ = _dated_chain(kernel, published_at)
    node, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    link_mention(kernel, claim_id, node, resolve_method=method, session_id="s1")

    (link,) = kernel.corpus().links_of(claim_id, rel="mentions")
    assert link.valid_from is None


def test_attach_claim_dates_claim_of_from_the_paper(kernel: SqliteKernel) -> None:
    paper_id, claim_id, _ = _dated_chain(kernel, "2020-02-02")

    (link,) = kernel.corpus().links_of(claim_id, rel="claim_of")
    assert link.dst_id == paper_id
    assert link.valid_from == "2020-02-02"


def test_add_evidence_dates_the_edge_from_the_paper(kernel: SqliteKernel) -> None:
    _, claim_id, hypothesis_id = _dated_chain(kernel, "2020-04-04")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        justification="the claim supports it",
        session_id="s1",
    )

    (link,) = kernel.corpus().links_of(hypothesis_id, rel="supports")
    assert link.valid_from == "2020-04-04"


def test_expire_edges_of_closes_the_papers_edges(kernel: SqliteKernel) -> None:
    paper_id, claim_id, _ = _dated_chain(kernel)
    node, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    link_mention(kernel, claim_id, node, resolve_method=method, session_id="s1")

    closed = expire_edges_of(kernel, paper_id, day="2026-02-01", session_id="s1", run_id="run-x")

    assert closed == 2
    corpus = kernel.corpus()
    for src, dst, rel in (
        (claim_id, paper_id, "claim_of"),
        (claim_id, node, "mentions"),
    ):
        versions = corpus.link_versions(src, dst, rel)
        assert [version.version for version in versions] == [1, 2]
        assert versions[0].valid_from == "2020-01-01"
        assert versions[0].valid_to is None
        assert (versions[1].valid_from, versions[1].valid_to) == ("2020-01-01", "2026-02-01")
    assert len(corpus.links_of(claim_id, as_of="2026-01-31")) == 2
    assert corpus.links_of(claim_id, as_of="2026-02-01") == []
    assert corpus.links_to(paper_id, as_of="2026-02-01") == []
    audit_rows = [row for row in kernel.audit_page(50) if row["action"] == "expire_edges_of"]
    assert len(audit_rows) == 1
    assert audit_rows[0]["run_id"] == "run-x"
    assert "closed 2 edges" in _expire_audit(kernel)


def test_expire_edges_of_closes_the_evidence_edge_it_asserted(kernel: SqliteKernel) -> None:
    paper_id, claim_id, hypothesis_id = _dated_chain(kernel, "2020-04-04")
    add_evidence(
        kernel,
        hypothesis_id,
        claim_id,
        justification="the claim supports it",
        session_id="s1",
    )

    closed = expire_edges_of(kernel, paper_id, day="2026-02-01", session_id="s1")

    assert closed == 2
    versions = kernel.corpus().link_versions(hypothesis_id, claim_id, "supports")
    assert [(version.version, version.valid_to) for version in versions] == [
        (1, None),
        (2, "2026-02-01"),
    ]
    assert kernel.corpus().links_of(hypothesis_id, rel="supports", as_of="2026-02-01") == []


def test_expire_edges_of_refuses_a_day_before_the_paper(kernel: SqliteKernel) -> None:
    paper_id, _, _ = _dated_chain(kernel, "2020-04-04")

    with pytest.raises(ValidationError, match="must not precede"):
        expire_edges_of(kernel, paper_id, day="2019-12-31", session_id="s1")


def test_expire_edges_of_is_idempotent(kernel: SqliteKernel) -> None:
    paper_id, claim_id, _ = _dated_chain(kernel)
    node, method = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    link_mention(kernel, claim_id, node, resolve_method=method, session_id="s1")

    assert expire_edges_of(kernel, paper_id, day="2026-02-01", session_id="s1") == 2
    assert expire_edges_of(kernel, paper_id, day="2026-02-01", session_id="s1") == 0

    versions = kernel.corpus().link_versions(claim_id, node, "mentions")
    assert [version.version for version in versions] == [1, 2]
    assert "closed 0 edges" in _expire_audit(kernel)


def test_expire_edges_of_reports_a_legacy_edge_without_provenance(kernel: SqliteKernel) -> None:
    paper_id, claim_id, _ = _dated_chain(kernel)
    node, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    _legacy_edge(kernel, claim_id, node, "mentions")

    closed = expire_edges_of(kernel, paper_id, day="2026-02-01", session_id="s1")

    assert closed == 1
    detail = _expire_audit(kernel)
    assert "closed 1 edges, skipped 1 without provenance" in detail
    assert f"{claim_id}->{node} mentions" in detail
    (legacy,) = kernel.corpus().link_versions(claim_id, node, "mentions")
    assert legacy.valid_to is None


def test_expire_edges_of_refuses_an_unknown_or_non_paper_id(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="unknown paper"):
        expire_edges_of(kernel, "missing", day="2026-02-01", session_id="s1")

    _, claim_id, _ = _dated_chain(kernel)
    with pytest.raises(ValidationError, match="not a paper"):
        expire_edges_of(kernel, claim_id, day="2026-02-01", session_id="s1")


# --- the citation verdict shared by citecheck and lise.eval ---


def _verdict_pair(
    *,
    paper_id: str = "paper-1",
    quote: str = _QUOTE,
    offsets: object = (0, len(_QUOTE)),
    token: str | None = None,
    retracted: bool = False,
    artifact_sha256: str | None = None,
) -> tuple[CorpusEntity, CorpusEntity]:
    if token is None and isinstance(offsets, (list, tuple)) and len(offsets) == 2:
        token = citation_token(paper_id, (int(offsets[0]), int(offsets[1])), quote)
    claim = CorpusEntity(
        id="c1",
        kind="claim",
        topic_id=None,
        session_id="s1",
        created_at="2026-01-01",
        payload={
            "paper_id": paper_id,
            "quote": quote,
            "quote_offsets": list(offsets) if isinstance(offsets, (list, tuple)) else offsets,
            "citation_token": token or "",
        },
    )
    paper = CorpusEntity(
        id=paper_id,
        kind="paper",
        topic_id=None,
        session_id="s1",
        created_at="2026-01-01",
        payload={
            "is_retracted": retracted,
            "retraction_checked_at": "2026-01-01T00:00:00Z" if retracted else None,
            "artifact_sha256": artifact_sha256,
        },
    )
    return claim, paper


def test_citation_outcomes_is_a_closed_vocabulary() -> None:
    assert CITATION_OUTCOMES == (
        "verified",
        "unknown_paper",
        "retracted_paper",
        "token_mismatch",
        "offset_mismatch",
        "no_artifact_declared",
        "artifact_unchecked",
        "artifact_missing",
        "artifact_digest_mismatch",
    )


def _checked_pair(
    **kwargs: object,
) -> tuple[CorpusEntity, CorpusEntity, InMemoryArtifactStore]:
    """A claim whose paper really carries the text the quote was read from."""
    store = InMemoryArtifactStore()
    reference = store.put(normalize_text(_QUOTE))
    claim, paper = _verdict_pair(artifact_sha256=reference.sha256, **kwargs)  # type: ignore[arg-type]
    return claim, paper, store


def test_citation_outcome_verified_claim() -> None:
    claim, paper, store = _checked_pair()

    assert citation_outcome(claim, paper, artifact_store=store) == ("verified", ())


def test_citation_outcome_unknown_paper() -> None:
    claim, _ = _verdict_pair()
    other = CorpusEntity("p2", "hypothesis", None, "s1", "2026-01-01", {})

    assert citation_outcome(claim, None) == (
        "unknown_paper",
        ("claim c1 cites unknown paper paper-1",),
    )
    assert citation_outcome(claim, other) == (
        "unknown_paper",
        ("claim c1 cites unknown paper paper-1",),
    )
    assert citation_outcome(claim, None, label="evidence") == (
        "unknown_paper",
        ("evidence c1 cites unknown paper paper-1",),
    )


def test_citation_outcome_retracted_paper() -> None:
    claim, paper, store = _checked_pair(retracted=True)

    assert citation_outcome(claim, paper, artifact_store=store) == (
        "retracted_paper",
        ("claim c1 cites retracted paper paper-1",),
    )


def test_citation_outcome_forged_token() -> None:
    claim, paper, store = _checked_pair(token="cdeadbeef000")

    assert citation_outcome(claim, paper, artifact_store=store) == (
        "token_mismatch",
        ("claim c1 citation token does not match its span",),
    )


def test_citation_outcome_shifted_offsets() -> None:
    claim, paper, store = _checked_pair()
    shifted = replace(claim, payload={**claim.payload, "quote_offsets": [1, len(_QUOTE) + 1]})

    outcome, problems = citation_outcome(shifted, paper, artifact_store=store)

    assert outcome == "token_mismatch"
    # A shifted span is both a forged token and a span that no longer fits the
    # text: the reader gets both facts, not the first one.
    assert problems[0] == "claim c1 citation token does not match its span"
    assert "is outside the artifact" in problems[1]


def test_citation_outcome_missing_offsets() -> None:
    claim, paper, store = _checked_pair(offsets=None, token="cfixedtoken")

    assert citation_outcome(claim, paper, artifact_store=store) == (
        "offset_mismatch",
        ("claim c1 has no quote offsets",),
    )


def test_citation_outcome_refuses_a_metadata_only_paper_by_default() -> None:
    claim, paper = _verdict_pair()

    assert citation_outcome(claim, paper) == (
        "no_artifact_declared",
        (
            "claim c1 cites paper paper-1 without an artifact:"
            " the quote was never checked against the text",
        ),
    )
    # Reading an inherited corpus is the one documented relaxation: the quote is
    # not proven, the corpus is merely still readable.
    assert citation_outcome(claim, paper, require_artifact=False) == ("verified", ())


def test_evidence_tier_separates_full_text_from_metadata_only() -> None:
    _, full_text, _ = _checked_pair()
    _, bare = _verdict_pair()

    assert evidence_tier(full_text) == "full_text"
    assert evidence_tier(bare) == "metadata_only"


def test_attach_claim_refuses_a_metadata_only_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")

    with pytest.raises(
        ValidationError, match="is metadata_only: a claim needs a verified artifact"
    ):
        attach_claim(kernel, _claim(paper_id), session_id="s1")

    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    assert kernel.corpus().get(claim_id).kind == "claim"


def test_citation_outcome_artifact_store_not_passed() -> None:
    sha = sha256_of(normalize_text(_QUOTE))
    claim, paper = _verdict_pair(artifact_sha256=sha)

    assert citation_outcome(claim, paper) == (
        "artifact_unchecked",
        (f"claim c1 cites paper paper-1 whose artifact {sha} was not checked",),
    )


def test_citation_outcome_missing_artifact() -> None:
    sha = sha256_of(normalize_text(_QUOTE))
    claim, paper = _verdict_pair(artifact_sha256=sha)

    assert citation_outcome(claim, paper, artifact_store=InMemoryArtifactStore()) == (
        "artifact_missing",
        (f"claim c1 artifact {sha} is missing",),
    )


def test_citation_outcome_corrupted_artifact_fails_closed(tmp_path: Path) -> None:
    """A file damaged on disk is not a verified citation and must not crash."""
    store = FileArtifactStore(tmp_path / "artifacts")
    reference = store.put(_QUOTE)
    path = store.root / reference.sha256[:2] / f"{reference.sha256}.txt.gz"
    packed = path.read_bytes()
    path.write_bytes(packed[:10] + b"\xff" * 20 + packed[-8:])
    claim, paper = _verdict_pair(artifact_sha256=reference.sha256)

    assert citation_outcome(claim, paper, artifact_store=store) == (
        "artifact_missing",
        (f"claim c1 artifact {reference.sha256} is missing",),
    )


def test_citation_outcome_digest_mismatch(tmp_path: Path) -> None:
    store = FileArtifactStore(tmp_path / "artifacts")
    reference = store.put(_QUOTE + " and more")
    # A store whose bytes do not hash to the digest they are filed under: the
    # file is replaced with a valid artifact of another text.
    decoy = InMemoryArtifactStore().put("a different text")
    path = store.root / reference.sha256[:2] / f"{reference.sha256}.txt.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write("a different text")
    assert decoy.sha256 != reference.sha256
    claim, paper = _verdict_pair(artifact_sha256=reference.sha256)

    outcome, problems = citation_outcome(claim, paper, artifact_store=store)

    assert outcome == "artifact_digest_mismatch"
    assert any("does not hash to its sha256 digest" in problem for problem in problems)
    assert any("quote does not match artifact" in problem for problem in problems)


def test_citation_outcome_quote_mismatch() -> None:
    store = InMemoryArtifactStore()
    reference = store.put("X" * len(_QUOTE))
    claim, paper = _verdict_pair(artifact_sha256=reference.sha256)

    assert citation_outcome(claim, paper, artifact_store=store) == (
        "offset_mismatch",
        (
            f"claim c1 quote does not match artifact {reference.sha256}:"
            f" span (0, {len(_QUOTE)}) of the artifact does not read {_QUOTE!r}",
        ),
    )


def test_citation_outcome_shares_one_artifact_read(tmp_path: Path) -> None:
    store = CountingArtifactStore(tmp_path / "artifacts")
    reference = store.put(_QUOTE)
    claim, paper = _verdict_pair(artifact_sha256=reference.sha256)
    cache: dict[str, tuple[str, str] | None] = {}

    first = citation_outcome(claim, paper, artifact_store=store, text_cache=cache)
    second = citation_outcome(
        replace(claim, id="c2"), paper, artifact_store=store, text_cache=cache
    )

    assert first == second == ("verified", ())
    assert store.reads == 1


def test_expire_edges_of_refuses_a_malformed_day(kernel: SqliteKernel) -> None:
    paper_id, _, _ = _dated_chain(kernel)
    with pytest.raises(ValidationError, match="day"):
        expire_edges_of(kernel, paper_id, day="2026-1-1", session_id="s1")
