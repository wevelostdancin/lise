"""Tests for the agent tool registry and its thin lise handlers."""

from __future__ import annotations

from typing import Any

import pytest
from agents_helpers import Corpus

from lise.decisions import list_decisions
from lise_agents.tools import ToolRegistry, build_registry
from lise_agents.types import ToolContext, ToolOutcome, ToolSpec

FACETS = {
    "system": "mice",
    "intervention": "compound X",
    "outcome": "tumor growth",
    "direction": "decrease",
    "study_type": "in_vivo",
    "outcome_class": "tumor_burden",
}

TOOL_NAMES = {
    "get_corpus_overview",
    "search_corpus",
    "search_blocks",
    "get_paper",
    "read_paper",
    "list_paper_claims",
    "get_claim",
    "list_conflicts",
    "list_hypotheses",
    "get_hypothesis",
    "get_question",
    "list_run_decisions",
    "record_claim",
    "record_coverage",
    "record_decision",
    "create_hypothesis",
    "add_evidence",
    "update_hypothesis",
    "record_synthesis",
}


def ctx_for(corpus: Corpus, **overrides: Any) -> ToolContext:
    values: dict[str, Any] = {
        "store": corpus.kernel,
        "artifacts": corpus.artifacts,
        "run_id": corpus.run_id,
        "session_id": "agent-test",
        "topic_id": "topic-17",
        "agent": "researcher",
        "model": "test-model",
        "prompt_version": "test-prompt",
        "schema_sha256": "schema-17",
        "question": "Does compound X reduce tumor growth?",
        "domain": "biomed",
        "seed": "0",
        "temperature": 0.0,
        "call_digest": "call-17",
        "response_digest": "response-17",
        "system_fingerprint": "fp-17",
        "cached": False,
        "prompt_tokens": 11,
        "completion_tokens": 7,
    }
    values.update(overrides)
    return ToolContext(**values)


def call(reg: ToolRegistry, ctx: ToolContext, name: str, args: dict[str, Any]) -> Any:
    outcome = reg.call_tool(name, args, context=ctx)
    assert outcome.ok, outcome.error
    return outcome.data


def test_tool_specs_cover_every_tool_with_closed_schemas() -> None:
    registry = build_registry()
    specs = registry.tool_specs()
    assert len(specs) == 19
    names = {spec["function"]["name"] for spec in specs}
    assert names == TOOL_NAMES
    for spec in specs:
        assert spec["type"] == "function"
        function = spec["function"]
        assert function["description"]
        parameters = function["parameters"]
        assert parameters["type"] == "object"
        assert parameters["additionalProperties"] is False
        assert isinstance(parameters["properties"], dict)
        assert isinstance(parameters["required"], list)
        assert set(parameters["required"]) <= set(parameters["properties"])
        for rule in parameters["properties"].values():
            assert rule["type"] in {
                "string",
                "integer",
                "number",
                "boolean",
                "array",
                "object",
            }
    assert set(registry.list_tools()[0].input_schema) == {
        "type",
        "properties",
        "required",
        "additionalProperties",
    }
    with pytest.raises(ValueError, match="already registered"):
        registry.register(registry.list_tools()[0])


def test_unknown_tool_and_missing_context_fail(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    unknown = registry.call_tool("no_such_tool", {}, context=ctx)
    assert unknown == ToolOutcome(ok=False, error="unknown tool 'no_such_tool'")
    missing = registry.call_tool("get_corpus_overview", {}, context=None)
    assert not missing.ok
    assert "ToolContext" in missing.error


def test_extra_or_wrong_typed_arguments_fail(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    extra = registry.call_tool("get_corpus_overview", {"surprise": 1}, context=ctx)
    assert not extra.ok
    assert "unknown argument" in extra.error
    wrong = registry.call_tool("search_corpus", {"query": 7}, context=ctx)
    assert not wrong.ok
    assert "must be string" in wrong.error
    enum = registry.call_tool("search_corpus", {"query": "tumor", "kind": "paper"}, context=ctx)
    assert enum.ok
    bad_enum = registry.call_tool(
        "search_corpus", {"query": "tumor", "kind": "author"}, context=ctx
    )
    assert not bad_enum.ok
    assert "must be one of" in bad_enum.error


def test_handler_errors_are_flattened(corpus: Corpus) -> None:
    def boom(_ctx: ToolContext, _args: Any) -> Any:
        raise RuntimeError("boom")

    def plain(_ctx: ToolContext, _args: Any) -> Any:
        raise ValueError("plain refusal")

    schema = {"type": "object", "properties": {}, "required": [], "additionalProperties": False}
    registry = build_registry()
    registry.register(ToolSpec("boom", "boom", schema, boom))
    registry.register(ToolSpec("plain", "plain", schema, plain))
    ctx = ctx_for(corpus)
    assert registry.call_tool("boom", {}, context=ctx) == ToolOutcome(
        ok=False, error="RuntimeError: boom"
    )
    assert registry.call_tool("plain", {}, context=ctx) == ToolOutcome(
        ok=False, error="plain refusal"
    )


def test_overview_and_search_tools(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    overview = call(registry, ctx, "get_corpus_overview", {})
    assert overview["papers"] == 2
    assert overview["claims"] == 2
    papers = call(registry, ctx, "search_corpus", {"query": "tumor"})
    assert papers["hits"]
    assert {hit["kind"] for hit in papers["hits"]} == {"paper"}
    claims = call(registry, ctx, "search_corpus", {"query": "tumor", "kind": "claim"})
    assert claims["hits"]
    assert {hit["kind"] for hit in claims["hits"]} == {"claim"}
    assert call(registry, ctx, "search_corpus", {"query": "tumor", "limit": 20})["hits"]
    too_many = registry.call_tool("search_corpus", {"query": "tumor", "limit": 21}, context=ctx)
    assert not too_many.ok
    assert "1..20" in too_many.error


def test_search_blocks_uses_the_block_index(corpus: Corpus) -> None:
    text = corpus.text
    corpus.kernel.corpus().index_paper_blocks(
        corpus.paper_id, [("Results", "results", 0, len(text), text)]
    )
    registry = build_registry()
    ctx = ctx_for(corpus)
    hits = call(registry, ctx, "search_blocks", {"query": "tumor"})["hits"]
    assert hits
    assert hits[0]["paper_id"] == corpus.paper_id
    assert hits[0]["locator"] == "Results"
    scoped = call(
        registry,
        ctx,
        "search_blocks",
        {"query": "tumor", "paper_ids": [corpus.second_paper_id]},
    )["hits"]
    assert scoped == []


def test_get_paper_and_read_paper(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    paper = call(registry, ctx, "get_paper", {"paper_id": corpus.paper_id})
    assert paper["paper_id"] == corpus.paper_id
    assert paper["payload"]["title"] == "Compound X reduces tumor growth"
    assert paper["has_artifact"] is True
    assert paper["text_chars"] == len(corpus.text)
    assert paper["claims_count"] >= 1
    assert paper["coverage"] == []
    slice_ = call(
        registry,
        ctx,
        "read_paper",
        {"paper_id": corpus.paper_id, "offset": 0, "limit": 10},
    )
    assert slice_["text"] == corpus.text[:10]
    assert slice_["total_chars"] == len(corpus.text)
    assert slice_["truncated"] is True
    too_long = registry.call_tool(
        "read_paper",
        {"paper_id": corpus.paper_id, "limit": 12001},
        context=ctx,
    )
    assert not too_long.ok
    assert "1..12000" in too_long.error
    missing = registry.call_tool("read_paper", {"paper_id": "no-paper"}, context=ctx)
    assert not missing.ok


def test_claim_read_tools(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    claims = call(registry, ctx, "list_paper_claims", {"paper_id": corpus.paper_id})["claims"]
    assert [claim["id"] for claim in claims] == [corpus.claim_id]
    claim = call(registry, ctx, "get_claim", {"claim_id": corpus.claim_id})
    assert claim["payload"]["citation_token"]
    assert claim["payload"]["quote"] == corpus.quote
    missing = registry.call_tool("get_claim", {"claim_id": "no-claim"}, context=ctx)
    assert not missing.ok


def test_list_conflicts_and_hypotheses(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    conflicts = call(registry, ctx, "list_conflicts", {})
    assert conflicts["claims"] == 2
    assert isinstance(conflicts["pairs"], list)
    assert isinstance(conflicts["summary"], dict)
    assert call(registry, ctx, "list_hypotheses", {})["hypotheses"] == []
    assert call(registry, ctx, "list_hypotheses", {"topic_id": "topic-17"})["hypotheses"] == []


def test_record_claim_with_exact_quote(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    quote = "The result is clear"
    start = corpus.text.index(quote)
    recorded = call(
        registry,
        ctx,
        "record_claim",
        {
            "paper_id": corpus.paper_id,
            "text": "The compound reduced tumor growth clearly.",
            "quote": quote,
            "locator": "Results, p. 1",
            "facets": FACETS,
        },
    )
    assert recorded["quote_offsets"] == [start, start + len(quote)]
    assert recorded["citation_token"]
    claim = call(registry, ctx, "get_claim", {"claim_id": recorded["claim_id"]})["payload"]
    assert claim["quote_offsets"] == [start, start + len(quote)]
    assert claim["citation_token"] == recorded["citation_token"]
    lineage = claim["lineage"]
    assert lineage["tool"] == "record_claim"
    assert lineage["agent"] == "researcher"
    assert lineage["model"] == "test-model"
    assert lineage["prompt_version"] == "test-prompt"
    assert lineage["run_id"] == corpus.run_id


def test_record_claim_refuses_bad_or_missing_quote(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    base_args = {
        "paper_id": corpus.paper_id,
        "text": "A fabricated claim.",
        "locator": "Results, p. 1",
        "facets": FACETS,
    }
    bad = registry.call_tool(
        "record_claim", {**base_args, "quote": "growth increased dramatically"}, context=ctx
    )
    assert not bad.ok
    assert "quote not found" in bad.error
    missing = registry.call_tool("record_claim", {**base_args, "quote": ""}, context=ctx)
    assert not missing.ok
    wrong_facets = registry.call_tool(
        "record_claim",
        {**base_args, "quote": corpus.quote, "facets": {"direction": 3}},
        context=ctx,
    )
    assert not wrong_facets.ok


def test_record_coverage_upserts_from_context(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    args = {
        "paper_id": corpus.paper_id,
        "pass_kind": "agent-read",
        "scope_key": "results",
        "claims_written": 1,
        "truncated": False,
        "omitted_locators": ["Discussion"],
    }
    recorded = call(registry, ctx, "record_coverage", args)
    paper_entity = corpus.kernel.corpus().get(corpus.paper_id)
    assert paper_entity is not None
    assert recorded["artifact_sha256"] == paper_entity.payload["artifact_sha256"]
    assert recorded["schema_sha256"] == "schema-17"
    assert recorded["prompt_version"] == "test-prompt"
    assert recorded["model"] == "test-model"
    assert recorded["run_id"] == corpus.run_id
    assert recorded["omitted_locators"] == ["Discussion"]
    paper = call(registry, ctx, "get_paper", {"paper_id": corpus.paper_id})
    assert len(paper["coverage"]) == 1
    call(registry, ctx, "record_coverage", {**args, "claims_written": 2})
    paper = call(registry, ctx, "get_paper", {"paper_id": corpus.paper_id})
    assert len(paper["coverage"]) == 1
    assert paper["coverage"][0]["claims_written"] == 2
    no_run = registry.call_tool("record_coverage", args, context=ctx_for(corpus, run_id=""))
    assert not no_run.ok


def test_record_decision_persists_call_metadata(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    decision = call(
        registry,
        ctx,
        "record_decision",
        {
            "stage": "verify",
            "subject_kind": "paper",
            "subject_id": corpus.paper_id,
            "action": "verified",
            "reason": "quote matched the artifact",
            "payload": {"source": "agent"},
        },
    )
    rows = list_decisions(corpus.kernel, corpus.run_id)
    row = rows[-1]
    assert row["id"] == decision["decision_id"]
    assert row["call_digest"] == "call-17"
    assert row["response_digest"] == "response-17"
    assert row["model"] == "test-model"
    assert row["system_fingerprint"] == "fp-17"
    assert row["cached"] is False
    assert row["prompt_tokens"] == 11
    assert row["completion_tokens"] == 7
    assert row["payload"] == {"source": "agent"}
    listed = call(registry, ctx, "list_run_decisions", {"stage": "verify"})["decisions"]
    assert [item["id"] for item in listed] == [decision["decision_id"]]
    old_vocab = registry.call_tool(
        "record_decision",
        {
            "stage": "plan",
            "subject_kind": "paper",
            "subject_id": corpus.paper_id,
            "action": "verified",
            "reason": "not in the closed vocabulary",
        },
        context=ctx,
    )
    assert not old_vocab.ok
    assert "must be one of" in old_vocab.error


def test_hypothesis_evidence_and_version_workflow(corpus: Corpus) -> None:
    registry = build_registry()
    ctx = ctx_for(corpus)
    created = call(
        registry,
        ctx,
        "create_hypothesis",
        {"text": "Compound X reduces tumor growth", "note": "from two papers"},
    )
    hypothesis_id = created["hypothesis_id"]
    evidence = call(
        registry,
        ctx,
        "add_evidence",
        {
            "hypothesis_id": hypothesis_id,
            "claim_id": corpus.claim_id,
            "relation": "supports",
            "confidence": 0.8,
            "certainty": "high",
            "certainty_reasons": [],
            "justification": "quote verified against the artifact",
        },
    )
    assert evidence["relation"] == "supports"
    assert evidence["confidence"] == 0.8
    hypothesis = call(registry, ctx, "get_hypothesis", {"hypothesis_id": hypothesis_id})
    assert hypothesis["payload"]["text"] == "Compound X reduces tumor growth"
    assert len(hypothesis["versions"]) == 1
    assert len(hypothesis["evidence"]) == 1
    listed = call(registry, ctx, "list_hypotheses", {})["hypotheses"]
    assert [item["id"] for item in listed] == [hypothesis_id]
    updated = call(
        registry, ctx, "update_hypothesis", {"hypothesis_id": hypothesis_id, "status": "supported"}
    )
    assert updated["version"] == 2
    hypothesis = call(registry, ctx, "get_hypothesis", {"hypothesis_id": hypothesis_id})
    assert len(hypothesis["versions"]) == 2
    assert hypothesis["payload"]["status"] == "supported"


def test_writes_require_run_and_refuse_unknown_entities(corpus: Corpus) -> None:
    registry = build_registry()
    no_run = ctx_for(corpus, run_id="")
    write_calls = (
        (
            "record_claim",
            {
                "paper_id": corpus.paper_id,
                "text": "x",
                "quote": corpus.quote,
                "locator": "p1",
                "facets": FACETS,
            },
        ),
        (
            "record_coverage",
            {
                "paper_id": corpus.paper_id,
                "pass_kind": "p",
                "scope_key": "s",
                "claims_written": 0,
                "truncated": False,
                "omitted_locators": [],
            },
        ),
        (
            "record_decision",
            {
                "stage": "verify",
                "subject_kind": "paper",
                "subject_id": "x",
                "action": "verified",
                "reason": "r",
            },
        ),
        ("create_hypothesis", {"text": "h"}),
        (
            "add_evidence",
            {
                "hypothesis_id": "h",
                "claim_id": corpus.claim_id,
                "relation": "supports",
                "confidence": 1.0,
                "certainty": "high",
                "certainty_reasons": [],
                "justification": "j",
            },
        ),
        ("update_hypothesis", {"hypothesis_id": "h", "status": "blocked"}),
        (
            "record_synthesis",
            {
                "text": "s",
                "cited_claim_ids": [],
                "hypothesis_ids": [],
                "limitations": [],
                "open_questions": [],
                "confidence": "low",
            },
        ),
    )
    for name, args in write_calls:
        outcome = registry.call_tool(name, args, context=no_run)
        assert not outcome.ok, name
        assert "run_id" in outcome.error
    ctx = ctx_for(corpus)
    unknown_hypothesis = registry.call_tool(
        "add_evidence",
        {
            "hypothesis_id": "h-does-not-exist",
            "claim_id": corpus.claim_id,
            "relation": "supports",
            "confidence": 1.0,
            "certainty": "high",
            "certainty_reasons": [],
            "justification": "j",
        },
        context=ctx,
    )
    assert not unknown_hypothesis.ok
    assert "unknown hypothesis" in unknown_hypothesis.error
    unknown_claim = registry.call_tool(
        "record_synthesis",
        {
            "text": "s",
            "cited_claim_ids": ["claim-does-not-exist"],
            "hypothesis_ids": [],
            "limitations": [],
            "open_questions": [],
            "confidence": "low",
        },
        context=ctx,
    )
    assert not unknown_claim.ok
    too_long = registry.call_tool(
        "record_synthesis",
        {
            "text": "x" * 5000,
            "cited_claim_ids": [],
            "hypothesis_ids": [],
            "limitations": [],
            "open_questions": [],
            "confidence": "low",
        },
        context=ctx,
    )
    assert not too_long.ok
    assert "Traceback" not in too_long.error
