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
) -> tuple[list[dict[str, Any]], int]:
    """Compile the claims of one response and stamp their evidence layer."""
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


def compile_contexts(prompt: ExtractionPrompt, raw: RawExtraction) -> list[StudyContext]:
    """Turn the contexts of one response into validated StudyContext records."""
    data = _response_object(raw)
    items = data.get("contexts") or []
    if not isinstance(items, list):
        raise ValidationError("contexts must be a list")
    contexts: list[StudyContext] = []
    for index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise ValidationError(f"contexts[{index}] must be an object")
        quote = str(item.get("quote") or "").strip()
        start, end = resolve_quote_offsets(prompt.text, quote)
        start, end = prompt.source_offsets(start, end)
        contexts.append(
            StudyContext(
                paper_id=prompt.paper_id,
                name=str(item.get("name") or f"arm_{index}"),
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
        )
    return contexts


def schema_sha256(prompt_text: str) -> str:
    return hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:12]
