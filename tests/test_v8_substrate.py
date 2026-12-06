"""Schema v8 substrate: claim index, coverage ledger, block index, StudyContext."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.claimcheck import (
    CLAIM_CHECK_PROMPT_VERSION,
    EXTENDED_CLAIM_CHECK_PROMPT_VERSION,
    EXTENDED_VERDICTS,
    VERDICTS,
    build_claim_check_prompt,
    check_claim,
    parse_claim_check,
)
from lise.extractor import ExtractionPrompt, RawExtraction, compile_extract_batch
from lise.kernel import MIGRATIONS, SCHEMA_VERSION, SqliteKernel
from lise.models import (
    Claim,
    Paper,
    StudyContext,
    ValidationError,
    canonical_payload,
)
from lise.resolve import contradiction_matrix
from lise.service import (
    REL_CONTEXT_PAPER,
    add_evidence,
    attach_claim,
    attach_context,
    attach_paper,
    create_hypothesis,
)
from lise.store import CoverageRecord

TEXT = (
    "The ketogenic diet (KD) was compared with standard chow (SD).\n"
    "KD reduced tumour volume at day 20 (p=0.01).\n"
    "At the endpoint the volumes did not differ.\n"
)


@pytest.fixture
def artifacts() -> InMemoryArtifactStore:
    return InMemoryArtifactStore()


def _paper(artifacts: InMemoryArtifactStore, text: str = TEXT) -> tuple[SqliteKernel, str]:
    kernel = SqliteKernel(":memory:")
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Keto",
            authors=("A",),
            year=2020,
            local_id="keto-1",
            source="manual",
            allowed_use="open",
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )
    return kernel, paper_id


def _offset(text: str, quote: str) -> tuple[int, int]:
    start = text.index(quote)
    return start, start + len(quote)


def test_schema_version_reaches_nine() -> None:
    assert SCHEMA_VERSION >= 12
    assert 8 in MIGRATIONS
    assert 9 in MIGRATIONS


def test_v7_database_migrates_and_backfills_the_claim_index(tmp_path: Path) -> None:
    path = tmp_path / "v7.db"
    with SqliteKernel(path) as kernel:
        corpus = kernel.corpus()
        paper_id = corpus.add_entity(
            "paper",
            canonical_payload(
                "paper",
                {
                    "title": "P",
                    "authors": ["A"],
                    "year": 2020,
                    "doi": "10.1000/p1",
                    "source": "manual",
                    "allowed_use": "open",
                },
            ),
            session_id="s1",
        )
        corpus.add_entity(
            "claim",
            canonical_payload(
                "claim",
                {
                    "text": "KD slows growth",
                    "paper_id": paper_id,
                    "locator": "Results",
                    "quote": "KD slowed growth",
                    "quote_offsets": [0, 16],
                    "facets": {"direction": "decrease", "outcome_class": "tumor_burden"},
                },
            ),
            session_id="s1",
        )
    conn = sqlite3.connect(path)
    for table in (
        "paper_blocks_fts",
        "paper_blocks",
        "paper_coverage",
        "claim_index",
        "corpus_meta",
    ):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    for trigger in (
        "paper_blocks_fts_ai",
        "paper_blocks_fts_ad",
        "paper_blocks_fts_au",
        "claim_index_ai",
        "claim_index_ad",
        "claim_index_au",
    ):
        conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    conn.execute("ALTER TABLE corpus_topics DROP COLUMN domain")
    conn.execute("UPDATE schema_meta SET version = 7")
    conn.commit()
    conn.close()
    with SqliteKernel(path) as kernel:
        assert kernel.schema_version == SCHEMA_VERSION
        with kernel.locked() as con:
            rows = con.execute("SELECT claim_id, outcome_class FROM claim_index").fetchall()
    assert len(rows) == 1
    assert rows[0]["outcome_class"] == "tumor_burden"


def test_claim_index_follows_inserts_and_updates() -> None:
    kernel = SqliteKernel(":memory:")
    corpus = kernel.corpus()
    paper_id = corpus.add_entity(
        "paper",
        canonical_payload(
            "paper",
            {
                "title": "P",
                "authors": ["A"],
                "year": 2020,
                "doi": "10.1000/p1",
                "source": "manual",
                "allowed_use": "open",
            },
        ),
        session_id="s1",
    )
    claim_id = corpus.add_entity(
        "claim",
        canonical_payload(
            "claim",
            {
                "text": "t",
                "paper_id": paper_id,
                "locator": "R",
                "quote": "q",
                "quote_offsets": [0, 1],
                "facets": {
                    "direction": "increase",
                    "outcome_class": "glucose",
                    "study_type": "rct",
                },
            },
        ),
        session_id="s1",
    )
    ids = corpus.claim_ids_for_cluster(outcome_class="glucose")
    assert ids == [claim_id]
    assert corpus.claim_ids_for_cluster(outcome_class="survival") == []


def test_coverage_ledger_round_trip() -> None:
    kernel, paper_id = _paper(InMemoryArtifactStore())
    corpus = kernel.corpus()
    entry = CoverageRecord(
        paper_id=paper_id,
        artifact_sha256="a" * 64,
        pass_kind="abstract_triage",
        scope_key="*",
        claims_written=3,
        truncated=True,
        omitted_locators=("sec:2",),
        model="m",
    )
    corpus.record_coverage(entry)
    found = corpus.coverage_of_many([paper_id, "missing"])
    assert len(found[paper_id]) == 1
    assert found[paper_id][0].claims_written == 3
    assert found[paper_id][0].truncated is True
    assert found[paper_id][0].omitted_locators == ("sec:2",)
    assert found["missing"] == []


def test_block_index_and_fts_search() -> None:
    artifacts = InMemoryArtifactStore()
    kernel = SqliteKernel(":memory:")
    blocks = [
        {"locator": "sec:results/p:2", "kind": "paragraph", "start": 60, "end": 105},
        {"locator": "sec:results/p:3", "kind": "paragraph", "start": 106, "end": 149},
    ]
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Keto",
            authors=("A",),
            year=2020,
            local_id="keto-2",
            source="manual",
            allowed_use="open",
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
        artifact_map={"blocks": blocks},
    )
    corpus = kernel.corpus()
    hits = corpus.search_paper_blocks("volume")
    assert hits and hits[0].paper_id == paper_id
    assert hits[0].locator.startswith("sec:")
    assert (
        TEXT[hits[0].start : hits[0].end] == hits[0].snippet.replace("[", "").replace("]", "")
        or "volume" in TEXT[hits[0].start : hits[0].end]
    )
    with pytest.raises(ValidationError):
        corpus.search_paper_blocks("   ")


def test_entity_names_epoch_advances() -> None:
    kernel, _paper_id = _paper(InMemoryArtifactStore())
    corpus = kernel.corpus()
    before = corpus.entity_names_epoch()
    corpus.add_entity(
        "entity",
        canonical_payload(
            "entity", {"type": "chemical", "label": "glucose", "aliases": [], "source": "manual"}
        ),
        session_id="s1",
    )
    assert corpus.entity_names_epoch() > before


def test_attach_context_verifies_its_quote() -> None:
    artifacts = InMemoryArtifactStore()
    kernel, paper_id = _paper(artifacts)
    quote = "The ketogenic diet (KD) was compared with standard chow (SD)."
    context = StudyContext(
        paper_id=paper_id,
        name="arm_kd",
        system="C57BL/6 mice",
        study_type="in_vivo",
        intervention="ketogenic diet",
        comparator="standard chow",
        locator="Methods",
        quote=quote,
        quote_offsets=_offset(TEXT, quote),
        pitfalls=("small n",),
    )
    context_id = attach_context(kernel, context, session_id="s1", artifact_store=artifacts)
    links = kernel.corpus().links_of(context_id, rel=REL_CONTEXT_PAPER)
    assert [link.dst_id for link in links] == [paper_id]
    bad = StudyContext(
        paper_id=paper_id,
        name="arm_bad",
        system="mice",
        study_type="in_vivo",
        intervention="x",
        locator="Methods",
        quote="not in the text",
        quote_offsets=(0, 15),
    )
    with pytest.raises(ValidationError):
        attach_context(kernel, bad, session_id="s1", artifact_store=artifacts)


def test_claim_links_to_its_context() -> None:
    artifacts = InMemoryArtifactStore()
    kernel, paper_id = _paper(artifacts)
    context_quote = "The ketogenic diet (KD) was compared with standard chow (SD)."
    context_id = attach_context(
        kernel,
        StudyContext(
            paper_id=paper_id,
            name="arm_kd",
            system="mice",
            study_type="in_vivo",
            intervention="KD",
            locator="Methods",
            quote=context_quote,
            quote_offsets=_offset(TEXT, context_quote),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    start, end = _offset(TEXT, "KD reduced tumour volume")
    quote = "KD reduced tumour volume"
    claim = Claim(
        text="KD reduces tumour volume",
        paper_id=paper_id,
        locator="Results",
        quote=quote,
        quote_offsets=(start, end),
        facets={
            "system": "mice",
            "intervention": "KD",
            "outcome": "tumour volume",
            "direction": "decrease",
            "study_type": "in_vivo",
        },
        context_id=context_id,
        evidence_tier="table",
        effect_metric="-31% (p=0.01)",
    )
    claim_id = attach_claim(kernel, claim, session_id="s1", artifact_store=artifacts)
    links = kernel.corpus().links_of(claim_id)
    assert [link.dst_id for link in links if link.rel == "in_context"] == [context_id]


def test_claim_context_of_another_paper_is_refused() -> None:
    artifacts = InMemoryArtifactStore()
    kernel, paper_id = _paper(artifacts)
    quote = "The ketogenic diet (KD) was compared with standard chow (SD)."
    attach_context(
        kernel,
        StudyContext(
            paper_id=paper_id,
            name="arm_kd",
            system="mice",
            study_type="in_vivo",
            intervention="KD",
            locator="Methods",
            quote=quote,
            quote_offsets=_offset(TEXT, quote),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    other = Claim(
        text="unrelated",
        paper_id=paper_id,
        locator="Results",
        quote="KD reduced tumour volume",
        quote_offsets=(
            _offset(TEXT, "KD reduced tumour volume")[0],
            _offset(TEXT, "KD reduced tumour volume")[1],
        ),
        context_id="0" * 32,
    )
    with pytest.raises(ValidationError):
        attach_claim(kernel, other, session_id="s1", artifact_store=artifacts)


def test_dosage_axis_explains_divergence() -> None:
    kernel = SqliteKernel(":memory:")
    corpus = kernel.corpus()
    paper_id = corpus.add_entity(
        "paper",
        canonical_payload(
            "paper",
            {
                "title": "P",
                "authors": ["A"],
                "year": 2020,
                "doi": "10.1000/p1",
                "source": "manual",
                "allowed_use": "open",
            },
        ),
        session_id="s1",
    )
    hypothesis = create_hypothesis(kernel, "Does X help?", session_id="s1")
    base = {
        "system": "mice",
        "intervention": "compound X",
        "outcome": "tumour volume",
        "outcome_class": "tumor_burden",
        "study_type": "in_vivo",
    }
    directions = ("decrease", "increase")
    dosages = ("10 nM", "50 uM")
    for direction, dosage, quote in zip(directions, dosages, ("q1", "q2"), strict=False):
        claim_id = corpus.add_entity(
            "claim",
            canonical_payload(
                "claim",
                {
                    "text": f"{direction} at {dosage}",
                    "paper_id": paper_id,
                    "locator": "Results",
                    "quote": quote,
                    "quote_offsets": [0, len(quote)],
                    "facets": {**base, "direction": direction, "dosage": dosage},
                },
            ),
            session_id="s1",
        )
        add_evidence(kernel, hypothesis, claim_id, justification="test", session_id="s1")
    matrix = contradiction_matrix(kernel, hypothesis)
    (pair,) = matrix["pairs"]
    assert pair["verdict"] == "conditional_divergence"
    assert pair["axes"] == ["dosage"]


def test_claimcheck_default_prompt_is_unchanged_and_extended_is_separate() -> None:
    claim = {"paper_id": "p", "text": "t", "quote": "q"}
    base = build_claim_check_prompt(claim)
    assert base.prompt_version == CLAIM_CHECK_PROMPT_VERSION
    assert "distorts_result" not in base.messages[0]["content"]
    extended = build_claim_check_prompt(claim, context={"system": "mice", "intervention": "KD"})
    assert extended.prompt_version == EXTENDED_CLAIM_CHECK_PROMPT_VERSION
    assert "distorts_result" in extended.messages[0]["content"]
    assert extended.prompt_version != CLAIM_CHECK_PROMPT_VERSION


def test_extended_verdicts_are_parsed_only_with_context() -> None:
    raw = json.dumps({"verdict": "distorts_result", "reason": "quote is weaker"})
    with pytest.raises(ValidationError):
        parse_claim_check(raw)
    parsed = parse_claim_check(raw, verdicts=EXTENDED_VERDICTS)
    assert parsed.verdict == "distorts_result"
    assert "missing_context_in_quote" in EXTENDED_VERDICTS
    assert set(EXTENDED_VERDICTS) > set(VERDICTS)


class _Client:
    def __init__(self, raw: str) -> None:
        self.raw = raw

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        return RawExtraction(raw_json=self.raw)


def test_check_claim_accepts_extended_verdict_only_with_context() -> None:
    artifacts = InMemoryArtifactStore()
    kernel, paper_id = _paper(artifacts)
    quote = "At the endpoint the volumes did not differ."
    start, end = _offset(TEXT, quote)
    claim_id = attach_claim(
        kernel,
        Claim(
            text="Tumour volume was unchanged",
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=(start, end),
            facets={
                "system": "mice",
                "intervention": "KD",
                "outcome": "tumour volume",
                "direction": "no_effect",
                "study_type": "in_vivo",
            },
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    client = _Client(json.dumps({"verdict": "distorts_result", "reason": "weaker result"}))
    with pytest.raises(ValidationError):
        check_claim(kernel, claim_id, client)
    result = check_claim(kernel, claim_id, client, context={"system": "mice"})
    assert result["verdict"] == "distorts_result"


def test_abbreviation_expansion_in_compiled_facets() -> None:
    prompt = ExtractionPrompt(
        paper_id="p",
        artifact_sha256="",
        prompt_version="v",
        schema_sha256="s",
        text="KD reduced tumour volume in mice.",
        messages=(),
        response_format={},
        abbreviations=(("KD", "ketogenic diet"),),
    )
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": "KD reduces tumour volume",
                        "quote": "KD reduced tumour volume",
                        "locator": "Results",
                        "facets": {
                            "system": "mice",
                            "intervention": "KD",
                            "outcome": "tumour volume",
                            "direction": "decrease",
                            "study_type": "in_vivo",
                            "outcome_class": "tumor_burden",
                        },
                    }
                ]
            }
        )
    )
    batch = compile_extract_batch(prompt, raw, session_id="s1")
    claim = batch.claims[0]
    assert claim["facets"]["intervention"] == "ketogenic diet"
    assert claim["quote"] == "KD reduced tumour volume"
    assert claim["quote_offsets"] == [0, 24]


def test_extraction_and_verification_prompts_did_not_drift() -> None:
    """The substrate grew without changing what any model is told."""
    from lise.claimcheck import CLAIM_CHECK_PROMPT_VERSION
    from lise.extractor import PROMPT_VERSION, SCHEMA_SHA256

    assert PROMPT_VERSION == "8b69546a1417"
    assert SCHEMA_SHA256 == "81c2cbbbbbec"
    assert CLAIM_CHECK_PROMPT_VERSION == "2ffb886252a2"


def test_claim_with_context_of_another_paper_is_refused() -> None:
    artifacts = InMemoryArtifactStore()
    kernel, first_paper = _paper(artifacts, text=TEXT)
    second_paper = attach_paper(
        kernel,
        Paper(
            title="Other",
            authors=("B",),
            year=2021,
            local_id="keto-3",
            source="manual",
            allowed_use="open",
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
    )
    quote = "The ketogenic diet (KD) was compared with standard chow (SD)."
    foreign_context = attach_context(
        kernel,
        StudyContext(
            paper_id=second_paper,
            name="arm_other",
            system="mice",
            study_type="in_vivo",
            intervention="KD",
            locator="Methods",
            quote=quote,
            quote_offsets=_offset(TEXT, quote),
        ),
        session_id="s1",
        artifact_store=artifacts,
    )
    claim = Claim(
        text="t",
        paper_id=first_paper,
        locator="Results",
        quote="KD reduced tumour volume",
        quote_offsets=_offset(TEXT, "KD reduced tumour volume"),
        context_id=foreign_context,
    )
    with pytest.raises(ValidationError, match="another paper"):
        attach_claim(kernel, claim, session_id="s1", artifact_store=artifacts)


def test_reindexing_blocks_leaves_no_fts_ghosts() -> None:
    artifacts = InMemoryArtifactStore()
    kernel = SqliteKernel(":memory:")
    paper_id = attach_paper(
        kernel,
        Paper(
            title="Keto",
            authors=("A",),
            year=2020,
            local_id="keto-4",
            source="manual",
            allowed_use="open",
        ),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=TEXT,
        artifact_map={"blocks": [{"locator": "sec:1", "kind": "paragraph", "start": 0, "end": 57}]},
    )
    corpus = kernel.corpus()
    corpus.index_paper_blocks(paper_id, [("sec:1", "paragraph", 0, 57, "replacement body only")])
    assert corpus.search_paper_blocks("ketogenic") == []
    hits = corpus.search_paper_blocks("replacement")
    assert len(hits) == 1


def test_cluster_slice_respects_the_topic() -> None:
    kernel = SqliteKernel(":memory:")
    corpus = kernel.corpus()
    corpus.add_topic("t1", title="one", question="", created_at="2026-01-01")
    corpus.add_topic("t2", title="two", question="", created_at="2026-01-01")
    paper_id = corpus.add_entity(
        "paper",
        canonical_payload(
            "paper",
            {
                "title": "P",
                "authors": ["A"],
                "year": 2020,
                "doi": "10.1000/p1",
                "source": "manual",
                "allowed_use": "open",
            },
        ),
        session_id="s1",
        topic_id="t1",
    )
    corpus.add_entity(
        "claim",
        canonical_payload(
            "claim",
            {
                "text": "t",
                "paper_id": paper_id,
                "locator": "R",
                "quote": "q",
                "quote_offsets": [0, 1],
                "facets": {
                    "system": "mice",
                    "intervention": "arm",
                    "outcome": "tumour volume",
                    "direction": "increase",
                    "outcome_class": "tumor_burden",
                    "study_type": "in_vivo",
                },
            },
        ),
        session_id="s1",
        topic_id="t1",
    )
    from lise.resolve import corpus_conflicts

    assert corpus_conflicts(kernel, outcome_class="tumor_burden")["claims"] == 1
    assert corpus_conflicts(kernel, outcome_class="tumor_burden", topic_id="t2")["claims"] == 0


def test_validators_refuse_empty_tier_and_oversized_context_fields() -> None:
    with pytest.raises(ValidationError):
        canonical_payload(
            "claim",
            {
                "text": "t",
                "paper_id": "p",
                "locator": "R",
                "quote": "q",
                "quote_offsets": [0, 1],
                "evidence_tier": "",
            },
        )
    with pytest.raises(ValidationError):
        canonical_payload(
            "context",
            {
                "paper_id": "p",
                "name": "n",
                "system": "x" * 300,
                "study_type": "in_vivo",
                "intervention": "i",
                "locator": "Methods",
                "quote": "q",
                "quote_offsets": [0, 1],
            },
        )
