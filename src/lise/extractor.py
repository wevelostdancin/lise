"""Three-phase seam between a verified artifact and a validated extract batch.

The model never computes character offsets: it returns a verbatim quote, and
lise resolves that quote against the exact text the model saw. Nothing in this
module calls the network; an ExtractorClient is supplied by the caller.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from lise.artifacts import ArtifactStore
from lise.extract import ExtractBatch
from lise.kernel import LiseStore
from lise.models import (
    EFFECT_DIRECTIONS,
    FACET_KEYS,
    STUDY_TYPES,
    Lineage,
    ValidationError,
    canonical_payload,
)
from lise.service import paper_text

__all__ = [
    "EXTRACTION_SYSTEM_PROMPT",
    "MAX_PROMPT_CHARS",
    "PROMPT_VERSION",
    "RESPONSE_FORMAT",
    "SCHEMA_SHA256",
    "ExtractionPrompt",
    "ExtractorClient",
    "RawExtraction",
    "build_extraction_prompt",
    "compile_extract_batch",
    "resolve_quote_offsets",
]

#: The model's answer shape: one object, not a stream of loose claims.
RESPONSE_FORMAT: Mapping[str, str] = {"type": "json_object"}

_SHAPE = '{"claims": [{"text": "...", "quote": "...", "locator": "...", "facets": {...}}]}'

#: The whole task fits in one system message; the user message carries the paper.
EXTRACTION_SYSTEM_PROMPT = (
    "Extract atomic claims from the scientific paper's full text. Return exactly one "
    "JSON object shaped like "
    + _SHAPE
    + ". Each claim has a short assertion (text), the exact sentence or passage it was "
    "read from (quote), a citable locator, and optional structured facets.\n"
    "The quote must be a verbatim substring of the text: copy it character for "
    "character, with no paraphrase, ellipsis, normalization or invented offsets. "
    "You must never return character offsets.\n"
    "Facets are optional and closed. Use only these keys: "
    + ", ".join(sorted(FACET_KEYS))
    + ". The direction facet must be one of: "
    + ", ".join(sorted(EFFECT_DIRECTIONS))
    + ". The study_type facet must be one of: "
    + ", ".join(sorted(STUDY_TYPES))
    + ". Omit a facet you cannot read from the text rather than guess it.\n"
    "Answer with JSON only, with no prose before or after it."
)

#: The fixed opening of the user message; part of the versioned prompt material.
_USER_PREAMBLE = "Extract the atomic claims of this paper. The text below is verbatim.\n"

#: sha256 over every fixed piece of the prompt, truncated to 12 hex characters.
#: The paper text and title are per-call data, not template, so they stay out.
PROMPT_VERSION = hashlib.sha256(
    (
        EXTRACTION_SYSTEM_PROMPT
        + "\n"
        + _USER_PREAMBLE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]

_SCHEMA_MATERIAL = json.dumps(
    {
        "effect_directions": sorted(EFFECT_DIRECTIONS),
        "facet_keys": sorted(FACET_KEYS),
        "study_types": sorted(STUDY_TYPES),
    },
    sort_keys=True,
    separators=(",", ":"),
)

#: sha256 over the sorted closed vocabularies, truncated to 12 hex characters.
SCHEMA_SHA256 = hashlib.sha256(_SCHEMA_MATERIAL.encode("utf-8")).hexdigest()[:12]

#: A prompt carries the text the model actually saw; long papers get a prefix.
MAX_PROMPT_CHARS = 40_000


@dataclass(frozen=True)
class ExtractionPrompt:
    """The deterministic input to one model call, including the exact text seen."""

    paper_id: str
    artifact_sha256: str
    prompt_version: str
    schema_sha256: str
    text: str
    messages: tuple[Mapping[str, str], ...]
    response_format: Mapping[str, Any]
    truncated: bool = False


@dataclass(frozen=True)
class RawExtraction:
    """One model response, before any claim is validated or written."""

    raw_json: str
    model: str = ""
    system_fingerprint: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    cached: bool = False
    response_sha256: str = ""


class ExtractorClient(Protocol):
    """A transport for one prompt; no implementation is needed in this increment."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...


def build_extraction_prompt(
    store: LiseStore,
    paper_id: str,
    *,
    artifact_store: ArtifactStore | None,
    max_chars: int = MAX_PROMPT_CHARS,
) -> ExtractionPrompt:
    """Build the prompt for one non-retracted paper with a verified artifact.

    The prompt carries the exact normalized text the model will see, so a quote
    returned by the model can be resolved to offsets without re-reading the
    artifact. Long papers are truncated to a prefix, at a line boundary when
    that keeps most of the budget, and the flag says so.
    """
    paper = store.corpus().get(paper_id)
    if paper is None:
        raise ValidationError(f"unknown paper {paper_id!r}")
    if paper.kind != "paper":
        raise ValidationError(f"record {paper_id!r} is not a paper")
    if paper.payload.get("is_retracted"):
        raise ValidationError(f"paper {paper_id!r} is retracted")

    text = paper_text(store, paper, artifact_store=artifact_store)
    if text is None:
        raise ValidationError(
            f"paper {paper_id!r} has no artifact: an unverifiable quote is not provenance"
        )
    sha = str(paper.payload["artifact_sha256"])

    truncated = len(text) > max_chars
    excerpt = text[:max_chars]
    if truncated:
        boundary = excerpt.rfind("\n")
        if boundary >= int(max_chars * 0.8):
            excerpt = excerpt[:boundary]

    title = str(paper.payload.get("title") or "")
    year = str(paper.payload.get("year") or "")
    user_message = (
        _USER_PREAMBLE + "Title: " + title + "\nYear: " + year + "\n\nFull text:\n" + excerpt
    )
    return ExtractionPrompt(
        paper_id=paper_id,
        artifact_sha256=sha,
        prompt_version=PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=excerpt,
        messages=(
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ),
        response_format=dict(RESPONSE_FORMAT),
        truncated=truncated,
    )


def resolve_quote_offsets(text: str, quote: str) -> tuple[int, int]:
    """Find the first exact occurrence of a stripped quote in the text."""
    stripped = quote.strip()
    if not stripped:
        raise ValidationError("a claim needs a non-empty quote")
    start = text.find(stripped)
    if start < 0:
        raise ValidationError(f"quote not found in the paper text: {stripped[:40]!r}")
    return start, start + len(stripped)


_CLAIM_KEYS = frozenset({"text", "quote", "locator", "facets"})
_RESPONSE_KEYS = frozenset({"claims", "entities"})


def _required(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    return value.strip()


def _compile_claim(item: object, prompt: ExtractionPrompt) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise ValidationError("claim must be an object")
    unknown = set(item) - _CLAIM_KEYS
    if unknown:
        raise ValidationError(f"unknown claim key(s) {', '.join(sorted(unknown))}")
    text = _required(item.get("text"), "text")
    raw_quote = _required(item.get("quote"), "quote")
    locator = _required(item.get("locator"), "locator")
    start, end = resolve_quote_offsets(prompt.text, raw_quote)
    quote = raw_quote.strip()
    body = {
        "text": text,
        "paper_id": prompt.paper_id,
        "locator": locator,
        "quote": quote,
        "quote_offsets": [start, end],
        "facets": item.get("facets"),
    }
    return canonical_payload("claim", body)


def compile_extract_batch(
    prompt: ExtractionPrompt,
    raw: RawExtraction,
    *,
    session_id: str,
    topic_id: str | None = None,
    run_id: str | None = None,
    lineage: Lineage | None = None,
) -> ExtractBatch:
    """Turn one model response into a validated batch, or refuse it wholesale.

    Offsets are computed here, never trusted from the model. Every refusal
    names the claim index so a bad response can be repaired or audited.
    """
    try:
        data = json.loads(raw.raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"model response is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("model response must be a JSON object")
    unknown = set(data) - _RESPONSE_KEYS
    if unknown:
        raise ValidationError(f"unknown response key(s) {', '.join(sorted(unknown))}")

    raw_claims = data.get("claims", [])
    if not isinstance(raw_claims, (list, tuple)):
        raise ValidationError("claims must be a list")
    claims: list[dict[str, Any]] = []
    for index, item in enumerate(raw_claims):
        try:
            claims.append(_compile_claim(item, prompt))
        except ValidationError as exc:
            raise ValidationError(f"claim[{index}]: {exc}") from exc

    raw_entities = data.get("entities", [])
    if not isinstance(raw_entities, (list, tuple)):
        raise ValidationError("entities must be a list")
    entities: list[dict[str, Any]] = []
    for index, item in enumerate(raw_entities):
        try:
            if not isinstance(item, Mapping):
                raise ValidationError("entity must be an object")
            entities.append(canonical_payload("entity", item))
        except ValidationError as exc:
            raise ValidationError(f"entity[{index}]: {exc}") from exc

    return ExtractBatch(
        session_id=session_id,
        claims=tuple(claims),
        entities=tuple(entities),
        mentions=(),
        topic_id=topic_id,
        run_id=run_id,
        lineage=lineage,
    )
