"""Tool registry and the thin handlers behind every agent-visible tool.

Read tools query the corpus; write tools go through the same lise services as
any other writer. A handler never raises across the boundary: call_tool turns
domain errors into ToolOutcome(ok=False, error=...).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from lise.artifacts import ArtifactStore
from lise.decisions import list_decisions
from lise.decisions import record_decision as record_decision_row
from lise.extractor import resolve_quote_offsets
from lise.models import Claim, Lineage, ValidationError
from lise.questions import get_question, list_versions
from lise.resolve import corpus_conflicts
from lise.service import (
    add_evidence,
    attach_claim,
    create_hypothesis,
    evidence_of,
    hypothesis_history,
    paper_text,
    update_hypothesis,
)
from lise.store import CoverageRecord
from lise_agents.author import Synthesis, record_synthesis
from lise_agents.types import ToolContext, ToolOutcome, ToolSpec

__all__ = ["ToolRegistry", "build_registry"]


def _string(**extra: Any) -> dict[str, Any]:
    return {"type": "string", **extra}


def _integer(**extra: Any) -> dict[str, Any]:
    return {"type": "integer", **extra}


def _number(**extra: Any) -> dict[str, Any]:
    return {"type": "number", **extra}


def _boolean(**extra: Any) -> dict[str, Any]:
    return {"type": "boolean", **extra}


def _array(items: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    return {"type": "array", "items": dict(items), **extra}


def _object(**extra: Any) -> dict[str, Any]:
    return {"type": "object", **extra}


def _schema(properties: Mapping[str, Any], required: Sequence[str]) -> dict[str, Any]:
    """One closed JSON schema: unknown keys are a refusal, not a silent drop."""
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": False,
    }


def _build_schemas() -> dict[str, dict[str, Any]]:
    """Build the input schema of each public tool once, at import time."""
    result: dict[str, dict[str, Any]] = {}

    def add(name: str, properties: Mapping[str, Any], required: Sequence[str]) -> None:
        result[name] = _schema(properties, required)

    add("get_corpus_overview", {}, ())
    add(
        "search_corpus",
        {
            "query": _string(),
            "kind": _string(enum=["paper", "claim"]),
            "limit": _integer(),
            "cursor": _string(),
        },
        ("query",),
    )
    add(
        "search_blocks",
        {
            "query": _string(),
            "paper_ids": _array(_string()),
            "limit": _integer(),
        },
        ("query",),
    )
    add("get_paper", {"paper_id": _string()}, ("paper_id",))
    add(
        "read_paper",
        {"paper_id": _string(), "offset": _integer(), "limit": _integer()},
        ("paper_id",),
    )
    add(
        "list_paper_claims",
        {"paper_id": _string(), "limit": _integer()},
        ("paper_id",),
    )
    add("get_claim", {"claim_id": _string()}, ("claim_id",))
    add(
        "list_conflicts",
        {"topic_id": _string(), "outcome_class": _string(), "limit": _integer()},
        (),
    )
    add(
        "list_hypotheses",
        {"topic_id": _string(), "limit": _integer()},
        (),
    )
    add("get_hypothesis", {"hypothesis_id": _string()}, ("hypothesis_id",))
    add("get_question", {"question_id": _string()}, ("question_id",))
    add(
        "list_run_decisions",
        {"run_id": _string(), "stage": _string(), "limit": _integer()},
        (),
    )
    add(
        "record_claim",
        {
            "paper_id": _string(),
            "text": _string(),
            "quote": _string(),
            "locator": _string(),
            "facets": _object(additionalProperties=_string()),
            "effect_metric": _string(),
            "context_id": _string(),
        },
        ("paper_id", "text", "quote", "locator", "facets"),
    )
    add(
        "record_coverage",
        {
            "paper_id": _string(),
            "pass_kind": _string(),
            "scope_key": _string(),
            "claims_written": _integer(),
            "truncated": _boolean(),
            "omitted_locators": _array(_string()),
        },
        (
            "paper_id",
            "pass_kind",
            "scope_key",
            "claims_written",
            "truncated",
            "omitted_locators",
        ),
    )
    add(
        "record_decision",
        {
            "stage": _string(enum=["retrieve", "screen", "rank", "extract", "verify", "select"]),
            "subject_kind": _string(enum=["paper", "claim", "hypothesis", "query"]),
            "subject_id": _string(),
            "action": _string(enum=["candidate", "selected", "rejected", "ranked", "verified"]),
            "reason": _string(),
            "reason_code": _string(),
            "citation_token": _string(),
            "payload": _object(),
        },
        ("stage", "subject_kind", "subject_id", "action", "reason"),
    )
    add("create_hypothesis", {"text": _string(), "note": _string()}, ("text",))
    add(
        "add_evidence",
        {
            "hypothesis_id": _string(),
            "claim_id": _string(),
            "relation": _string(),
            "confidence": _number(),
            "certainty": _string(),
            "certainty_reasons": _array(_string()),
            "justification": _string(),
        },
        (
            "hypothesis_id",
            "claim_id",
            "relation",
            "confidence",
            "certainty",
            "certainty_reasons",
            "justification",
        ),
    )
    add(
        "update_hypothesis",
        {
            "hypothesis_id": _string(),
            "status": _string(),
            "note": _string(),
            "blocked_reason": _string(),
        },
        ("hypothesis_id", "status"),
    )
    add(
        "record_synthesis",
        {
            "text": _string(),
            "cited_claim_ids": _array(_string()),
            "hypothesis_ids": _array(_string()),
            "limitations": _array(_string()),
            "open_questions": _array(_string()),
            "confidence": _string(enum=["high", "moderate", "low"]),
            "question_id": _string(),
            "note": _string(),
        },
        (
            "text",
            "cited_claim_ids",
            "hypothesis_ids",
            "limitations",
            "open_questions",
            "confidence",
        ),
    )
    return result


_SCHEMAS = _build_schemas()


def _type_ok(value: Any, expected: str) -> bool:
    """JSON-schema type check; bool is deliberately not an integer or a number."""
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, (list, tuple))
    if expected == "object":
        return isinstance(value, Mapping)
    return True


def _validate_arguments(spec: ToolSpec, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Enforce the closed schema of one tool before its handler runs."""
    if not isinstance(arguments, Mapping):
        raise ValueError("tool arguments must be an object")
    schema: Mapping[str, Any] = spec.input_schema
    properties: Mapping[str, Any] = schema.get("properties", {})
    unknown = sorted(str(key) for key in set(arguments) - set(properties))
    if unknown:
        raise ValueError(f"unknown argument(s) for {spec.name}: {', '.join(unknown)}")
    for key in schema.get("required", ()):
        if key not in arguments:
            raise ValueError(f"missing required argument {key!r} for {spec.name}")
    checked = dict(arguments)
    for key, value in checked.items():
        rule: Mapping[str, Any] = properties[key]
        expected = rule.get("type")
        if isinstance(expected, str) and not _type_ok(value, expected):
            raise ValueError(f"argument {key!r} must be {expected}")
        if "enum" in rule and value not in rule["enum"]:
            raise ValueError(f"argument {key!r} must be one of {list(rule['enum'])}")
        if expected == "array" and isinstance(rule.get("items"), Mapping):
            item_type = rule["items"].get("type")
            if isinstance(item_type, str):
                for index, item in enumerate(value):
                    if not _type_ok(item, item_type):
                        raise ValueError(f"argument {key!r}[{index}] must be {item_type}")
    return checked


def _text_arg(args: Mapping[str, Any], key: str, *, default: str = "") -> str:
    value = args.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _optional_text_arg(args: Mapping[str, Any], key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string or null")
    return value


def _int_arg(
    args: Mapping[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{key} must be in {minimum}..{maximum}, got {value}")
    return value


def _number_arg(args: Mapping[str, Any], key: str, *, default: float) -> float:
    value = args.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return float(value)


def _str_list_arg(
    args: Mapping[str, Any], key: str, *, default: Sequence[str] = ()
) -> tuple[str, ...]:
    value = args.get(key, default)
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError(f"{key} must be a list of strings")
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{key} must be a list of strings")
    return tuple(value)


def _str_mapping_arg(args: Mapping[str, Any], key: str) -> dict[str, str]:
    value = args.get(key, {})
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be an object")
    for name, item in value.items():
        if not isinstance(name, str) or not isinstance(item, str):
            raise ValueError(f"{key} must map strings to strings")
    return dict(value)


def _mapping_arg(args: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = args.get(key, {})
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be an object")
    return dict(value)


def _require_run(ctx: ToolContext, name: str) -> str:
    if not ctx.run_id:
        raise ValueError(f"{name} requires a run_id in the tool context")
    return ctx.run_id


def _require_artifacts(ctx: ToolContext, name: str) -> ArtifactStore:
    if ctx.artifacts is None:
        raise ValueError(f"{name} requires an artifact store in the tool context")
    return ctx.artifacts


def _lineage(ctx: ToolContext, tool: str) -> Lineage:
    return Lineage(
        agent=ctx.agent,
        model=ctx.model,
        prompt_version=ctx.prompt_version,
        tool=tool,
        run_id=ctx.run_id,
    )


def _coverage_dict(record: CoverageRecord) -> dict[str, Any]:
    return {
        "paper_id": record.paper_id,
        "artifact_sha256": record.artifact_sha256,
        "pass_kind": record.pass_kind,
        "scope_key": record.scope_key,
        "domain": record.domain,
        "schema_sha256": record.schema_sha256,
        "prompt_version": record.prompt_version,
        "model": record.model,
        "claims_written": record.claims_written,
        "truncated": record.truncated,
        "omitted_locators": list(record.omitted_locators),
        "run_id": record.run_id,
        "created_at": record.created_at,
    }


def _entity_dict(entity: Any) -> dict[str, Any]:
    """Render a stored corpus entity for an agent, without its internal type."""
    return {"id": entity.id, "kind": entity.kind, "payload": dict(entity.payload)}


def _load_paper(ctx: ToolContext, paper_id: str) -> Any:
    entity = ctx.store.corpus().get(paper_id)
    if entity is None or entity.kind != "paper":
        raise ValueError(f"unknown paper {paper_id!r}")
    return entity


def _h_overview(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    return dict(ctx.store.corpus().overview())


def _h_search_corpus(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    query = _text_arg(args, "query")
    kind = args.get("kind", "paper")
    if kind not in ("paper", "claim"):
        raise ValueError("kind must be 'paper' or 'claim'")
    limit = _int_arg(args, "limit", default=10, minimum=1, maximum=20)
    cursor = _optional_text_arg(args, "cursor")
    page = ctx.store.corpus().search_page(query, kind=kind, limit=limit, cursor=cursor)
    return {"hits": [asdict(hit) for hit in page.hits], "next_cursor": page.next_cursor}


def _h_search_blocks(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    query = _text_arg(args, "query")
    paper_ids = _str_list_arg(args, "paper_ids") or None
    limit = _int_arg(args, "limit", default=20, minimum=1, maximum=50)
    hits = ctx.store.corpus().search_paper_blocks(query, paper_ids=paper_ids, limit=limit)
    return {"hits": [asdict(hit) for hit in hits]}


def _h_get_paper(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    paper_id = _text_arg(args, "paper_id")
    entity = _load_paper(ctx, paper_id)
    corpus = ctx.store.corpus()
    sha = entity.payload.get("artifact_sha256")
    has_artifact = isinstance(sha, str) and bool(sha)
    artifact = ctx.store.get_artifact(sha) if has_artifact else None
    coverage = corpus.coverage_of_many([paper_id])
    return {
        "paper_id": entity.id,
        "payload": dict(entity.payload),
        "has_artifact": has_artifact,
        "text_chars": int(artifact["chars"]) if artifact is not None else 0,
        "claims_count": len(corpus.claims_of(paper_id, limit=10_000)),
        "coverage": [_coverage_dict(row) for row in coverage.get(paper_id, [])],
    }


def _h_read_paper(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    paper_id = _text_arg(args, "paper_id")
    offset = _int_arg(args, "offset", default=0, minimum=0, maximum=10**9)
    limit = _int_arg(args, "limit", default=4000, minimum=1, maximum=12000)
    entity = _load_paper(ctx, paper_id)
    text = paper_text(ctx.store, entity, artifact_store=_require_artifacts(ctx, "read_paper"))
    if text is None:
        raise ValueError(f"paper {paper_id!r} has no artifact text")
    chunk = text[offset : offset + limit]
    return {
        "paper_id": paper_id,
        "text": chunk,
        "offset": offset,
        "total_chars": len(text),
        "truncated": offset + limit < len(text),
    }


def _h_list_paper_claims(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    paper_id = _text_arg(args, "paper_id")
    limit = _int_arg(args, "limit", default=50, minimum=1, maximum=200)
    _load_paper(ctx, paper_id)
    claims = ctx.store.corpus().claims_of(paper_id, limit=limit)
    return {"claims": [_entity_dict(entity) for entity in claims]}


def _h_get_claim(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    claim_id = _text_arg(args, "claim_id")
    entity = ctx.store.corpus().get(claim_id)
    if entity is None or entity.kind != "claim":
        raise ValueError(f"unknown claim {claim_id!r}")
    return _entity_dict(entity)


def _h_list_conflicts(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    topic_id = _optional_text_arg(args, "topic_id")
    outcome_class = _optional_text_arg(args, "outcome_class")
    limit = _int_arg(args, "limit", default=20, minimum=1, maximum=200)
    return dict(
        corpus_conflicts(
            ctx.store,
            topic_id=topic_id,
            outcome_class=outcome_class,
            limit=limit,
            domain=ctx.domain,
        )
    )


def _h_list_hypotheses(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    topic_id = _optional_text_arg(args, "topic_id")
    limit = _int_arg(args, "limit", default=50, minimum=1, maximum=200)
    corpus = ctx.store.corpus()
    if topic_id:
        entities = corpus.by_topic(topic_id, kind="hypothesis")[:limit]
    else:
        entities = corpus.page(kind="hypothesis", limit=limit)
    return {"hypotheses": [_entity_dict(entity) for entity in entities]}


def _h_get_hypothesis(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    hypothesis_id = _text_arg(args, "hypothesis_id")
    entity = ctx.store.corpus().get(hypothesis_id)
    if entity is None or entity.kind != "hypothesis":
        raise ValueError(f"unknown hypothesis {hypothesis_id!r}")
    return {
        "hypothesis_id": entity.id,
        "payload": dict(entity.payload),
        "versions": hypothesis_history(ctx.store, hypothesis_id),
        "evidence": evidence_of(ctx.store, hypothesis_id),
    }


def _h_get_question(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    question_id = _text_arg(args, "question_id")
    return {
        "question": get_question(ctx.store, question_id),
        "versions": list_versions(ctx.store, question_id),
    }


def _h_list_run_decisions(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _optional_text_arg(args, "run_id") or ctx.run_id
    if not run_id:
        raise ValueError("list_run_decisions needs a run_id")
    stage = _optional_text_arg(args, "stage")
    limit = _int_arg(args, "limit", default=50, minimum=1, maximum=500)
    return {"decisions": list_decisions(ctx.store, run_id, stage=stage, limit=limit)}


def _h_record_claim(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "record_claim")
    paper_id = _text_arg(args, "paper_id")
    text = _text_arg(args, "text")
    quote = _text_arg(args, "quote").strip()
    locator = _text_arg(args, "locator")
    facets = _str_mapping_arg(args, "facets")
    effect_metric = _optional_text_arg(args, "effect_metric") or ""
    context_id = _optional_text_arg(args, "context_id")
    artifacts = _require_artifacts(ctx, "record_claim")
    paper = _load_paper(ctx, paper_id)
    source_text = paper_text(ctx.store, paper, artifact_store=artifacts)
    if source_text is None:
        raise ValueError(f"paper {paper_id!r} has no artifact text")
    offsets = resolve_quote_offsets(source_text, quote)
    claim = Claim(
        text=text,
        paper_id=paper.id,
        locator=locator,
        quote=quote,
        quote_offsets=offsets,
        facets=facets,
        effect_metric=effect_metric,
        context_id=context_id,
        lineage=_lineage(ctx, "record_claim"),
    )
    claim_id = attach_claim(
        ctx.store,
        claim,
        session_id=ctx.session_id,
        topic_id=ctx.topic_id,
        artifact_store=artifacts,
        lineage=_lineage(ctx, "record_claim"),
        run_id=run_id,
    )
    stored = ctx.store.corpus().get(claim_id)
    if stored is None:
        raise ValueError(f"claim {claim_id!r} vanished after attach")
    token = stored.payload.get("citation_token")
    return {
        "claim_id": claim_id,
        "citation_token": token if isinstance(token, str) else "",
        "quote_offsets": list(stored.payload.get("quote_offsets") or offsets),
    }


def _h_record_coverage(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "record_coverage")
    paper_id = _text_arg(args, "paper_id")
    pass_kind = _text_arg(args, "pass_kind")
    scope_key = _text_arg(args, "scope_key")
    claims_written = _int_arg(args, "claims_written", default=0, minimum=0, maximum=10**9)
    truncated = args.get("truncated")
    if not isinstance(truncated, bool):
        raise ValueError("truncated must be a boolean")
    omitted = _str_list_arg(args, "omitted_locators")
    paper = _load_paper(ctx, paper_id)
    sha = paper.payload.get("artifact_sha256")
    if not isinstance(sha, str) or not sha:
        raise ValueError(f"paper {paper_id!r} has no artifact to cover")
    record = CoverageRecord(
        paper_id=paper.id,
        artifact_sha256=sha,
        pass_kind=pass_kind,
        scope_key=scope_key,
        domain=ctx.domain,
        schema_sha256=ctx.schema_sha256,
        prompt_version=ctx.prompt_version,
        model=ctx.model,
        claims_written=claims_written,
        truncated=truncated,
        omitted_locators=omitted,
        run_id=run_id,
    )
    ctx.store.corpus().record_coverage(record)
    return _coverage_dict(record)


def _h_record_decision(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "record_decision")
    stage = _text_arg(args, "stage")
    subject_kind = _text_arg(args, "subject_kind")
    subject_id = _text_arg(args, "subject_id")
    action = _text_arg(args, "action")
    reason = _text_arg(args, "reason")
    decision_id = record_decision_row(
        ctx.store,
        run_id,
        stage=stage,
        subject_kind=subject_kind,
        subject_id=subject_id,
        action=action,
        reason=reason,
        reason_code=_optional_text_arg(args, "reason_code") or "",
        citation_token=_optional_text_arg(args, "citation_token") or "",
        call_digest=ctx.call_digest,
        response_digest=ctx.response_digest,
        model=ctx.model,
        system_fingerprint=ctx.system_fingerprint,
        cached=ctx.cached,
        prompt_tokens=ctx.prompt_tokens,
        completion_tokens=ctx.completion_tokens,
        payload=_mapping_arg(args, "payload"),
    )
    return {"decision_id": decision_id, "run_id": run_id}


def _h_create_hypothesis(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "create_hypothesis")
    text = _text_arg(args, "text")
    note = _optional_text_arg(args, "note")
    hypothesis_id = create_hypothesis(
        ctx.store,
        text,
        session_id=ctx.session_id,
        topic_id=ctx.topic_id,
        note=note,
        lineage=_lineage(ctx, "create_hypothesis"),
        run_id=run_id,
    )
    return {"hypothesis_id": hypothesis_id}


def _h_add_evidence(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "add_evidence")
    hypothesis_id = _text_arg(args, "hypothesis_id")
    claim_id = _text_arg(args, "claim_id")
    relation = _text_arg(args, "relation")
    confidence = _number_arg(args, "confidence", default=1.0)
    certainty = _text_arg(args, "certainty")
    reasons = _str_list_arg(args, "certainty_reasons")
    justification = _text_arg(args, "justification")
    return dict(
        add_evidence(
            ctx.store,
            hypothesis_id,
            claim_id,
            relation=relation,
            confidence=confidence,
            certainty=certainty,
            certainty_reasons=reasons,
            justification=justification,
            session_id=ctx.session_id,
            run_id=run_id,
        )
    )


def _h_update_hypothesis(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "update_hypothesis")
    hypothesis_id = _text_arg(args, "hypothesis_id")
    status = _text_arg(args, "status")
    return dict(
        update_hypothesis(
            ctx.store,
            hypothesis_id,
            status=status,
            note=_optional_text_arg(args, "note"),
            blocked_reason=_optional_text_arg(args, "blocked_reason"),
            session_id=ctx.session_id,
            run_id=run_id,
        )
    )


def _h_record_synthesis(ctx: ToolContext, args: Mapping[str, Any]) -> dict[str, Any]:
    run_id = _require_run(ctx, "record_synthesis")
    synthesis = Synthesis(
        text=_text_arg(args, "text"),
        cited_claim_ids=_str_list_arg(args, "cited_claim_ids"),
        hypothesis_ids=_str_list_arg(args, "hypothesis_ids"),
        limitations=_str_list_arg(args, "limitations"),
        open_questions=_str_list_arg(args, "open_questions"),
        confidence=_text_arg(args, "confidence"),
    )
    return record_synthesis(
        ctx.store,
        question_id=_optional_text_arg(args, "question_id"),
        question_text=ctx.question,
        domain=ctx.domain,
        topic_id=ctx.topic_id,
        synthesis=synthesis,
        run_id=run_id,
        session_id=ctx.session_id,
        config_state={
            "model": ctx.model,
            "prompt_version": ctx.prompt_version,
            "seed": ctx.seed,
            "temperature": ctx.temperature,
        },
        note=_optional_text_arg(args, "note") or "",
    )


class ToolRegistry:
    """One set of handlers shared by the in-process agent and the MCP server."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not isinstance(spec, ToolSpec):
            raise ValueError("spec must be a ToolSpec")
        if not spec.name:
            raise ValueError("a tool needs a non-empty name")
        if spec.name in self._specs:
            raise ValueError(f"tool {spec.name!r} is already registered")
        self._specs[spec.name] = spec

    def list_tools(self) -> tuple[ToolSpec, ...]:
        return tuple(self._specs.values())

    def tool_specs(self) -> tuple[dict[str, Any], ...]:
        """OpenAI chat-completion tool objects, ready for one chat request."""
        return tuple(
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": dict(spec.input_schema),
                },
            }
            for spec in self._specs.values()
        )

    def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        context: ToolContext | None = None,
    ) -> ToolOutcome:
        spec = self._specs.get(name)
        if spec is None:
            return ToolOutcome(ok=False, error=f"unknown tool {name!r}")
        if context is None:
            return ToolOutcome(ok=False, error="a tool call needs a ToolContext")
        try:
            checked = _validate_arguments(spec, arguments)
            data = spec.handler(context, checked)
        except (ValidationError, ValueError, KeyError, TypeError) as exc:
            return ToolOutcome(ok=False, error=str(exc))
        except Exception as exc:
            # No traceback and no internal exception type crosses this boundary.
            return ToolOutcome(ok=False, error=f"{type(exc).__name__}: {exc}")
        return ToolOutcome(ok=True, data=data)


_TOOLS: tuple[tuple[str, str, Any], ...] = (
    ("get_corpus_overview", "Counts and topic groups of the whole corpus.", _h_overview),
    (
        "search_corpus",
        "Search papers or claims by text, one keyset page at a time.",
        _h_search_corpus,
    ),
    ("search_blocks", "Find passages indexed by paper section blocks.", _h_search_blocks),
    ("get_paper", "Read paper metadata, artifact size, claim count and coverage.", _h_get_paper),
    ("read_paper", "Read an exact slice of a paper's verified artifact text.", _h_read_paper),
    ("list_paper_claims", "List claims read out of one paper.", _h_list_paper_claims),
    ("get_claim", "Read one verified claim and its citation token.", _h_get_claim),
    ("list_conflicts", "Find cross-paper disagreements on comparable claims.", _h_list_conflicts),
    ("list_hypotheses", "List hypotheses, optionally in one topic.", _h_list_hypotheses),
    ("get_hypothesis", "Read a hypothesis with its versions and evidence.", _h_get_hypothesis),
    ("get_question", "Read a research question and every answer version.", _h_get_question),
    ("list_run_decisions", "Read one run's append-only decision journal.", _h_list_run_decisions),
    (
        "record_claim",
        "Record a claim from a verbatim quote; offsets are computed here.",
        _h_record_claim,
    ),
    ("record_coverage", "Upsert the coverage ledger for one paper artifact.", _h_record_coverage),
    (
        "record_decision",
        "Append one explained decision with model-call digests.",
        _h_record_decision,
    ),
    ("create_hypothesis", "Open a new hypothesis at version 1.", _h_create_hypothesis),
    ("add_evidence", "Link a claim to a hypothesis as evidence.", _h_add_evidence),
    ("update_hypothesis", "Append a hypothesis status version.", _h_update_hypothesis),
    ("record_synthesis", "Append a synthesis as a new answer version.", _h_record_synthesis),
)


def build_registry() -> ToolRegistry:
    """Register the 19 agent tools; read and write go through lise itself."""
    registry = ToolRegistry()
    for name, description, handler in _TOOLS:
        registry.register(
            ToolSpec(
                name=name,
                description=description,
                input_schema=_SCHEMAS[name],
                handler=handler,
            )
        )
    return registry
