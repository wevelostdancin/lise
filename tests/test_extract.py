"""Tests for deterministic mention extraction over claim quotes."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.extract import (
    MIN_MENTION_NAME_CHARS,
    BatchReport,
    ExtractBatch,
    MentionRequest,
    MentionScope,
    apply_extract_batch,
    extract_mentions,
    load_extract_batch,
    parse_extract_batch,
)
from lise.kernel import SqliteKernel
from lise.models import Claim, EntityNode, Paper, ValidationError, canonical_payload
from lise.service import attach_claim, attach_entity, attach_paper, link_mention
from lise.store import SqliteCorpusStore
from lise.topics import create_topic

_QUOTE = "ROCK inhibition raised phagocytosis in TP53-mutant cells"


def _paper(pmid: str = "pmid-1") -> Paper:
    return Paper(title="Paper", authors=("Doe J",), year=2026, pmid=pmid)


def _claim(paper_id: str, quote: str = _QUOTE) -> Claim:
    return Claim(
        text="ROCK inhibition raises phagocytosis",
        paper_id=paper_id,
        locator="p.3:fig2",
        quote=quote,
        quote_offsets=(0, len(quote)),
    )


def _mention_targets(kernel: SqliteKernel, claim_id: str) -> set[str]:
    return {link.dst_id for link in kernel.corpus().links_of(claim_id, rel="mentions")}


def test_extract_mentions_matches_labels_and_aliases(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    tp53, _ = attach_entity(
        kernel, EntityNode(type="gene", label="TP53", aliases=("p53",)), session_id="s1"
    )
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-1")

    assert _mention_targets(kernel, claim_id) == {tp53, rock}
    assert (report.claims_scanned, report.mentions_written, report.mentions_existing) == (1, 2, 0)
    links = kernel.corpus().links_of(claim_id, rel="mentions")
    assert {link.justification for link in links} == {_QUOTE}
    assert {link.source for link in links} == {paper_id}
    assert {link.resolve_method for link in links} == {"alias"}
    assert {link.run_id for link in links} == {"run-1"}


def test_extract_mentions_refuses_substrings_and_short_aliases(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel,
        _claim(paper_id, quote="IL6R signaling and IL-6 in TP53A cells"),
        session_id="s1",
        require_artifact=False,
    )
    attach_entity(kernel, EntityNode(type="gene", label="IL6"), session_id="s1")
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    short, _ = attach_entity(
        kernel, EntityNode(type="protein", label="interleukin", aliases=("IL",)), session_id="s1"
    )

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.mentions_written == 0
    assert report.skipped == ()
    assert short not in _mention_targets(kernel, claim_id)
    assert MIN_MENTION_NAME_CHARS == 3


def test_extract_mentions_prefers_the_longest_bounded_name(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel,
        _claim(paper_id, quote="IL-6R binds IL-6 but TP53 stays TP53"),
        session_id="s1",
        require_artifact=False,
    )
    il6, _ = attach_entity(kernel, EntityNode(type="protein", label="IL-6"), session_id="s1")
    il6r, _ = attach_entity(kernel, EntityNode(type="protein", label="IL-6R"), session_id="s1")
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    p53, _ = attach_entity(kernel, EntityNode(type="gene", label="P53"), session_id="s1")

    extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == {il6, il6r, tp53}
    assert p53 not in _mention_targets(kernel, claim_id)


def test_a_name_shared_by_two_types_is_a_human_gate(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(
        kernel, _claim(paper_id, quote="TP53 is discussed"), session_id="s1", require_artifact=False
    )
    gene, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    disease, _ = attach_entity(kernel, EntityNode(type="disease", label="TP53"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.mentions_written == 0
    assert report.ambiguous == (
        {
            "claim_id": claim_id,
            "name": "tp53",
            "candidates": list(sorted((gene, disease))),
        },
    )


def test_extract_mentions_is_idempotent_across_runs(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    first = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-1")
    second = extract_mentions(kernel, MentionScope(session_id="s1"), run_id="run-2")

    assert (first.mentions_written, first.mentions_existing) == (1, 0)
    assert (second.mentions_written, second.mentions_existing) == (0, 1)
    versions = kernel.corpus().link_versions(claim_id, tp53, "mentions")
    assert [link.version for link in versions] == [1]
    assert versions[0].run_id == "run-1"
    actions = [row["action"] for row in kernel.audit_page(20)]
    assert actions.count("extract_mentions") == 2


def test_extract_mentions_skips_a_retracted_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    retracted = canonical_payload(
        "paper",
        asdict(replace(_paper(), is_retracted=True, retraction_checked_at="2026-02-01T00:00:00Z")),
    )
    SqliteCorpusStore(kernel).update_payload(paper_id, retracted)

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == set()
    assert report.claims_scanned == 1
    assert report.skipped == ({"claim_id": claim_id, "reason": "retracted paper"},)


def test_extract_mentions_does_not_leak_across_scopes(kernel: SqliteKernel) -> None:
    first_paper = attach_paper(kernel, _paper("pmid-1"), session_id="s1")
    first_claim = attach_claim(kernel, _claim(first_paper), session_id="s1", require_artifact=False)
    second_paper = attach_paper(kernel, _paper("pmid-2"), session_id="s2")
    second_claim = attach_claim(
        kernel, _claim(second_paper), session_id="s2", require_artifact=False
    )
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, first_claim) != set()
    assert _mention_targets(kernel, second_claim) == set()
    assert report.claims_scanned == 1


def test_extract_mentions_covers_a_synthetic_corpus(kernel: SqliteKernel) -> None:
    paper = attach_paper(kernel, _paper(), session_id="s1")
    first = attach_claim(
        kernel, _claim(paper, quote="TP53 and ROCK"), session_id="s1", require_artifact=False
    )
    second = attach_claim(
        kernel, _claim(paper, quote="ROCK only"), session_id="s1", require_artifact=False
    )
    third = attach_claim(
        kernel, _claim(paper, quote="nothing here"), session_id="s1", require_artifact=False
    )
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert report.claims_scanned == 3
    assert report.mentions_written == 3
    assert _mention_targets(kernel, first) == {tp53, rock}
    assert _mention_targets(kernel, second) == {rock}
    assert _mention_targets(kernel, third) == set()


def test_mention_scope_refuses_two_scopes(kernel: SqliteKernel) -> None:
    with pytest.raises(ValidationError, match="one scope"):
        MentionScope(session_id="s1", topic_id="t1")


def _batch_payload(paper_id: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": 1,
        "session_id": "s1",
        "run_id": "run-1",
        "lineage": {"agent": "extractor"},
        "claims": [
            {
                "text": "ROCK inhibition raises phagocytosis",
                "paper_id": paper_id,
                "locator": "p.3:fig2",
                "quote": _QUOTE,
                "quote_offsets": [0, len(_QUOTE)],
            }
        ],
        "entities": [{"type": "gene", "label": "TP53", "source": "extractor"}],
        "mentions": [{"claim": 0, "entity": 0}],
    }
    payload.update(overrides)
    return payload


def test_extract_batch_as_dict_round_trips() -> None:
    payload = _batch_payload(
        "paper-1",
        topic_id="t1",
        lineage={"agent": "extractor", "model": "m", "prompt_version": "", "tool": "t"},
        mentions=[{"claim": 0, "entity": 0, "resolve_method": "label", "confidence": 0.75}],
    )
    batch = parse_extract_batch(payload)

    data = batch.as_dict()

    assert data["version"] == 1
    assert data["lineage"] == {"agent": "extractor", "model": "m", "tool": "t"}
    assert data["mentions"] == [
        {"claim": 0, "entity": 0, "resolve_method": "label", "confidence": 0.75}
    ]
    assert parse_extract_batch(data) == batch


def test_apply_extract_batch_creates_claims_entities_and_mentions(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    batch = parse_extract_batch(_batch_payload(paper_id))

    report = apply_extract_batch(kernel, batch, require_artifact=False)

    assert isinstance(report, BatchReport)
    assert len(report.claims) == 1 and len(report.entities) == 1
    assert report.mentions_written == 1
    claim = kernel.corpus().get(report.claims[0])
    assert claim is not None and claim.kind == "claim"
    assert claim.payload["facets"] is None
    assert claim.payload["lineage"]["run_id"] == "run-1"
    assert claim.payload["lineage"]["agent"] == "extractor"
    assert _mention_targets(kernel, report.claims[0]) == {report.entities[0]}
    assert report.as_dict()["mentions_existing"] == 0


def test_a_failed_batch_rolls_back_every_claim(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    payload = _batch_payload(paper_id)
    payload["claims"].append(
        {
            "text": "orphan",
            "paper_id": "missing-paper",
            "locator": "p.1",
            "quote": "orphan quote",
            "quote_offsets": [0, 12],
        }
    )
    batch = parse_extract_batch(payload)
    before = (kernel.corpus().count(kind="claim"), kernel.corpus().count(kind="entity"))

    with pytest.raises(ValidationError, match="unknown paper"):
        apply_extract_batch(kernel, batch, require_artifact=False)

    assert (kernel.corpus().count(kind="claim"), kernel.corpus().count(kind="entity")) == before
    assert [row["action"] for row in kernel.audit_page(20)].count("extract_batch") == 0


def test_a_failed_batch_rolls_back_every_entity(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    payload = _batch_payload(paper_id)
    payload["entities"] = [
        {"type": "gene", "label": "TP53", "source": "extractor"},
        {"type": "gene", "label": "BRCA1", "aliases": ["tp53"], "source": "extractor"},
    ]
    payload["mentions"] = []
    batch = parse_extract_batch(payload)
    before = kernel.corpus().count(kind="entity")

    with pytest.raises(ValidationError):
        apply_extract_batch(kernel, batch, require_artifact=False)

    assert kernel.corpus().count(kind="entity") == before


def test_a_batch_does_not_version_an_existing_mention(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    first = apply_extract_batch(
        kernel, parse_extract_batch(_batch_payload(paper_id)), require_artifact=False
    )
    second = apply_extract_batch(
        kernel,
        parse_extract_batch(_batch_payload(paper_id, run_id="run-2")),
        require_artifact=False,
    )
    assert (first.mentions_written, first.mentions_existing) == (1, 0)
    assert (second.mentions_written, second.mentions_existing) == (0, 1)
    assert len(kernel.corpus().link_versions(first.claims[0], first.entities[0], "mentions")) == 1


def test_parse_extract_batch_refuses_unknown_keys_and_bad_indices() -> None:
    with pytest.raises(ValidationError, match="unknown key"):
        parse_extract_batch(
            {
                "version": 1,
                "session_id": "s1",
                "claims": [],
                "entities": [],
                "mentions": [],
                "extra": 1,
            }
        )
    out_of_range = _batch_payload("paper-1", entities=[], mentions=[{"claim": 0, "entity": 0}])
    with pytest.raises(ValidationError, match="entity index"):
        parse_extract_batch(out_of_range)
    duplicate = _batch_payload("paper-1")
    duplicate["mentions"] = [{"claim": 0, "entity": 0}, {"claim": 0, "entity": 0}]
    with pytest.raises(ValidationError, match="duplicate"):
        parse_extract_batch(duplicate)


def test_load_extract_batch_reads_a_json_file(tmp_path: Path) -> None:
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(_batch_payload("paper-1")), encoding="utf-8")
    batch = load_extract_batch(path)
    assert isinstance(batch, ExtractBatch)
    assert batch.mentions == (MentionRequest(claim_index=0, entity_index=0),)


def test_extract_mentions_preserves_an_existing_manual_edge(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim_id = attach_claim(kernel, _claim(paper_id), session_id="s1", require_artifact=False)
    tp53, _ = attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    link_mention(
        kernel,
        claim_id,
        tp53,
        resolve_method="manual",
        justification="curated by a human",
        confidence=0.7,
        session_id="s1",
    )

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert (report.mentions_written, report.mentions_existing) == (0, 1)
    (version,) = kernel.corpus().link_versions(claim_id, tp53, "mentions")
    assert version.version == 1
    assert version.resolve_method == "manual"
    assert version.justification == "curated by a human"
    assert version.confidence == 0.7


def test_extract_mentions_supports_paper_topic_and_whole_corpus_scopes(
    kernel: SqliteKernel,
) -> None:
    paper = attach_paper(kernel, _paper("pmid-1"), session_id="s1")
    claim = attach_claim(kernel, _claim(paper), session_id="s1", require_artifact=False)
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    topic = create_topic(kernel, "Topic")
    topic_paper = attach_paper(kernel, _paper("pmid-2"), session_id="s2", topic_id=topic.id)
    topic_claim = attach_claim(
        kernel, _claim(topic_paper), session_id="s2", topic_id=topic.id, require_artifact=False
    )

    paper_report = extract_mentions(kernel, MentionScope(paper_id=paper))
    assert paper_report.claims_scanned == 1
    assert _mention_targets(kernel, claim) != set()

    topic_report = extract_mentions(kernel, MentionScope(topic_id=topic.id))
    assert topic_report.claims_scanned == 1
    assert _mention_targets(kernel, topic_claim) != set()

    all_report = extract_mentions(kernel, MentionScope())
    assert all_report.claims_scanned == 2
    assert all_report.mentions_written == 0
    assert all_report.mentions_existing == 2

    with pytest.raises(ValidationError, match="unknown paper"):
        extract_mentions(kernel, MentionScope(paper_id="missing"))


def test_extract_mentions_pages_across_batches(
    kernel: SqliteKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = attach_paper(kernel, _paper(), session_id="s1")
    claims = [
        attach_claim(
            kernel,
            _claim(paper, quote=f"TP53 number {index}"),
            session_id="s1",
            require_artifact=False,
        )
        for index in range(5)
    ]
    attach_entity(kernel, EntityNode(type="gene", label="TP53"), session_id="s1")
    monkeypatch.setattr("lise.extract._PAGE_SIZE", 2)

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert report.claims_scanned == 5
    assert report.mentions_written == 5
    assert all(_mention_targets(kernel, claim_id) for claim_id in claims)


def test_extract_mentions_handles_punctuation_edged_names(kernel: SqliteKernel) -> None:
    paper = attach_paper(kernel, _paper(), session_id="s1")
    claim = attach_claim(
        kernel,
        _claim(paper, quote="CD4+ T cells and xCD4+ noise"),
        session_id="s1",
        require_artifact=False,
    )
    cd4, _ = attach_entity(kernel, EntityNode(type="cell_type", label="CD4+"), session_id="s1")

    extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim) == {cd4}


def test_an_ambiguous_longer_name_shadows_a_shorter_prefix(kernel: SqliteKernel) -> None:
    paper = attach_paper(kernel, _paper(), session_id="s1")
    claim = attach_claim(
        kernel,
        _claim(paper, quote="ROCK pathway activation"),
        session_id="s1",
        require_artifact=False,
    )
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")
    protein, _ = attach_entity(
        kernel, EntityNode(type="protein", label="ROCK pathway"), session_id="s1"
    )
    pathway, _ = attach_entity(
        kernel, EntityNode(type="pathway", label="ROCK pathway"), session_id="s1"
    )

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim) == set()
    assert report.ambiguous == (
        {
            "claim_id": claim,
            "name": "rock pathway",
            "candidates": sorted((protein, pathway)),
        },
    )
    assert rock not in _mention_targets(kernel, claim)


def test_apply_extract_batch_verifies_quotes_against_an_artifact(kernel: SqliteKernel) -> None:
    artifacts = InMemoryArtifactStore()
    text = "TP53 rises under ROCK inhibition"
    paper_id = attach_paper(
        kernel, _paper(), session_id="s1", artifact_store=artifacts, artifact_text=text
    )
    payload = _batch_payload(paper_id)
    payload["claims"][0]["text"] = "TP53 rises"
    payload["claims"][0]["quote"] = text
    payload["claims"][0]["quote_offsets"] = [0, len(text)]
    batch = parse_extract_batch(payload)

    with pytest.raises(ValidationError, match="artifact"):
        apply_extract_batch(kernel, batch, require_artifact=False)

    report = apply_extract_batch(kernel, batch, artifact_store=artifacts)
    assert report.mentions_written == 1


def test_apply_extract_batch_dates_mentions_from_the_paper(kernel: SqliteKernel) -> None:
    paper_id = attach_paper(kernel, replace(_paper(), published_at="2020-05-06"), session_id="s1")
    report = apply_extract_batch(
        kernel, parse_extract_batch(_batch_payload(paper_id)), require_artifact=False
    )

    links = kernel.corpus().links_of(report.claims[0], rel="mentions")
    assert len(links) == 1
    assert links[0].source == paper_id
    assert links[0].valid_from == "2020-05-06"


def test_extract_mentions_reads_facets_without_duplicating_the_quote(
    kernel: SqliteKernel,
) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    claim = replace(
        _claim(paper_id),
        facets={
            "system": "C57BL/6 mice",
            "intervention": "ROCK + rapamycin",
            "outcome": "tumor growth",
            "direction": "decrease",
            "study_type": "in_vivo",
        },
    )
    claim_id = attach_claim(kernel, claim, session_id="s1", require_artifact=False)
    rock, _ = attach_entity(kernel, EntityNode(type="chemical", label="ROCK"), session_id="s1")
    rapamycin, _ = attach_entity(
        kernel, EntityNode(type="chemical", label="rapamycin"), session_id="s1"
    )

    report = extract_mentions(kernel, MentionScope(session_id="s1"))

    assert _mention_targets(kernel, claim_id) == {rock, rapamycin}
    links = {link.dst_id: link for link in kernel.corpus().links_of(claim_id, rel="mentions")}
    assert links[rock].resolve_method == "alias"
    assert links[rapamycin].resolve_method == "facet"
    assert (report.mentions_written, report.mentions_existing) == (2, 0)
