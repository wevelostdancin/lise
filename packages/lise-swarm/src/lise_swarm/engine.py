"""The swarm engine: plan, three waves, delta, manifest, replay.

One run writes typed rows to one corpus through one committer and leaves a
manifest behind. Replay reads that manifest and rebuilds the result without a
single extractor call, which is what makes a run auditable after the fact.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lise.artifacts import ArtifactStore
from lise.decisions import decision_digest, record_decision
from lise.extractor import PROMPT_VERSION, ExtractorClient
from lise.falsify import FalsifierClient, falsify
from lise.kernel import LiseStore
from lise.llm import LlmConfig
from lise.models import ValidationError
from lise.resolve import CONFLICT_VERDICTS, corpus_conflicts
from lise.service import create_hypothesis, paper_text
from lise_lake.retriever import LakeRetriever
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.grounding import EntityReport, attach_run_entities
from lise_swarm.harvester_abstract import ABSTRACT_MAX_CHARS, Tier1AbstractHarvester
from lise_swarm.harvester_fulltext import Tier2FullTextHarvester
from lise_swarm.materializer import LakeMaterializer
from lise_swarm.models import (
    ResearchPlan,
    ResearchQuery,
    ResearchResult,
    SpendSummary,
    SwarmEvent,
    VerdictProof,
    ZoomReport,
    plan_from_dict,
    plan_to_dict,
)
from lise_swarm.planner import QueryPlanner, Tier0Selector
from lise_swarm.prisma_log import SelectionEntry, prisma_summary, record_selection
from lise_swarm.verdict_proof import build_verdict_proofs
from lise_swarm.zoom_in import Tier3ZoomInExtractor

__all__ = [
    "LEGACY_MANIFEST_FORMAT",
    "MANIFEST_FORMAT",
    "EmptyPoolError",
    "ResearchSwarm",
    "verify_manifest",
]

_LOG = logging.getLogger("lise_swarm.engine")

MANIFEST_FORMAT = "lise.swarm/2"
LEGACY_MANIFEST_FORMAT = "lise.swarm/1"


def verify_manifest(
    payload: Mapping[str, Any], run_id: str, store: LiseStore | None = None
) -> None:
    """Validate a stored manifest in audit-replay mode; never re-run the model.

    Format /2 pins the decision journal: the recorded decisions_sha256 must
    match the rows in the database. Legacy /1 predates pinning, stays readable
    and is reported as unpinned rather than silently trusted.
    """
    fmt = payload.get("format")
    if fmt not in (MANIFEST_FORMAT, LEGACY_MANIFEST_FORMAT):
        raise ValidationError(f"run {run_id} has an unknown manifest format")
    body = {key: value for key, value in payload.items() if key != "manifest_sha256"}
    if _sha256(_canonical(body)) != payload.get("manifest_sha256"):
        raise ValidationError(f"run {run_id} manifest digest does not match")
    if store is not None and fmt == MANIFEST_FORMAT:
        context = payload.get("call_context") or {}
        count, digest = decision_digest(store, run_id)
        if context.get("decisions_count") != count or context.get("decisions_sha256") != digest:
            raise ValidationError(f"run {run_id} decisions do not match the pinned digest")


class EmptyPoolError(ValidationError):
    """No paper matched the question; there is nothing to read or cite.

    A run that found nothing is an honest outcome with a code, not a completed
    run with an empty matrix that a user could mistake for evidence.
    """


def _canonical(value: Mapping[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


#: Why the materializer refused a candidate, mapped to the stage PRISMA shows.
_SKIP_STAGES = {
    "no identifier": "excluded_no_identifier",
    "no publication year": "excluded_no_year",
}

#: What the client may read when the falsifier has no report; the raw
#: ValidationError text stays in the server log.
_FALSIFICATION_HINTS = {
    "no_claims": "the run has no claims to falsify",
    "invalid_response": "the falsifier answer could not be validated",
}


def _skip_stage(reason: str) -> str:
    """The stage for a refused candidate; the reason itself stays the message."""
    if reason in _SKIP_STAGES:
        return _SKIP_STAGES[reason]
    if "license" in reason:
        return "excluded_license"
    return "excluded_no_artifact"


def _scope_delta(delta: Mapping[str, Any], pool: Sequence[str]) -> dict[str, Any]:
    """Keep only the pairs whose two claims come from this run's papers.

    The scan itself stays corpus-wide, because a pair is computed from the whole
    corpus and slicing it before the comparison would drop a real disagreement
    between two papers of the pool. What a run *reports* is its own pool: a
    second topic in the same database is not evidence about this question.
    """
    allowed = {str(paper_id) for paper_id in pool}
    pairs = [
        pair
        for pair in delta.get("pairs") or ()
        if isinstance(pair, Mapping)
        and all(str(paper_id) in allowed for paper_id in pair.get("papers") or ())
    ]
    summary = {verdict: 0 for verdict in CONFLICT_VERDICTS}
    for pair in pairs:
        verdict = str(pair.get("verdict") or "")
        if verdict in summary:
            summary[verdict] += 1
    return {**delta, "pairs": pairs, "summary": summary}


class ResearchSwarm:
    """Run one research question over the local corpus, wave by wave."""

    def __init__(
        self,
        store: LiseStore,
        artifacts: ArtifactStore,
        *,
        extractor: ExtractorClient | None = None,
        retriever: LakeRetriever | None = None,
        grounder: OntologyGrounder | None = None,
        falsifier: FalsifierClient | None = None,
        session_id: str = "swarm",
        topic_id: str | None = None,
        fulltext_root: Path | None = None,
        llm_config: LlmConfig | None = None,
    ) -> None:
        self._store = store
        self._artifacts = artifacts
        self._extractor = extractor
        self._retriever = retriever
        self._grounder = grounder
        self._falsifier = falsifier
        self._session_id = session_id
        self._topic_id = topic_id
        #: Where an open body named by the lake's `oa_body_uri` can be read.
        self._fulltext_root = Path(fulltext_root) if fulltext_root is not None else None
        self._llm_config = llm_config or getattr(extractor, "config", None)

    # -- run ---------------------------------------------------------------

    def _reserve_run_id(self, base: str) -> str:
        """Reserve a run id in one transaction before any wave writes rows.

        A reservation survives a crash, so a retry cannot inherit an aborted
        attempt's lineage rows; two concurrent runs of the same query cannot
        both pick the same id.
        """
        with self._store.write_transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS swarm_run_reservations ("
                "run_id TEXT PRIMARY KEY, created_at TEXT NOT NULL)"
            )
            candidate = base
            index = 2
            while True:
                reserved = conn.execute(
                    "SELECT 1 FROM swarm_run_reservations WHERE run_id = ?", (candidate,)
                ).fetchone()
                stored = conn.execute(
                    "SELECT 1 FROM corpus_runs WHERE id = ?", (candidate,)
                ).fetchone()
                if reserved is None and stored is None:
                    conn.execute(
                        "INSERT INTO swarm_run_reservations (run_id, created_at) VALUES (?, ?)",
                        (candidate, _now()),
                    )
                    return candidate
                candidate = f"{base}-{index}"
                index += 1

    def _finalize_run(self, run_id: str, manifest_json: str) -> None:
        """Store the completed manifest of a run registered with its log."""
        with self._store.write_transaction() as conn:
            conn.execute(
                "UPDATE corpus_runs SET payload = ? WHERE id = ?",
                (manifest_json, run_id),
            )

    def run_id_for(self, query: ResearchQuery) -> str:
        """A run id is a digest of the plan inputs, stable across replays."""
        material = _canonical(
            {
                "question": " ".join(query.question.split()),
                "domain": query.domain,
                "year_from": query.year_from,
                "year_to": query.year_to,
                "max_abstracts": query.max_abstracts,
                "max_fulltexts": query.max_fulltexts,
                "token_budget": query.token_budget,
            }
        )
        return "swarm-" + _sha256(material)[:16]

    async def run(
        self,
        query: ResearchQuery,
        *,
        on_event: Callable[[SwarmEvent], None] | None = None,
        paper_ids: Sequence[str] | None = None,
    ) -> ResearchResult:
        """Run the three waves and write one manifest for the run."""
        run_id = self._reserve_run_id(self.run_id_for(query))
        plan = QueryPlanner().build(query, grounder=self._grounder)
        abstract_report = None
        fulltext_report = None
        zoom_report = None
        entity_report = EntityReport()
        async with SingleWriterCommitter(self._store) as committer:
            # The pool is resolved through the committer because an empty working
            # corpus has to be filled from the lake before anything can be read,
            # and every corpus write goes through the one writer.
            pool, lake_selection = await self._resolve_pool(query, paper_ids, run_id, committer)
            self._emit(
                on_event, SwarmEvent("wave_0_pool", "pool resolved", run_id, {"pool": len(pool)})
            )
            if not pool:
                raise EmptyPoolError(f"no paper matched the question {query.question!r}")
            split = await asyncio.to_thread(
                self._split,
                pool,
                plan,
                query,
            )
            ledger = SpendLedger(on_call=self._usage_reporter(on_event, run_id))
            ledger.record_resume(len(split.covered) + len(split.abstract_only))
            abstract_all, deep_all, no_artifact = await asyncio.to_thread(
                self._plan_harvest, split, query
            )
            abstract_ids = abstract_all[: query.max_abstracts]
            deep_ids = deep_all[: query.max_fulltexts]
            capped_ids = abstract_all[query.max_abstracts :] + deep_all[query.max_fulltexts :]
            decisions = list(split.decisions) + [
                SelectionEntry(paper_id, "excluded_no_artifact", reason="no artifact")
                for paper_id in no_artifact
            ]
            decisions.extend(
                SelectionEntry(paper_id, "excluded_cap", reason="run cap")
                for paper_id in capped_ids
            )
            decisions.extend(lake_selection)
            if self._extractor is not None and abstract_ids:
                abstract_report = await Tier1AbstractHarvester(
                    self._store,
                    self._artifacts,
                    self._extractor,
                    committer,
                    session_id=self._session_id,
                    topic_id=self._topic_id,
                    run_id=run_id,
                    domain=plan.domain,
                    budget=query.token_budget,
                ).harvest(abstract_ids, ledger=ledger)
                processed = set(abstract_report.paper_ids)
                decisions.extend(
                    SelectionEntry(paper_id, "abstract_triage", reason="abstract map")
                    for paper_id in abstract_report.paper_ids
                )
                decisions.extend(
                    SelectionEntry(
                        paper_id,
                        "excluded_cap",
                        reason="abstract cap or token budget",
                    )
                    for paper_id in abstract_ids
                    if paper_id not in processed
                )
            self._emit(
                on_event,
                SwarmEvent(
                    "wave_1_abstract_map",
                    "abstract map complete",
                    run_id,
                    {
                        "papers": 0 if abstract_report is None else abstract_report.papers,
                        "claims": 0 if abstract_report is None else abstract_report.claims,
                    },
                ),
            )
            if self._extractor is not None and deep_ids:
                fulltext_report = await Tier2FullTextHarvester(
                    self._store,
                    self._artifacts,
                    self._extractor,
                    committer,
                    session_id=self._session_id,
                    topic_id=self._topic_id,
                    run_id=run_id,
                    domain=plan.domain,
                    budget=query.token_budget,
                ).harvest(deep_ids, ledger=ledger)
                processed_deep = set(fulltext_report.paper_ids)
                decisions.extend(
                    SelectionEntry(paper_id, "deep_read", reason="canonical full text")
                    for paper_id in fulltext_report.paper_ids
                )
                decisions.extend(
                    SelectionEntry(
                        paper_id,
                        "excluded_cap",
                        reason="full-text cap or token budget",
                    )
                    for paper_id in deep_ids
                    if paper_id not in processed_deep
                )
            if self._extractor is not None and split.zoom_candidates:
                zoom = Tier3ZoomInExtractor(
                    self._store,
                    self._artifacts,
                    self._extractor,
                    committer,
                    session_id=self._session_id,
                    topic_id=self._topic_id,
                    run_id=run_id,
                    domain=plan.domain,
                    budget=query.token_budget,
                )
                zoom_report = None
                for paper_id, locator in split.zoom_candidates[: query.max_fulltexts]:
                    report = await zoom.extract(paper_id, locator, ledger=ledger)
                    zoom_report = report if zoom_report is None else zoom_report.merged(report)
                    decisions.extend(
                        SelectionEntry(paper_id, "section_zoom", reason=f"block {locator}")
                        for paper_id in report.paper_ids
                    )
            # The ontology pass belongs to the same writer as the waves: nodes
            # and mention edges are corpus writes, and a later replay must see
            # exactly the ones this run made. attach_run_entities submits its
            # own jobs, so it is awaited here rather than nested in submit().
            if self._grounder is not None:
                entity_report = await attach_run_entities(
                    self._store,
                    self._grounder,
                    run_id=run_id,
                    session_id=self._session_id,
                    paper_ids=pool,
                    committer=committer,
                    topic_id=self._topic_id,
                )
            # The log has a foreign key to corpus_runs: register the run and
            # write the whole selection in the same writer, after the waves.
            # A cancelled run therefore leaves neither a manifest nor a log.
            config = self._llm_config
            await committer.submit(
                self._store.add_run,
                run_id,
                model=config.model if config is not None else "swarm",
                prompt_version=PROMPT_VERSION,
                seed="" if config is None or config.seed is None else str(config.seed),
                spend_usd=ledger.spend_usd,
            )
            for decision in ledger.decisions:
                await committer.submit(record_decision, self._store, run_id, **decision)
            await committer.submit(record_selection, self._store, run_id, decisions)
        self._emit(
            on_event,
            SwarmEvent(
                "wave_2_deep_delta",
                "deep read and zoom-in complete",
                run_id,
                {
                    "papers": 0 if fulltext_report is None else fulltext_report.papers,
                    "claims": 0 if fulltext_report is None else fulltext_report.claims,
                    "contexts": 0 if fulltext_report is None else fulltext_report.contexts,
                    "zoom_claims": 0 if zoom_report is None else zoom_report.claims,
                    "entities": entity_report.entities,
                    "mentions": entity_report.mentions,
                    "entities_skipped": entity_report.skipped,
                },
            ),
        )
        delta, claims, proofs, prisma, contexts = await asyncio.to_thread(
            self._analyse, run_id, plan, ledger, pool
        )
        falsification: Mapping[str, Any] | None = None
        if self._falsifier is not None:
            falsification = await asyncio.to_thread(self._falsify, plan, run_id, pool)
        spend = ledger.summary()
        decisions_count, decisions_sha256 = decision_digest(self._store, run_id)
        config = self._llm_config
        body: dict[str, Any] = {
            "format": MANIFEST_FORMAT,
            "run_id": run_id,
            "call_context": {
                "model": config.model if config is not None else "",
                "provider": urlsplit(config.base_url).netloc if config is not None else "",
                "prompt_version": PROMPT_VERSION,
                "seed": config.seed if config is not None else None,
                "temperature": config.temperature if config is not None else 0.0,
                "system_fingerprint": "",
                "decisions_count": decisions_count,
                "decisions_sha256": decisions_sha256,
            },
            "plan": plan_to_dict(plan),
            "prisma": prisma,
            "delta_summary": dict(delta.get("summary") or {}),
            "proofs": [proof.as_dict() for proof in proofs],
            "study_contexts": list(contexts),
            "spend": spend.as_dict(),
            "entities": entity_report.entities,
            "mentions": entity_report.mentions,
            "entities_skipped": entity_report.skipped,
            "falsification": None if falsification is None else dict(falsification),
        }
        manifest_sha256 = _sha256(_canonical(body))
        body["manifest_sha256"] = manifest_sha256
        manifest_json = _canonical(body)
        await asyncio.to_thread(self._artifacts.put, manifest_json)
        await asyncio.to_thread(self._finalize_run, run_id, manifest_json)
        self._emit(
            on_event,
            SwarmEvent("completed", "run complete", run_id, {"claims": len(claims)}),
        )
        return ResearchResult(
            run_id=run_id,
            plan=plan,
            prisma_summary=prisma,
            delta_matrix={"summary": dict(delta.get("summary") or {})},
            verdict_proofs=proofs,
            study_contexts=contexts,
            falsification=falsification,
            spend_summary=spend,
            manifest_sha256=manifest_sha256,
            entities=entity_report.entities,
            mentions=entity_report.mentions,
            entities_skipped=entity_report.skipped,
        )

    # -- replay ------------------------------------------------------------

    def verify_run(self, run_id: str) -> dict[str, Any]:
        """The stored manifest of one run after audit-replay verification.

        Format /2 is pinned to the decision journal; a legacy /1 manifest stays
        readable and is marked unpinned.
        """
        run = self._store.get_run(run_id)
        if run is None:
            raise ValidationError(f"unknown run {run_id!r}")
        payload = dict(run["payload"])
        verify_manifest(payload, run_id, self._store)
        payload["pinned"] = payload.get("format") == MANIFEST_FORMAT
        return payload

    def replay(self, run_id: str) -> ResearchResult:
        """Audit replay: rebuild the recorded result; the model is never called.

        A /2 manifest pins decisions_sha256 and the call digests, and this
        verifies them against the journal. /1 works as before but is unpinned.
        """
        payload = self.verify_run(run_id)
        proofs = tuple(
            VerdictProof(
                a_citation=str(item["a_citation"]),
                b_citation=str(item["b_citation"]),
                verdict=str(item["verdict"]),
                axes=dict(item.get("axes") or {}),
                chain=tuple(
                    (str(step[0]), str(step[1]), str(step[2])) for step in item.get("chain") or ()
                ),
                evidence_tiers=tuple(str(tier) for tier in item.get("evidence_tiers") or ()),
            )
            for item in payload.get("proofs") or ()
        )
        spend = payload.get("spend") or {}
        return ResearchResult(
            run_id=run_id,
            plan=plan_from_dict(payload["plan"]),
            prisma_summary=dict(payload.get("prisma") or {}),
            delta_matrix={"summary": dict(payload.get("delta_summary") or {})},
            verdict_proofs=proofs,
            study_contexts=tuple(str(item) for item in payload.get("study_contexts") or ()),
            falsification=payload.get("falsification"),
            spend_summary=SpendSummary(
                prompt_tokens=int(spend.get("prompt_tokens") or 0),
                completion_tokens=int(spend.get("completion_tokens") or 0),
                extractor_calls=int(spend.get("extractor_calls") or 0),
                resumed_papers=int(spend.get("resumed_papers") or 0),
                rejected_claims=int(spend.get("rejected_claims") or 0),
                refused_arms=int(spend.get("refused_arms") or 0),
            ),
            manifest_sha256=str(payload["manifest_sha256"]),
            entities=int(payload.get("entities") or 0),
            mentions=int(payload.get("mentions") or 0),
            entities_skipped=int(payload.get("entities_skipped") or 0),
            pinned=bool(payload.get("pinned", False)),
        )

    # -- follow-up zoom ----------------------------------------------------

    def pool_of(self, run_id: str) -> list[str]:
        """The papers a finished run was given, from its own selection log."""
        prisma = self._store
        with prisma.locked() as conn:
            rows = conn.execute(
                "SELECT DISTINCT paper_id FROM run_selection_log"
                " WHERE run_id = ? AND stage = 'pool' ORDER BY paper_id",
                (run_id,),
            ).fetchall()
        return [str(row["paper_id"]) for row in rows]

    def domain_of(self, run_id: str) -> str:
        run = self._store.get_run(run_id)
        if run is None:
            raise ValidationError(f"unknown run {run_id!r}")
        plan = (run["payload"] or {}).get("plan") or {}
        return str(plan.get("domain") or "biomed")

    async def zoom(
        self,
        run_id: str,
        focus_query: str,
        *,
        max_blocks: int = 10,
        paper_ids: Sequence[str] | None = None,
        on_event: Callable[[SwarmEvent], None] | None = None,
    ) -> ZoomReport:
        """Read the unread blocks of a finished run that answer a narrow query.

        Only the run's own papers are searched, and only blocks no earlier pass
        already zoomed: a follow-up question must not re-read the corpus the run
        paid for, and must not borrow another topic's blocks.
        """
        focused = " ".join(focus_query.split())
        if not focused:
            raise ValidationError("a zoom needs a non-empty focus query")
        if self._extractor is None:
            raise ValidationError("a zoom needs an extractor")
        if isinstance(max_blocks, bool) or not isinstance(max_blocks, int) or max_blocks < 1:
            raise ValidationError("max_blocks must be a positive integer")
        if not isinstance(max_blocks, int) or max_blocks > 20:
            raise ValidationError("max_blocks must be at most 20")
        pool = list(dict.fromkeys(paper_ids or self.pool_of(run_id)))
        if not pool:
            raise ValidationError(f"run {run_id!r} has no paper pool to zoom")
        corpus = self._store.corpus()
        coverage = corpus.coverage_of_many(pool)
        read = {
            (paper_id, record.scope_key)
            for paper_id in pool
            for record in coverage.get(paper_id, [])
            if record.pass_kind == "section_zoom"
        }
        seen: set[tuple[str, str]] = set()
        candidates: list[tuple[str, str]] = []
        for term in dict.fromkeys(self._zoom_terms(focused)):
            for hit in corpus.search_paper_blocks(term, paper_ids=pool, limit=max_blocks * 2):
                key = (hit.paper_id, hit.locator)
                if key in seen or key in read:
                    continue
                seen.add(key)
                candidates.append(key)
                if len(candidates) >= max_blocks:
                    break
            if len(candidates) >= max_blocks:
                break
        domain = self.domain_of(run_id)
        claims = 0
        rejected = 0
        ledger = SpendLedger(on_call=self._usage_reporter(on_event, run_id))
        async with SingleWriterCommitter(self._store) as committer:
            zoom = Tier3ZoomInExtractor(
                self._store,
                self._artifacts,
                self._extractor,
                committer,
                session_id=self._session_id,
                topic_id=self._topic_id,
                run_id=run_id,
                domain=domain,
            )
            for paper_id, locator in candidates:
                report = await zoom.extract(paper_id, locator, ledger=ledger)
                claims += report.claims
                rejected += report.rejected
                await committer.submit(
                    record_selection,
                    self._store,
                    run_id,
                    [SelectionEntry(paper_id, "section_zoom", reason=f"follow-up: {locator}")],
                )
        return ZoomReport(run_id=run_id, blocks=tuple(candidates), claims=claims, rejected=rejected)

    @staticmethod
    def _zoom_terms(focus_query: str) -> list[str]:
        return [
            token
            for token in re.findall(r"[^\W_]+(?:-[^\W_]+)*", focus_query, re.UNICODE)
            if len(token) > 2
        ]

    # -- helpers (blocking, always called through to_thread) ----------------

    async def _resolve_pool(
        self,
        query: ResearchQuery,
        paper_ids: Sequence[str] | None,
        run_id: str,
        committer: SingleWriterCommitter,
    ) -> tuple[list[str], list[SelectionEntry]]:
        """Turn the lake answer into corpus papers; materialise what is unknown.

        A live corpus starts empty, so resolving a candidate by identifier alone
        would drop every hit. Unknown candidates go through the materializer in
        candidate order: the pool keeps the retrieval order, a retracted work is
        logged without a paper and without a claim, and a candidate the licence
        gate refuses is named in the log rather than vanishing.
        """
        if paper_ids is not None:
            return list(dict.fromkeys(str(paper_id) for paper_id in paper_ids)), []
        if self._retriever is None:
            raise ValidationError("a run needs a retriever or an explicit paper pool")
        result = await asyncio.to_thread(
            self._retriever.search,
            query.question,
            limit=2_000,
            year_from=query.year_from,
            year_to=query.year_to,
        )
        corpus = self._store.corpus()
        entries: list[SelectionEntry] = []
        for candidate in result.excluded_retracted:
            known = corpus.resolve_paper(candidate.identifiers)
            entries.append(
                SelectionEntry(known or candidate.work_id, "excluded_retracted", reason="retracted")
            )
        missing = [
            candidate
            for candidate in result.candidates
            if corpus.resolve_paper(candidate.identifiers) is None
        ]
        resolved: Mapping[str, str] = {}
        if missing:
            materializer = LakeMaterializer(
                self._store,
                self._artifacts,
                fulltext_root=self._fulltext_root,
                session_id=self._session_id,
                run_id=run_id,
            )
            report = await committer.submit(
                materializer.materialize_candidates,
                missing,
                fulltext_limit=query.max_fulltexts,
            )
            resolved = report.papers
            for work_id in report.retracted:
                entries.append(SelectionEntry(work_id, "excluded_retracted", reason="retracted"))
            for skip in report.skipped:
                entries.append(
                    SelectionEntry(skip.work_id, _skip_stage(skip.reason), reason=skip.reason)
                )
        pool: list[str] = []
        for candidate in result.candidates:
            paper_id = corpus.resolve_paper(candidate.identifiers) or resolved.get(
                candidate.work_id
            )
            if paper_id is not None and paper_id not in pool:
                pool.append(paper_id)
        return pool, entries

    def _split(self, pool: Sequence[str], plan: ResearchPlan, query: ResearchQuery) -> Any:
        return Tier0Selector(self._store.corpus()).split(
            pool,
            domain=plan.domain,
            year_from=query.year_from,
            year_to=query.year_to,
            zoom_terms=plan.terms,
        )

    def _plan_harvest(
        self, split: Any, query: ResearchQuery
    ) -> tuple[list[str], list[str], list[str]]:
        """Decide which papers get the abstract wave, the deep read or nothing.

        A paper already triaged at abstract level is promoted to a deep read
        when its artifact is a full text: the two layers are one memory, not
        two separate corpora. A short artifact stays an abstract; a paper with
        canonical coverage is left alone entirely.
        """
        corpus = self._store.corpus()
        abstract: list[str] = []
        deep: list[str] = []
        missing: list[str] = []
        for paper_id in list(split.fresh) + list(split.abstract_only):
            paper = corpus.get(paper_id)
            if paper is None:
                continue
            text = paper_text(self._store, paper, artifact_store=self._artifacts)
            if text is None:
                missing.append(paper_id)
            elif len(text) <= ABSTRACT_MAX_CHARS:
                if paper_id in split.fresh:
                    abstract.append(paper_id)
            else:
                deep.append(paper_id)
        return abstract, deep, missing

    def _analyse(
        self,
        run_id: str,
        plan: ResearchPlan,
        ledger: SpendLedger,
        pool: Sequence[str],
    ) -> tuple[
        dict[str, Any],
        dict[str, dict[str, Any]],
        tuple[VerdictProof, ...],
        dict[str, int],
        tuple[str, ...],
    ]:
        del ledger
        # The scan is corpus-wide by construction; the matrix of a run is not.
        # Keeping only the pairs whose two claims live in this run's pool is what
        # stops a second topic in the same database from appearing in the result.
        delta = _scope_delta(corpus_conflicts(self._store, domain=plan.domain), pool)
        corpora = self._store.corpus()
        ids = [str(pair.get(side)) for pair in delta.get("pairs") or () for side in ("a", "b")]
        claims = {
            entity_id: entity.payload
            for entity_id, entity in corpora.get_many(list(dict.fromkeys(ids))).items()
            if entity.kind == "claim"
        }
        proofs = build_verdict_proofs(delta, claims, self._grounder)
        with self._store.locked() as conn:
            rows = conn.execute(
                "SELECT id FROM corpus_entities WHERE kind = 'context'"
                " AND json_extract(payload, '$.lineage.run_id') = ? ORDER BY id",
                (run_id,),
            ).fetchall()
        contexts = tuple(str(row["id"]) for row in rows)
        return delta, claims, proofs, prisma_summary(self._store, run_id), contexts

    def _falsify(
        self, plan: ResearchPlan, run_id: str, pool: Sequence[str]
    ) -> Mapping[str, Any] | None:
        if self._falsifier is None:
            return None
        hypothesis = create_hypothesis(
            self._store,
            plan.question,
            session_id=self._session_id,
            topic_id=self._topic_id,
            run_id=run_id,
        )
        try:
            return dict(falsify(self._store, hypothesis, self._falsifier, paper_ids=pool))
        except ValidationError as exc:
            # "no claims to falsify" is a normal empty state, not a failed run:
            # the run keeps its claims and manifest and the report says so. The
            # stored payload carries a fixed code and hint, never the exception
            # text: this dict travels to the client verbatim.
            text = str(exc).lower()
            code = (
                "no_claims"
                if "no claims" in text or "at least one claim" in text
                else "invalid_response"
            )
            _LOG.info("falsification unavailable for run %s (%s): %s", run_id, code, exc)
            return {
                "available": False,
                "reason_code": code,
                "reason": _FALSIFICATION_HINTS[code],
            }

    @staticmethod
    def _emit(on_event: Callable[[SwarmEvent], None] | None, event: SwarmEvent) -> None:
        if on_event is not None:
            on_event(event)

    @staticmethod
    def _usage_reporter(
        on_event: Callable[[SwarmEvent], None] | None, run_id: str
    ) -> Callable[[int, int], None] | None:
        """Turn one recorded call into one incremental usage frame.

        The frame carries the increments of that call, not a running total: the
        reader accumulates them, so a follow-up zoom with its own ledger adds to
        the same counter without needing to know what the run already spent.
        """
        if on_event is None:
            return None

        def report(prompt_tokens: int, completion_tokens: int) -> None:
            on_event(
                SwarmEvent(
                    "usage",
                    "tokens spent",
                    run_id,
                    {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "extractor_calls": 1,
                    },
                )
            )

        return report
