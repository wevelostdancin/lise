"""Wave 2: deep read, canonical full text with its own StudyContext."""

from __future__ import annotations

import asyncio

from lise.artifacts import ArtifactStore
from lise.extractor import MAX_PROMPT_CHARS, ExtractorClient, build_extraction_prompt
from lise.kernel import LiseStore
from lise.service import attach_context
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.harvesting import (
    HarvestReport,
    claims_from_response,
    compile_contexts_salvaging,
    complete,
    normalized_facet_claims,
    record_coverage,
    record_extraction,
    refused_arm_claim_refs,
    write_claims,
)

__all__ = ["Tier2FullTextHarvester"]

FULLTEXT_MAX_CHARS = MAX_PROMPT_CHARS


class Tier2FullTextHarvester:
    """Extract StudyContext + claims from full texts; write through one committer."""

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
        concurrency: int = 4,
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
            max_chars=FULLTEXT_MAX_CHARS,
            domain=self._domain,
            include_contexts=True,
        )
        raw = await complete(self._extractor, prompt)
        if ledger is not None:
            ledger.record_call(
                prompt_tokens=raw.prompt_tokens, completion_tokens=raw.completion_tokens
            )
        # Arms are written before the claims that name them: a claim stores the
        # arm's id, and an id that does not exist yet cannot be attached. A claim
        # naming an arm outside this mapping is rejected by the compiler.
        # A bad arm costs the arm, not the paper: the refused arms are counted
        # with the refused claims, and claims that name no arm still compile.
        contexts, refused_arms, refused_names = compile_contexts_salvaging(prompt, raw)
        context_ids: dict[str, str] = {}
        for context in contexts:
            context_ids[context.name] = await self._committer.submit(
                attach_context,
                self._store,
                context,
                session_id=self._session_id,
                topic_id=self._topic_id,
                artifact_store=self._artifacts,
                run_id=self._run_id,
            )
        claims, rejected, dropped, reasons, normalized = claims_from_response(
            prompt,
            raw,
            evidence_tier="full_text",
            session_id=self._session_id,
            topic_id=self._topic_id,
            run_id=self._run_id,
            context_ids=context_ids,
        )
        refs, ref_names = refused_arm_claim_refs(raw, refused_names)
        if ledger is not None:
            ledger.record_rejections(rejected)
            ledger.record_refused_arms(len(refused_arms))
        record_extraction(
            ledger,
            paper_id=paper_id,
            prompt=prompt,
            raw=raw,
            config=self._config,
            reasons=reasons,
            evidence_tier="full_text",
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
        for name in ref_names:
            await self._committer.submit(
                self._store.add_audit,
                "agent",
                "refused_arm_claim_refs",
                self._session_id,
                f"unknown context arm {name!r}",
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
            pass_kind="canonical_fulltext",
            scope_key="full",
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
            contexts=len(context_ids),
            claims_rejected=rejected,
            arms_refused=len(refused_arms),
            normalized_facets=normalized,
            flat_shape_claims=normalized_facet_claims(raw),
            dropped_response_keys=dropped,
            refused_arm_claim_refs=refs,
            calls=1,
            prompt_tokens=raw.prompt_tokens,
            completion_tokens=raw.completion_tokens,
        )
