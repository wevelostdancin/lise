"""Shared plumbing for the harvesting waves: prompt, compile, write, coverage."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from lise.artifacts import ArtifactStore
from lise.extractor import (
    ExtractionPrompt,
    ExtractorClient,
    RawExtraction,
    compile_extract_batch,
    resolve_quote_offsets,
)
from lise.kernel import LiseStore
from lise.models import Claim, StudyContext, ValidationError
from lise.service import attach_claim
from lise.store import CoverageRecord

__all__ = [
    "HarvestReport",
    "claims_from_response",
    "compile_contexts",
    "compile_contexts_salvaging",
    "complete",
    "record_coverage",
    "write_claims",
]


@dataclass(frozen=True)
class HarvestReport:
    """One wave's typed counters; nothing about a wave is remembered in prose."""

    papers: int = 0
    paper_ids: tuple[str, ...] = ()
    claims: int = 0
    contexts: int = 0
    rejected: int = 0
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def merged(self, other: HarvestReport) -> HarvestReport:
        return HarvestReport(
            papers=self.papers + other.papers,
            paper_ids=self.paper_ids + other.paper_ids,
            claims=self.claims + other.claims,
            contexts=self.contexts + other.contexts,
            rejected=self.rejected + other.rejected,
            calls=self.calls + other.calls,
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
        )


async def complete(extractor: ExtractorClient, prompt: ExtractionPrompt) -> RawExtraction:
    """Call the transport off the event loop; the swarm never blocks on IO."""
    return await asyncio.to_thread(extractor.complete, prompt)


def _response_object(raw: RawExtraction) -> Mapping[str, Any]:
    try:
        data = json.loads(raw.raw_json)
    except (ValueError, TypeError) as exc:
        raise ValidationError(f"extractor response is not JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("extractor response must be an object")
    return data


def claims_from_response(
    prompt: ExtractionPrompt,
    raw: RawExtraction,
    *,
    evidence_tier: str,
    session_id: str,
    topic_id: str | None = None,
    run_id: str | None = None,
    context_ids: Mapping[str, str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Compile the claims of one response and stamp their evidence layer.

    `context_ids` is the arm mapping the caller already wrote: a claim that
    names an arm outside it is a rejected claim, never a claim with a null
    context that would be compared against the wrong conditions.
    """
    data = _response_object(raw)
    claims_only = json.dumps({"claims": data.get("claims", [])})
    batch = compile_extract_batch(
        prompt,
        RawExtraction(
            raw_json=claims_only,
            model=raw.model,
            system_fingerprint=raw.system_fingerprint,
            prompt_tokens=raw.prompt_tokens,
            completion_tokens=raw.completion_tokens,
            cached=raw.cached,
        ),
        session_id=session_id,
        topic_id=topic_id,
        run_id=run_id,
        context_ids=context_ids,
    )
    stamped = [{**payload, "evidence_tier": evidence_tier} for payload in batch.claims]
    return stamped, len(batch.rejected)


def write_claims(
    store: LiseStore,
    artifacts: ArtifactStore,
    claims: Sequence[Mapping[str, Any]],
    *,
    session_id: str,
    topic_id: str | None,
    run_id: str | None,
) -> list[str]:
    """Attach compiled claims; the quote is verified against the artifact here."""
    ids: list[str] = []
    for payload in claims:
        ids.append(
            attach_claim(
                store,
                Claim(**dict(payload)),
                session_id=session_id,
                topic_id=topic_id,
                artifact_store=artifacts,
                run_id=run_id,
            )
        )
    return ids


def record_coverage(
    store: LiseStore,
    *,
    paper_id: str,
    artifact_sha256: str,
    pass_kind: str,
    scope_key: str,
    domain: str,
    prompt: ExtractionPrompt,
    model: str,
    claims_written: int,
    run_id: str | None,
) -> None:
    """Close one reading pass in the memory ledger."""
    store.corpus().record_coverage(
        CoverageRecord(
            paper_id=paper_id,
            artifact_sha256=artifact_sha256,
            pass_kind=pass_kind,
            scope_key=scope_key,
            domain=domain,
            schema_sha256=prompt.schema_sha256,
            prompt_version=prompt.prompt_version,
            model=model,
            claims_written=claims_written,
            truncated=prompt.truncated,
            omitted_locators=prompt.omitted,
            run_id=run_id,
        )
    )


def _context_from_item(
    prompt: ExtractionPrompt, item: Mapping[str, Any], index: int, names: set[str]
) -> StudyContext:
    """Validate one arm; the caller decides whether a refusal is fatal."""
    raw_name = item.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        # The arm name is the join key a claim uses to point at this experiment.
        # Inventing "arm_0" would silently bind a claim that cites "arm_1" to the
        # second arm's conditions, so an unnamed arm is refused, not repaired.
        raise ValidationError(f"contexts[{index}] must name its arm")
    name = raw_name.strip()
    if name in names:
        raise ValidationError(f"duplicate context arm name {name!r}")
    quote = str(item.get("quote") or "").strip()
    start, end = resolve_quote_offsets(prompt.text, quote)
    start, end = prompt.source_offsets(start, end)
    return StudyContext(
        paper_id=prompt.paper_id,
        name=name,
        system=str(item.get("system") or ""),
        study_type=str(item.get("study_type") or ""),
        intervention=str(item.get("intervention") or ""),
        locator=str(item.get("locator") or "Methods"),
        quote=quote,
        quote_offsets=(start, end),
        comparator=str(item.get("comparator") or ""),
        dosage_regime=str(item.get("dosage_regime") or ""),
        assay_method=str(item.get("assay_method") or ""),
        sample_size=str(item.get("sample_size") or ""),
        pitfalls=tuple(str(value) for value in item.get("pitfalls") or ()),
    )


def compile_contexts_salvaging(
    prompt: ExtractionPrompt, raw: RawExtraction
) -> tuple[list[StudyContext], tuple[str, ...]]:
    """Validate every arm on its own; a bad arm costs the arm, not the paper.

    A context quote the model paraphrased is a refused arm: it is named in the
    returned reasons and its claims are refused later by the arm compiler, so
    nothing is attached to conditions nobody verified. One bad arm must not
    erase the paper's claims, because the claims that name no arm are still
    valid evidence.
    """
    data = _response_object(raw)
    items = data.get("contexts") or []
    if not isinstance(items, list):
        raise ValidationError("contexts must be a list")
    contexts: list[StudyContext] = []
    rejected: list[str] = []
    names: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            rejected.append(f"contexts[{index}]: not an object")
            continue
        try:
            context = _context_from_item(prompt, item, index, names)
        except ValidationError as exc:
            rejected.append(f"contexts[{index}]: {exc}")
            continue
        names.add(context.name)
        contexts.append(context)
    return contexts, tuple(rejected)


def compile_contexts(prompt: ExtractionPrompt, raw: RawExtraction) -> list[StudyContext]:
    """Turn the contexts of one response into validated StudyContext records.

    Arm names are the keys a claim uses to point at one experiment, so a blank or
    repeated name is refused: a mapping that silently keeps the last arm would
    attach a claim to the wrong conditions. This is the all-or-nothing form; the
    harvester uses the salvaging one so one bad arm cannot erase a paper.
    """
    contexts, rejected = compile_contexts_salvaging(prompt, raw)
    if rejected:
        raise ValidationError(rejected[0])
    return contexts


def schema_sha256(prompt_text: str) -> str:
    return hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:12]
