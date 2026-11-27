"""Tests for the three-phase LLM extraction seam."""

from __future__ import annotations

import hashlib
import json

import pytest

from lise.artifacts import InMemoryArtifactStore, check_quote, normalize_text, sha256_of
from lise.extract import apply_extract_batch
from lise.extractor import (
    EXTRACTION_SYSTEM_PROMPT,
    EXTRACTION_USER_TEMPLATE,
    PROMPT_VERSION,
    RESPONSE_FORMAT,
    SCHEMA_SHA256,
    RawExtraction,
    build_extraction_prompt,
    compile_extract_batch,
    resolve_quote_offsets,
)
from lise.kernel import SqliteKernel
from lise.models import (
    EFFECT_DIRECTIONS,
    FACET_KEYS,
    STUDY_TYPES,
    Paper,
    ValidationError,
)
from lise.resolve import contradiction_matrix
from lise.service import add_evidence, attach_paper, create_hypothesis


@pytest.fixture
def artifacts() -> InMemoryArtifactStore:
    return InMemoryArtifactStore()


TEXT = (
    "ROCK inhibition raised phagocytosis in RPE cells.\n"
    "The effect was dose dependent.\n"
    "No toxicity was observed at the tested dose.\n"
)
QUOTE = "ROCK inhibition raised phagocytosis"
QUOTE_TWO = "No toxicity was observed"
CLAIM_TEXT = "ROCK inhibition raises phagocytosis"
FACETS = {
    "system": "RPE cells",
    "intervention": "ROCK inhibition",
    "outcome": "phagocytosis",
    "direction": "increase",
    "study_type": "in_vitro",
}


def _paper(title: str = "ROCK and phagocytosis", *, retracted: bool = False) -> Paper:
    return Paper(
        title=title,
        authors=("Doe J",),
        year=2026,
        pmid=f"pmid-{title}",
        is_retracted=retracted,
        retraction_checked_at="2026-01-01T00:00:00Z" if retracted else None,
    )


def _attach(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    text: str = TEXT,
    *,
    retracted: bool = False,
) -> str:
    return attach_paper(
        kernel,
        _paper(retracted=retracted),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=text,
    )


def _prompt(kernel: SqliteKernel, artifacts: InMemoryArtifactStore):
    return build_extraction_prompt(kernel, _attach(kernel, artifacts), artifact_store=artifacts)


def _raw(claims: list[dict[str, object]]) -> RawExtraction:
    return RawExtraction(raw_json=json.dumps({"claims": claims}))


def test_prompt_carries_title_text_and_stable_versions(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = _attach(kernel, artifacts)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts)

    assert prompt.paper_id == paper_id
    assert prompt.artifact_sha256 == sha256_of(normalize_text(TEXT))
    assert prompt.text == TEXT
    assert prompt.truncated is False
    assert len(PROMPT_VERSION) == len(SCHEMA_SHA256) == 12
    assert (
        prompt.prompt_version
        == PROMPT_VERSION
        == hashlib.sha256(
            (
                EXTRACTION_SYSTEM_PROMPT
                + "\n"
                + EXTRACTION_USER_TEMPLATE
                + "\n"
                + json.dumps(RESPONSE_FORMAT, sort_keys=True)
            ).encode()
        ).hexdigest()[:12]
    )
    expected_schema = hashlib.sha256(
        json.dumps(
            {
                "effect_directions": sorted(EFFECT_DIRECTIONS),
                "facet_keys": sorted(FACET_KEYS),
                "study_types": sorted(STUDY_TYPES),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()[:12]
    assert prompt.schema_sha256 == SCHEMA_SHA256 == expected_schema
    system, user = prompt.messages
    assert system["role"] == "system"
    assert system["content"] == EXTRACTION_SYSTEM_PROMPT
    assert user["role"] == "user"
    assert "ROCK and phagocytosis" in user["content"]
    assert "2026" in user["content"]
    assert TEXT in user["content"]
    assert prompt.response_format == RESPONSE_FORMAT


def test_the_system_prompt_asks_for_string_facet_values() -> None:
    assert "every facet value must be a non-empty string" in EXTRACTION_SYSTEM_PROMPT
    assert '"sample_size": "24 rats", never a bare number' in EXTRACTION_SYSTEM_PROMPT


def test_prompt_refuses_unknown_non_paper_and_retracted(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    with pytest.raises(ValidationError, match="unknown paper"):
        build_extraction_prompt(kernel, "missing", artifact_store=artifacts)

    _attach(kernel, artifacts)
    claim_id = apply_extract_batch(
        kernel,
        compile_extract_batch(
            _prompt(kernel, artifacts),
            _raw([{"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3"}]),
            session_id="s1",
        ),
        artifact_store=artifacts,
    ).claims[0]
    with pytest.raises(ValidationError, match="not a paper"):
        build_extraction_prompt(kernel, claim_id, artifact_store=artifacts)

    retracted_id = _attach(kernel, artifacts, retracted=True)
    with pytest.raises(ValidationError, match="retracted"):
        build_extraction_prompt(kernel, retracted_id, artifact_store=artifacts)


def test_prompt_refuses_a_paper_without_an_artifact(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = attach_paper(kernel, _paper(), session_id="s1")
    with pytest.raises(ValidationError, match="unverifiable quote is not provenance"):
        build_extraction_prompt(kernel, paper_id, artifact_store=artifacts)


def test_prompt_truncates_at_a_line_boundary(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    text = "".join(f"line {i:02d} " + "x" * 50 + "\n" for i in range(30))
    paper_id = _attach(kernel, artifacts, text)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts, max_chars=500)

    assert prompt.truncated is True
    assert len(prompt.text) < 500
    assert len(prompt.text) >= 400
    assert prompt.text == text[: len(prompt.text)]
    assert text[len(prompt.text)] == "\n"
    assert prompt.text in prompt.messages[1]["content"]
    assert check_quote(text, resolve_quote_offsets(prompt.text, "line 00"), "line 00") is None


def test_prompt_hard_cuts_when_no_line_break_is_near_the_budget(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    text = "x" * 1200
    paper_id = _attach(kernel, artifacts, text)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts, max_chars=500)

    assert prompt.truncated is True
    assert len(prompt.text) == 500
    assert prompt.text == text[:500]


def test_compile_refuses_a_quote_that_crosses_the_truncation_boundary(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    text = "x" * 500 + "TAIL ONLY AFTER THE CUT"
    paper_id = _attach(kernel, artifacts, text)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts, max_chars=500)
    raw = RawExtraction(
        raw_json=json.dumps(
            {"claims": [{"text": "t", "quote": "TAIL ONLY AFTER THE CUT", "locator": "p.1"}]}
        )
    )

    with pytest.raises(ValidationError, match=r"claim\[0\]"):
        compile_extract_batch(prompt, raw, session_id="s1")


def test_compile_refuses_unknown_response_keys_and_entities(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = _attach(kernel, artifacts)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts)

    for payload in ({"claims": [], "notes": "extra"}, {"claims": [], "entities": []}):
        raw = RawExtraction(raw_json=json.dumps(payload))
        with pytest.raises(ValidationError, match="unknown response key"):
            compile_extract_batch(prompt, raw, session_id="s1")


def test_compile_forwards_the_lineage(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    from lise.models import Lineage

    paper_id = _attach(kernel, artifacts)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts)
    lineage = Lineage(model="m", prompt_version=PROMPT_VERSION, tool="test")

    batch = compile_extract_batch(
        prompt, RawExtraction(raw_json='{"claims": []}'), session_id="s1", lineage=lineage
    )

    assert batch.lineage == lineage


def test_resolve_quote_offsets_exact_first_repeated_and_stripped() -> None:
    assert resolve_quote_offsets("Hello world.", "world") == (6, 11)
    assert resolve_quote_offsets("abc abc", "abc") == (0, 3)
    assert resolve_quote_offsets("Hello world.", "  world  ") == (6, 11)


def test_resolve_quote_offsets_refuses_absent_and_empty() -> None:
    with pytest.raises(ValidationError, match="missing phrase"):
        resolve_quote_offsets("Hello world.", "the missing phrase")
    with pytest.raises(ValidationError, match="empty"):
        resolve_quote_offsets("Hello world.", "   ")


def test_compile_builds_a_claim_with_verified_offsets(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw([{"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS}])
    batch = compile_extract_batch(prompt, raw, session_id="s1", topic_id="t1", run_id="run-1")

    assert len(batch.claims) == 1
    body = batch.claims[0]
    assert body["paper_id"] == prompt.paper_id
    assert body["text"] == CLAIM_TEXT
    assert body["quote"] == QUOTE
    assert body["locator"] == "p.3"
    assert body["facets"] == FACETS
    assert body["citation_token"].startswith("c")
    assert check_quote(prompt.text, tuple(body["quote_offsets"]), body["quote"]) is None
    assert batch.session_id == "s1"
    assert batch.topic_id == "t1"
    assert batch.run_id == "run-1"
    assert batch.entities == ()
    assert batch.mentions == ()


@pytest.mark.parametrize(
    ("claim", "pattern"),
    [
        ({"text": CLAIM_TEXT, "locator": "p.3"}, r"claim\[0\].*quote"),
        (
            {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "mood": "happy"},
            r"claim\[0\].*unknown",
        ),
        (
            {
                "text": CLAIM_TEXT,
                "quote": QUOTE,
                "locator": "p.3",
                "facets": {"direction": "up"},
            },
            r"claim\[0\].*direction",
        ),
        (
            {
                "text": CLAIM_TEXT,
                "quote": QUOTE,
                "locator": "p.3",
                "facets": {"mood": "happy"},
            },
            r"claim\[0\].*unknown facet",
        ),
    ],
)
def test_compile_refuses_bad_claims_with_the_claim_index(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    claim: dict[str, object],
    pattern: str,
) -> None:
    prompt = _prompt(kernel, artifacts)
    with pytest.raises(ValidationError, match=pattern):
        compile_extract_batch(prompt, _raw([claim]), session_id="s1")


def test_compile_refuses_a_numeric_facet_with_the_claim_index(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {"text": "t", "quote": "ROCK", "locator": "p.1", "facets": {"sample_size": 3150}}

    with pytest.raises(ValidationError, match=r"claim\[0\]: facet values must be strings"):
        compile_extract_batch(prompt, _raw([claim]), session_id="s1")


def test_compile_refuses_bad_json_and_non_object(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    with pytest.raises(ValidationError, match="JSON"):
        compile_extract_batch(prompt, RawExtraction(raw_json="{not json"), session_id="s1")
    with pytest.raises(ValidationError, match="object"):
        compile_extract_batch(prompt, RawExtraction(raw_json="[]"), session_id="s1")


def test_compile_of_empty_claims_is_an_empty_batch(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    batch = compile_extract_batch(prompt, RawExtraction(raw_json='{"claims": []}'), session_id="s1")
    assert batch.claims == ()
    assert batch.entities == ()
    assert batch.mentions == ()


def test_round_trip_to_contradiction_matrix(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    batch = compile_extract_batch(
        prompt,
        _raw(
            [
                {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS},
                {
                    "text": "No toxicity was observed",
                    "quote": QUOTE_TWO,
                    "locator": "p.4",
                    "facets": FACETS,
                },
            ]
        ),
        session_id="s1",
        topic_id="t1",
    )
    report = apply_extract_batch(kernel, batch, artifact_store=artifacts)
    assert len(report.claims) == 2

    stored = kernel.corpus().get(report.claims[0])
    assert stored is not None
    assert stored.payload["facets"] == FACETS

    hypothesis_id = create_hypothesis(kernel, "ROCK inhibition helps", session_id="s1")
    add_evidence(
        kernel,
        hypothesis_id,
        report.claims[0],
        relation="supports",
        justification="the first claim supports it",
        session_id="s1",
    )
    add_evidence(
        kernel,
        hypothesis_id,
        report.claims[1],
        relation="refutes",
        justification="the second claim refutes it",
        session_id="s1",
    )

    (pair,) = contradiction_matrix(kernel, hypothesis_id)["pairs"]
    assert pair["verdict"] == "contradiction"


def test_compile_is_deterministic(kernel: SqliteKernel, artifacts: InMemoryArtifactStore) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw([{"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS}])
    first = compile_extract_batch(prompt, raw, session_id="s1")
    second = compile_extract_batch(prompt, raw, session_id="s1")
    assert first == second
    assert first.claims[0]["quote_offsets"] == second.claims[0]["quote_offsets"]
