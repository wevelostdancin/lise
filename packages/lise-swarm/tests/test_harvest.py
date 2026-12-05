"""Harvest waves: abstract map, deep read and section Zoom-In."""

from __future__ import annotations

import asyncio

from helpers import FakeExtractor, make_paper

from lise.service import add_evidence, citecheck, create_hypothesis
from lise_swarm.committer import SingleWriterCommitter, SpendLedger
from lise_swarm.harvester_abstract import Tier1AbstractHarvester
from lise_swarm.harvester_fulltext import Tier2FullTextHarvester
from lise_swarm.zoom_in import ZOOM_MAX_CHARS, Tier3ZoomInExtractor


def test_abstract_wave_writes_abstract_claims_and_coverage(kernel, artifacts) -> None:
    extractor = FakeExtractor()
    first = make_paper(kernel, artifacts, doi="10.1/a")
    second = make_paper(kernel, artifacts, doi="10.1/b")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier1AbstractHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-1"
            )
            return await harvester.harvest([first, second])

    report = asyncio.run(scenario())
    assert report.papers == 2
    assert report.claims == 2
    assert report.calls == 2
    assert report.prompt_tokens == 22
    assert len(extractor.calls) == 2
    coverage = kernel.corpus().coverage_of_many([first, second])
    for paper_id in (first, second):
        assert [record.pass_kind for record in coverage[paper_id]] == ["abstract_triage"]
    claim = kernel.corpus().claims_of(first)[0]
    assert claim.payload["evidence_tier"] == "abstract"


def test_fulltext_wave_writes_claims_and_a_context(kernel, artifacts) -> None:
    extractor = FakeExtractor(with_context=True)
    paper = make_paper(kernel, artifacts, doi="10.1/full")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-2"
            )
            return await harvester.harvest([paper])

    report = asyncio.run(scenario())
    assert report.claims == 1
    assert report.contexts == 1
    claim = kernel.corpus().claims_of(paper)[0]
    assert claim.payload["evidence_tier"] == "full_text"
    contexts = kernel.corpus().page(kind="context")
    assert len(contexts) == 1
    context = contexts[0].payload
    start, end = context["quote_offsets"]
    text = artifacts.get(str(kernel.corpus().get(paper).payload["artifact_sha256"]))
    assert context["quote"] == "Methods: mice received a ketogenic diet."
    assert text[start:end] == context["quote"]
    coverage = kernel.corpus().coverage_of_many([paper])[paper]
    assert [record.pass_kind for record in coverage] == ["canonical_fulltext"]


def test_zoom_in_finds_a_table_fact_with_valid_offsets(kernel, artifacts) -> None:
    paper = make_paper(kernel, artifacts, doi="10.1/zoom")
    from helpers import TEXT

    body = "ketogenic diet reduced tumour volume to 140 mm3"
    start = TEXT.index(body)
    kernel.corpus().index_paper_blocks(
        paper, [("Table 1", "table", start, start + len(body), body)]
    )
    extractor = FakeExtractor()

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            zoom = Tier3ZoomInExtractor(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-3"
            )
            return await zoom.extract(paper, "Table 1")

    report = asyncio.run(scenario())
    assert report.claims == 1
    assert len(extractor.calls) == 1
    assert len(extractor.calls[0].text) <= ZOOM_MAX_CHARS
    claim = kernel.corpus().claims_of(paper)[0]
    payload = claim.payload
    assert payload["evidence_tier"] == "table"
    assert payload["locator"] == "Table 1"
    text = artifacts.get(str(kernel.corpus().get(paper).payload["artifact_sha256"]))
    q_start, q_end = payload["quote_offsets"]
    assert text[q_start:q_end] == payload["quote"]
    coverage = kernel.corpus().coverage_of_many([paper])[paper]
    assert [(record.pass_kind, record.scope_key) for record in coverage] == [
        ("section_zoom", "Table 1")
    ]
    hypothesis = create_hypothesis(kernel, "Keto shrinks tumours", session_id="s1")
    add_evidence(
        kernel,
        hypothesis,
        claim.id,
        justification="table value",
        session_id="s1",
    )
    assert citecheck(kernel, hypothesis, artifact_store=artifacts).problems == ()


def test_abstract_wave_respects_the_token_budget(kernel, artifacts) -> None:
    extractor = FakeExtractor()
    papers = [make_paper(kernel, artifacts, doi=f"10.1/budget-{index}") for index in range(3)]

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier1AbstractHarvester(
                kernel,
                artifacts,
                extractor,
                committer,
                session_id="s1",
                concurrency=1,
                budget=5,
            )
            return await harvester.harvest(papers, ledger=SpendLedger())

    report = asyncio.run(scenario())
    assert report.calls == 1
    assert len(extractor.calls) == 1


def test_rejected_claims_reach_the_run_metrics(kernel, artifacts) -> None:
    extractor = FakeExtractor(bad_claims=1)
    paper = make_paper(kernel, artifacts, doi="10.1/reject")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            ledger = SpendLedger()
            harvester = Tier1AbstractHarvester(
                kernel, artifacts, extractor, committer, session_id="s1"
            )
            report = await harvester.harvest([paper], ledger=ledger)
            return report, ledger.summary()

    report, summary = asyncio.run(scenario())
    assert report.claims == 1
    assert report.rejected == 1
    assert summary.rejected_claims == 1


def test_zoom_in_respects_the_token_budget(kernel, artifacts) -> None:
    from lise_swarm.committer import SpendLedger

    paper = make_paper(kernel, artifacts, doi="10.1/zoom-budget")
    from helpers import TEXT

    body = "exact dose was 0.42 mg per kg"
    start = TEXT.index(body) if body in TEXT else 0
    kernel.corpus().index_paper_blocks(
        paper, [("Table 4", "table", start, start + len(body), body)]
    )
    extractor = FakeExtractor()

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            zoom = Tier3ZoomInExtractor(
                kernel, artifacts, extractor, committer, session_id="s1", budget=0
            )
            return await zoom.extract(paper, "Table 4", ledger=SpendLedger())

    report = asyncio.run(scenario())
    assert report.claims == 0
    assert extractor.calls == []
