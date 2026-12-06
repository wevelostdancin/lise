"""Tests for the three-phase LLM extraction seam."""

from __future__ import annotations

import hashlib
import json

import pytest

from lise.artifacts import InMemoryArtifactStore, check_quote, normalize_text, sha256_of
from lise.domains import get_domain_pack
from lise.extract import apply_extract_batch
from lise.extractor import (
    EXTRACTION_SYSTEM_PROMPT,
    EXTRACTION_USER_TEMPLATE,
    PROMPT_CLAIM_BUDGET,
    PROMPT_VERSION,
    RESPONSE_FORMAT,
    SCHEMA_SHA256,
    RawExtraction,
    build_extraction_prompt,
    compile_extract_batch,
    resolve_quote_offsets,
)
from lise.ingest.offsets import NORMALIZER, SCHEMA, Block, OffsetMap
from lise.kernel import SqliteKernel
from lise.models import (
    EFFECT_DIRECTIONS,
    EXTRACTION_FACETS,
    OUTCOME_CLASSES,
    PROMPT_FACET_KEYS,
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
    "outcome_class": "immune_response",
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
                "facet_keys": sorted(PROMPT_FACET_KEYS),
                "outcome_classes": sorted(OUTCOME_CLASSES),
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


def test_the_system_prompt_bounds_the_claim_count() -> None:
    # A hard cap of 8 read without a question threw away half of a paper's
    # results: with 14-18 findings per paper the same prompt scored 27/35 on one
    # run and 23/35 on the next, and a 20-claim read found 31/35. The cap is a
    # hygiene limit now, not a query-blind shortlist: selection belongs to the
    # question, not to ingest.
    assert PROMPT_CLAIM_BUDGET == 20
    assert f"at most {PROMPT_CLAIM_BUDGET} claims" in EXTRACTION_SYSTEM_PROMPT
    assert "do not pad the list" in EXTRACTION_SYSTEM_PROMPT
    assert "main findings" in EXTRACTION_SYSTEM_PROMPT
    # One claim per distinct finding: a first bounded prompt merged three
    # labelled findings into one sentence and halved recall.
    assert "A claim is one distinct empirical finding" in EXTRACTION_SYSTEM_PROMPT
    # A panel reported in one sentence is one claim, and a finding restated in
    # the abstract and the results is one claim too: five identical quotes with
    # five different facets were how the unbudgeted read spent its slots.
    assert "rather than splitting each item into its own claim" in EXTRACTION_SYSTEM_PROMPT
    assert "never as two claims" in EXTRACTION_SYSTEM_PROMPT
    # The authors' own summary sentence of one analysis is still a finding.
    assert "that sentence is a claim too" in EXTRACTION_SYSTEM_PROMPT
    # A qualitative mechanism or a reported frequency is a finding, not
    # "methods mechanics": a review's key mechanism was never extracted under
    # the numeric filter.
    assert "a specific mechanism or qualitative finding" in EXTRACTION_SYSTEM_PROMPT


def test_the_system_prompt_asks_for_the_text_wording() -> None:
    # token_f1 measured paraphrase, not invention: the prompt must ask for the
    # text's own words in a facet, and repeat the paper-level facets.
    assert "in the words of the text" in EXTRACTION_SYSTEM_PROMPT
    assert "study_type and system describe the whole paper" in EXTRACTION_SYSTEM_PROMPT


def test_the_system_prompt_names_the_system_not_its_class() -> None:
    # Presence without specificity is worse than silence: the same paper and
    # hypothesis produced 8 contradictions when every claim said
    # "tumor-implanted mouse models", and 0 contradictions with 117 scope
    # differences once each claim named its model.
    assert "Name the actual system, not its class" in EXTRACTION_SYSTEM_PROMPT
    assert "too general" in EXTRACTION_SYSTEM_PROMPT


def test_the_system_prompt_defines_the_closed_outcome_classes() -> None:
    # The class is what lets two wordings of one endpoint share a cluster; a
    # list of bare labels lets "tumor weight" land in "survival".
    for name in OUTCOME_CLASSES:
        assert name in EXTRACTION_SYSTEM_PROMPT
    assert "what kind of quantity the outcome is" in EXTRACTION_SYSTEM_PROMPT
    assert "Choose the class the claim's direction refers to" in EXTRACTION_SYSTEM_PROMPT
    # A class that does not fit must not cost the corpus a finding: the escape
    # hatch is "other", not a dropped claim.
    assert "A finding is never left out because no class fits it" in EXTRACTION_SYSTEM_PROMPT


def test_the_system_prompt_defines_the_closed_study_types() -> None:
    # A closed vocabulary without meanings let an ex vivo paper come back as
    # "review"; the definition is what keeps the label comparable to a label.
    assert "classifies how the data were produced" in EXTRACTION_SYSTEM_PROMPT
    assert "ex_vivo for isolated organ or tissue experiments" in EXTRACTION_SYSTEM_PROMPT
    assert "meta_analysis for a pooled quantitative synthesis" in EXTRACTION_SYSTEM_PROMPT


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
            _raw([{"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS}]),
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
        compile_extract_batch(prompt, raw, session_id="s1", salvage=False)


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


def test_prompt_requires_the_extraction_facets() -> None:
    assert "are required, sample_size is optional" in EXTRACTION_SYSTEM_PROMPT
    for key in EXTRACTION_FACETS:
        assert key in EXTRACTION_SYSTEM_PROMPT
    assert "leave it out rather than invent a value" in EXTRACTION_SYSTEM_PROMPT


def test_prompt_names_the_closed_analysis_scope_and_the_free_timepoint() -> None:
    assert "from this closed list: primary, secondary, sensitivity, subgroup, unspecified" in (
        EXTRACTION_SYSTEM_PROMPT
    )
    assert "The timepoint facet is optional free text" in EXTRACTION_SYSTEM_PROMPT
    assert '"day 20"' in EXTRACTION_SYSTEM_PROMPT
    assert "omit it when the paper does not say" in EXTRACTION_SYSTEM_PROMPT


def test_compile_refuses_a_claim_without_required_facets(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {
        "text": CLAIM_TEXT,
        "quote": QUOTE,
        "locator": "p.3",
        "facets": {"sample_size": "24 rats"},
    }

    with pytest.raises(ValidationError, match=r"claim\[0\]: a claim needs the extraction facets"):
        compile_extract_batch(prompt, _raw([claim]), session_id="s1", salvage=False)


def test_salvage_keeps_faceted_claims_and_rejects_facetless_ones(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    batch = compile_extract_batch(
        prompt,
        _raw(
            [
                {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS},
                {"text": "Toxicity was absent", "quote": QUOTE_TWO, "locator": "p.4"},
            ]
        ),
        session_id="s1",
    )

    assert len(batch.claims) == 1
    assert batch.claims[0]["facets"] == FACETS
    assert [item.index for item in batch.rejected] == [1]
    assert "missing: direction, intervention, outcome, outcome_class, study_type, system" in (
        batch.rejected[0].reason
    )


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
        compile_extract_batch(prompt, _raw([claim]), session_id="s1", salvage=False)


def test_compile_refuses_a_numeric_facet_with_the_claim_index(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {"text": "t", "quote": "ROCK", "locator": "p.1", "facets": {"sample_size": 3150}}

    with pytest.raises(ValidationError, match=r"claim\[0\]: facet values must be strings"):
        compile_extract_batch(prompt, _raw([claim]), session_id="s1", salvage=False)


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
                    "facets": {**FACETS, "direction": "decrease"},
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


def _attach_with_map(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, text: str, blocks: tuple[Block, ...]
) -> str:
    normalized = normalize_text(text)
    offset_map = OffsetMap(
        schema=SCHEMA,
        normalizer=NORMALIZER,
        unicode_version="15.0.0",
        raw_sha256=sha256_of(normalized),
        text_sha256=sha256_of(normalized),
        chars=len(normalized),
        runs=(),
        blocks=blocks,
    )
    return attach_paper(
        kernel,
        _paper(),
        session_id="s1",
        artifact_store=artifacts,
        artifact_text=normalized,
        artifact_map=json.loads(offset_map.to_json()),
    )


def test_prompt_keeps_results_and_reports_the_dropped_section(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    title = "ROCK and phagocytosis\n"
    abstract = "We studied ROCK in RPE cells.\n"
    intro = "Introduction paragraph that is long enough to be dropped. " * 8
    results = "ROCK inhibition raised phagocytosis in RPE cells.\n"
    discussion = "Discussion: the effect was dose dependent.\n"
    text = title + abstract + intro + results + discussion

    def span(prefix: str, piece: str) -> tuple[int, int]:
        start = len(prefix)
        return start, start + len(piece)

    i_start, i_end = span(title + abstract, intro)
    r_start, r_end = span(title + abstract + intro, results)
    d_start, d_end = span(title + abstract + intro + results, discussion)
    blocks = (
        Block("title", "title", 0, len(title), 0, len(title)),
        Block("abstract", "abstract", len(title), len(title) + len(abstract), 0, 1),
        Block("sec:intro/p:1", "p", i_start, i_end, 0, 1),
        Block("sec:results/p:1", "p", r_start, r_end, 0, 1),
        Block("sec:discussion/p:1", "p", d_start, d_end, 0, 1),
    )
    paper_id = _attach_with_map(kernel, artifacts, text, blocks)

    prompt = build_extraction_prompt(
        kernel,
        paper_id,
        artifact_store=artifacts,
        max_chars=len(title) + len(abstract) + len(results) + len(discussion) + 4,
    )

    assert prompt.truncated is True
    assert "ROCK inhibition raised phagocytosis" in prompt.text
    assert "Introduction paragraph" not in prompt.text
    assert prompt.omitted == ("sec:intro/p:1",)

    raw = _raw(
        [
            {
                "text": "ROCK raises phagocytosis",
                "quote": QUOTE,
                "locator": "sec:results/p:1",
                "facets": FACETS,
            }
        ]
    )
    batch = compile_extract_batch(prompt, raw, session_id="s1")
    start, end = batch.claims[0]["quote_offsets"]
    assert (start, end) == (r_start, r_start + len(QUOTE))
    assert check_quote(text, (start, end), QUOTE) is None


def test_prompt_refuses_a_quote_that_crosses_a_gap_between_blocks(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    title = "Title.\n"
    intro = "Intro text that is long enough to be dropped here. " * 4
    results = "ROCK inhibition raised phagocytosis in RPE cells.\n"
    discussion = "Discussion follows.\n"
    text = title + intro + results + discussion
    r_start = len(title + intro)
    r_end = r_start + len(results)
    d_start = r_end
    d_end = d_start + len(discussion)
    blocks = (
        Block("title", "title", 0, len(title), 0, len(title)),
        Block("sec:intro/p:1", "p", len(title), len(title) + len(intro), 0, 1),
        Block("sec:results/p:1", "p", r_start, r_end, 0, 1),
        Block("sec:discussion/p:1", "p", d_start, d_end, 0, 1),
    )
    paper_id = _attach_with_map(kernel, artifacts, text, blocks)
    prompt = build_extraction_prompt(kernel, paper_id, artifact_store=artifacts, max_chars=80)

    crossing = results.rstrip("\n") + "\n\n" + "Discussion"
    raw = _raw([{"text": "crossing", "quote": crossing, "locator": "p:1"}])

    with pytest.raises(ValidationError, match="crosses a gap"):
        compile_extract_batch(prompt, raw, session_id="s1", salvage=False)


def test_salvage_keeps_valid_claims_and_reports_the_bad_index(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw(
        [
            {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.1", "facets": FACETS},
            {"text": "invented", "quote": "NOT IN THE TEXT", "locator": "p.2"},
            {"text": "no toxicity", "quote": QUOTE_TWO, "locator": "p.3", "facets": FACETS},
        ]
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1", salvage=True)

    assert len(batch.claims) == 2
    assert [item.index for item in batch.rejected] == [1]
    assert "not found" in batch.rejected[0].reason
    assert batch.claims[0]["quote_offsets"] != batch.claims[1]["quote_offsets"]


def test_salvage_rejects_a_bad_facet_without_losing_the_other_claims(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw(
        [
            {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.1", "facets": FACETS},
            {
                "text": "bad facet",
                "quote": QUOTE_TWO,
                "locator": "p.2",
                "facets": {"sample_size": 12},
            },
        ]
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1", salvage=True)

    assert len(batch.claims) == 1
    assert [item.index for item in batch.rejected] == [1]
    assert "facet" in batch.rejected[0].reason


def test_salvage_that_rejects_every_claim_is_an_empty_batch(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw([{"text": "t", "quote": "ABSENT FROM THE PAPER", "locator": "p.1"}])

    batch = compile_extract_batch(prompt, raw, session_id="s1", salvage=True)

    assert batch.claims == ()
    assert [item.index for item in batch.rejected] == [0]


def test_no_salvage_refuses_the_whole_batch(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw(
        [
            {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.1", "facets": FACETS},
            {"text": "invented", "quote": "NOT IN THE TEXT", "locator": "p.2"},
        ]
    )

    with pytest.raises(ValidationError, match=r"claim\[1\]"):
        compile_extract_batch(prompt, raw, session_id="s1", salvage=False)


def test_salvaged_batch_is_applied_and_writes_only_valid_claims(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = _raw(
        [
            {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.1", "facets": FACETS},
            {"text": "invented", "quote": "NOT IN THE TEXT", "locator": "p.2"},
        ]
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1", salvage=True)
    report = apply_extract_batch(kernel, batch, artifact_store=artifacts)

    assert len(report.claims) == 1


def test_a_numbered_section_is_recognised_by_its_title(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    """A publisher that numbers sections leaves no name in the locator.

    `sec:4` says nothing, and the excerpt must still prefer a section whose own
    title says it carries the answer instead of keeping whatever fits first.
    """
    text = (
        "Title\n"
        "Introduction\n"
        + "Background paragraph that must lose the budget. " * 6
        + "\nResults\n"
        + "ROCK inhibition raised phagocytosis in RPE cells.\n"
    )
    intro_title_end = len("Title\nIntroduction\n")
    intro_start = intro_title_end
    intro_end = intro_start + len("Background paragraph that must lose the budget. " * 6)
    results_title_start = intro_end
    results_title_end = results_title_start + len("\nResults\n")
    results_start = results_title_end
    results_end = results_start + len("ROCK inhibition raised phagocytosis in RPE cells.\n")
    blocks = (
        Block("title", "title", 0, len("Title\n"), 0, 1),
        Block("sec:1/title", "title", len("Title\n"), intro_title_end, 0, 1),
        Block("sec:1/p:1", "p", intro_start, intro_end, 0, 1),
        Block("sec:4/title", "title", results_title_start, results_title_end, 0, 1),
        Block("sec:4/p:1", "p", results_start, results_end, 0, 1),
    )
    paper_id = _attach_with_map(kernel, artifacts, text, blocks)

    prompt = build_extraction_prompt(
        kernel,
        paper_id,
        artifact_store=artifacts,
        max_chars=len(text) - 60,
    )

    assert prompt.truncated is True
    assert "ROCK inhibition raised phagocytosis" in prompt.text
    assert "Background paragraph" not in prompt.text


def test_table_cells_lose_the_budget_before_prose(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    """A wide table must not squeeze the sentence a claim can be read from."""
    title = "Title\n"
    prose = "ROCK inhibition raised phagocytosis in RPE cells.\n"
    rows = "".join(f"cell {index}\n" for index in range(40))
    text = title + prose + rows
    r_start = len(title)
    r_end = r_start + len(prose)
    row_start = r_end
    blocks = [
        Block("title", "title", 0, len(title), 0, 1),
        Block("sec:1/p:1", "p", r_start, r_end, 0, 1),
    ]
    cursor = row_start
    for index in range(40):
        piece = f"cell {index}\n"
        blocks.append(
            Block(f"table:T1/row:{index + 1}/col:1", "table-row", cursor, cursor + len(piece), 0, 1)
        )
        cursor += len(piece)
    paper_id = _attach_with_map(kernel, artifacts, text, tuple(blocks))

    prompt = build_extraction_prompt(
        kernel,
        paper_id,
        artifact_store=artifacts,
        max_chars=len(title) + len(prose) + 50,
    )

    assert prompt.truncated is True
    assert "ROCK inhibition raised phagocytosis" in prompt.text
    assert prompt.omitted
    assert all(locator.startswith("table:T1/row") for locator in prompt.omitted)


# --- prompt v2: a domain pack, the dosage facet and context arms ---------------


def test_the_default_prompt_version_is_pinned() -> None:
    """A default call must keep the historical prompt bit-for-bit."""
    assert PROMPT_VERSION == "8b69546a1417"
    assert SCHEMA_SHA256 == "81c2cbbbbbec"
    assert "dosage" not in EXTRACTION_SYSTEM_PROMPT
    assert '"contexts"' not in EXTRACTION_SYSTEM_PROMPT


def test_the_default_call_reports_its_domain_and_no_contexts(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)

    assert prompt.domain == "biomed"
    assert prompt.include_contexts is False
    assert prompt.messages[0]["content"] == EXTRACTION_SYSTEM_PROMPT
    assert prompt.prompt_version == PROMPT_VERSION
    assert prompt.schema_sha256 == SCHEMA_SHA256


def test_a_non_default_domain_builds_its_prompt_from_the_pack(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = _attach(kernel, artifacts)
    prompt = build_extraction_prompt(
        kernel, paper_id, artifact_store=artifacts, domain="molecular_biology"
    )
    system = prompt.messages[0]["content"]
    pack = get_domain_pack("molecular_biology")

    for study_type in sorted(pack.study_types):
        assert study_type in system
    for outcome_class in sorted(pack.outcome_classes):
        assert outcome_class in system
    if pack.extraction_guidance:
        assert pack.extraction_guidance in system
    assert "dosage" in system
    assert "effect_metric" in system
    assert prompt.domain == "molecular_biology"
    assert prompt.prompt_version != PROMPT_VERSION
    assert prompt.schema_sha256 != SCHEMA_SHA256
    again = build_extraction_prompt(
        kernel, paper_id, artifact_store=artifacts, domain="molecular_biology"
    )
    assert again.prompt_version == prompt.prompt_version
    assert again.messages == prompt.messages


def test_contexts_are_asked_for_only_when_requested(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = _attach(kernel, artifacts)
    biomed_contexts = build_extraction_prompt(
        kernel, paper_id, artifact_store=artifacts, include_contexts=True
    )
    system = biomed_contexts.messages[0]["content"]

    assert biomed_contexts.include_contexts is True
    assert '"contexts"' in system
    assert '"context"' in system
    assert "dosage_regime" in system
    assert biomed_contexts.prompt_version != PROMPT_VERSION

    plain = build_extraction_prompt(
        kernel, paper_id, artifact_store=artifacts, domain="molecular_biology"
    )
    assert '"contexts"' not in plain.messages[0]["content"]


def test_the_v2_version_is_scoped_to_its_pack(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = _attach(kernel, artifacts)
    chemistry = build_extraction_prompt(
        kernel,
        paper_id,
        artifact_store=artifacts,
        domain="chemistry_materials",
        include_contexts=True,
    )
    science = build_extraction_prompt(
        kernel,
        paper_id,
        artifact_store=artifacts,
        domain="general_science",
        include_contexts=True,
    )
    assert chemistry.prompt_version != science.prompt_version
    assert chemistry.schema_sha256 != science.schema_sha256


def test_an_unknown_domain_is_a_refusal(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_id = _attach(kernel, artifacts)
    with pytest.raises(ValidationError, match="unknown domain pack"):
        build_extraction_prompt(kernel, paper_id, artifact_store=artifacts, domain="astrology")


def _v2_prompt(kernel: SqliteKernel, artifacts: InMemoryArtifactStore):
    return build_extraction_prompt(
        kernel, _attach(kernel, artifacts), artifact_store=artifacts, include_contexts=True
    )


def test_a_claim_context_arm_resolves_to_its_context_id(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _v2_prompt(kernel, artifacts)
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": CLAIM_TEXT,
                        "quote": QUOTE,
                        "locator": "p.3",
                        "context": "arm_1",
                        "effect_metric": "2.4-fold over vehicle",
                        "facets": {**FACETS, "dosage": "10 mg/kg daily"},
                    }
                ]
            }
        )
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1", context_ids={"arm_1": "ctx-1"})

    assert len(batch.claims) == 1
    body = batch.claims[0]
    assert body["context_id"] == "ctx-1"
    assert body["effect_metric"] == "2.4-fold over vehicle"
    assert body["facets"]["dosage"] == "10 mg/kg daily"
    assert "context" not in body


def test_an_unknown_context_arm_is_rejected_not_silently_dropped(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _v2_prompt(kernel, artifacts)
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": CLAIM_TEXT,
                        "quote": QUOTE,
                        "locator": "p.3",
                        "context": "arm_9",
                        "facets": FACETS,
                    }
                ]
            }
        )
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1", context_ids={"arm_1": "ctx-1"})

    assert batch.claims == ()
    assert len(batch.rejected) == 1
    assert "unknown context arm" in batch.rejected[0].reason


def test_a_context_arm_without_the_contexts_prompt_is_rejected(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": CLAIM_TEXT,
                        "quote": QUOTE,
                        "locator": "p.3",
                        "context": "arm_1",
                        "facets": FACETS,
                    }
                ]
            }
        )
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1", context_ids={"arm_1": "ctx-1"})

    assert batch.claims == ()
    assert "did not ask for contexts" in batch.rejected[0].reason


def test_a_claim_without_an_arm_keeps_a_null_context(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _v2_prompt(kernel, artifacts)
    raw = _raw([{"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS}])

    batch = compile_extract_batch(prompt, raw, session_id="s1", context_ids={"arm_1": "ctx-1"})

    assert batch.claims[0]["context_id"] is None
    assert batch.claims[0]["effect_metric"] == ""


def test_a_non_string_effect_metric_is_a_refusal(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _v2_prompt(kernel, artifacts)
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": CLAIM_TEXT,
                        "quote": QUOTE,
                        "locator": "p.3",
                        "effect_metric": 2.4,
                        "facets": FACETS,
                    }
                ]
            }
        )
    )

    batch = compile_extract_batch(prompt, raw, session_id="s1")

    assert batch.claims == ()
    assert "effect_metric" in batch.rejected[0].reason


def test_flat_facets_are_normalized_before_compilation(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", **FACETS}

    batch = compile_extract_batch(prompt, _raw([claim]), session_id="s1")

    assert batch.normalized_facets == 1
    assert len(batch.claims) == 1
    assert batch.claims[0]["facets"] == FACETS
    assert batch.rejected == ()


def test_a_flat_non_facet_key_is_still_a_refusal(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "mood": "hopeful", **FACETS}

    batch = compile_extract_batch(prompt, _raw([claim]), session_id="s1")

    assert batch.claims == ()
    assert "mood" in batch.rejected[0].reason
    assert batch.normalized_facets == 0


def test_a_comparator_inside_facets_is_a_refusal(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    facets = {**FACETS, "comparator": "vehicle"}
    claim = {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": facets}

    batch = compile_extract_batch(prompt, _raw([claim]), session_id="s1")

    assert batch.claims == ()
    assert "comparator" in batch.rejected[0].reason


def test_flat_and_nested_facets_must_agree(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {
        "text": CLAIM_TEXT,
        "quote": QUOTE,
        "locator": "p.3",
        "facets": FACETS,
        "system": "a different system",
    }

    batch = compile_extract_batch(prompt, _raw([claim]), session_id="s1")

    assert batch.claims == ()
    assert batch.rejected[0].reason == "facet value conflict"


def test_equal_flat_and_nested_facets_are_a_harmless_duplicate(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {
        "text": CLAIM_TEXT,
        "quote": QUOTE,
        "locator": "p.3",
        "facets": FACETS,
        "system": FACETS["system"],
    }

    batch = compile_extract_batch(prompt, _raw([claim]), session_id="s1")

    assert len(batch.claims) == 1
    assert batch.claims[0]["facets"] == FACETS
    assert batch.normalized_facets == 0


def test_an_overlong_flat_facet_is_a_refusal(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    claim = {
        "text": CLAIM_TEXT,
        "quote": QUOTE,
        "locator": "p.3",
        **FACETS,
        "system": "x" * 201,
    }

    batch = compile_extract_batch(prompt, _raw([claim]), session_id="s1")

    assert batch.claims == ()
    assert "200" in batch.rejected[0].reason


def test_nested_facets_keep_their_original_behavior(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    prompt = _prompt(kernel, artifacts)
    nested = {"text": CLAIM_TEXT, "quote": QUOTE, "locator": "p.3", "facets": FACETS}

    batch = compile_extract_batch(prompt, _raw([nested]), session_id="s1")

    assert len(batch.claims) == 1
    assert batch.normalized_facets == 0
    assert batch.claims[0]["facets"] == FACETS
