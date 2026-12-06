"""Wave 1: the fast map over abstracts, one parallel call per paper."""

from __future__ import annotations

import asyncio

from lise.artifacts import ArtifactStore
from lise.extractor import ExtractorClient, build_extraction_prompt
from lise.kernel import LiseStore
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.harvesting import (
    HarvestReport,
    claims_from_response,
    complete,
    normalized_facet_claims,
    record_coverage,
    record_extraction,
    write_claims,
)

__all__ = ["ABSTRACT_MAX_CHARS", "Tier1AbstractHarvester"]

#: An abstract is a few thousand characters; a full-text budget would only add
#: truncation flags to a call that never sees the body anyway.
ABSTRACT_MAX_CHARS = 4_000


class Tier1AbstractHarvester:
    """Extract abstract-level claims concurrently; write through one committer."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        extractor: ExtractorClient,
        committer: SingleWriterCommitter,
        *,
        session_id: str,
        topic_id: str | None = None,
        run_id: str | None = None,
        domain: str = "biomed",
        concurrency: int = 8,
        budget: int | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._extractor = extractor
        self._config = getattr(extractor, "config", None)
        self._committer = committer
        self._session_id = session_id
        self._topic_id = topic_id
        self._run_id = run_id
        self._domain = domain
        self._concurrency = max(1, concurrency)
        self._budget = budget

    async def harvest(
        self, paper_ids: list[str], *, ledger: SpendLedger | None = None
    ) -> HarvestReport:
        semaphore = asyncio.Semaphore(self._concurrency)

        async def one(paper_id: str) -> HarvestReport:
            async with semaphore:
                if (
                    ledger is not None
                    and self._budget is not None
                    and ledger.spent_tokens >= self._budget
                ):
                    return HarvestReport()
                return await self._harvest_one(paper_id, ledger)

        reports = await asyncio.gather(*(one(paper_id) for paper_id in paper_ids))
        merged = HarvestReport()
        for report in reports:
            merged = merged.merged(report)
        return merged

    async def _harvest_one(self, paper_id: str, ledger: SpendLedger | None) -> HarvestReport:
        prompt = await asyncio.to_thread(
            build_extraction_prompt,
            self._store,
            paper_id,
            artifact_store=self._artifacts,
            max_chars=ABSTRACT_MAX_CHARS,
            domain=self._domain,
        )
        raw = await complete(self._extractor, prompt)
        if ledger is not None:
            ledger.record_call(
                prompt_tokens=raw.prompt_tokens, completion_tokens=raw.completion_tokens
            )
        claims, rejected, dropped, reasons, normalized = claims_from_response(
            prompt,
            raw,
            evidence_tier="abstract",
            session_id=self._session_id,
            topic_id=self._topic_id,
            run_id=self._run_id,
        )
        if ledger is not None:
            ledger.record_rejections(rejected)
        record_extraction(
            ledger,
            paper_id=paper_id,
            prompt=prompt,
            raw=raw,
            config=self._config,
            reasons=reasons,
            evidence_tier="abstract",
        )
        if dropped:
            await self._committer.submit(
                self._store.add_audit,
                "agent",
                "dropped_response_keys",
                self._session_id,
                "dropped extractor keys: " + ", ".join(dropped),
                self._run_id,
            )
        ids = await self._committer.submit(
            write_claims,
            self._store,
            self._artifacts,
            claims,
            session_id=self._session_id,
            topic_id=self._topic_id,
            run_id=self._run_id,
        )
        await self._committer.submit(
            record_coverage,
            self._store,
            paper_id=paper_id,
            artifact_sha256=prompt.artifact_sha256,
            pass_kind="abstract_triage",
            scope_key="abstract",
            domain=self._domain,
            prompt=prompt,
            model=raw.model,
            claims_written=len(ids),
            run_id=self._run_id,
        )
        return HarvestReport(
            papers=1,
            paper_ids=(paper_id,),
            claims=len(ids),
            claims_rejected=rejected,
            normalized_facets=normalized,
            flat_shape_claims=normalized_facet_claims(raw),
            dropped_response_keys=dropped,
            calls=1,
            prompt_tokens=raw.prompt_tokens,
            completion_tokens=raw.completion_tokens,
        )
