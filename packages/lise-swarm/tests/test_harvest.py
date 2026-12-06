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


def test_unrequested_contexts_are_dropped_not_refused(kernel, artifacts) -> None:
    import json

    from helpers import FACETS

    from lise.extractor import RawExtraction, build_extraction_prompt
    from lise_swarm.harvesting import claims_from_response

    paper = make_paper(kernel, artifacts, doi="10.1/drop-contexts")
    prompt = build_extraction_prompt(kernel, paper, artifact_store=artifacts)
    assert not prompt.include_contexts
    line = next(line.strip() for line in prompt.text.splitlines() if line.strip())
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": "a finding",
                        "quote": line,
                        "locator": "Results",
                        "facets": dict(FACETS),
                    }
                ],
                "contexts": [{"name": "arm_1", "quote": line}],
                "entities": [{"label": "MDM2"}],
            }
        ),
        model="fake",
    )

    claims, rejected, dropped, _reasons, normalized = claims_from_response(
        prompt, raw, evidence_tier="abstract", session_id="s1"
    )

    assert normalized == 0
    assert len(claims) == 1, "an unrequested key must not erase a verified claim"
    assert rejected == 0
    assert dropped == ("contexts", "entities")


def test_flat_shape_counts_a_refused_flat_claim(kernel, artifacts) -> None:
    import json

    from helpers import FACETS

    from lise.extractor import RawExtraction, build_extraction_prompt
    from lise_swarm.harvesting import claims_from_response, normalized_facet_claims

    paper = make_paper(kernel, artifacts, doi="10.1/flat-refused")
    prompt = build_extraction_prompt(kernel, paper, artifact_store=artifacts)
    line = next(line.strip() for line in prompt.text.splitlines() if line.strip())
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": "a finding",
                        "quote": line,
                        "locator": "Results",
                        "mood": "hopeful",
                        **FACETS,
                    }
                ]
            }
        ),
        model="fake",
    )

    assert normalized_facet_claims(raw) == 1, "the flat shape is observed even when refused"
    _claims, rejected, _dropped, _reasons, normalized = claims_from_response(
        prompt, raw, evidence_tier="abstract", session_id="s1"
    )
    assert rejected == 1
    assert normalized == 0


def test_an_unknown_response_key_is_dropped_not_fatal(kernel, artifacts) -> None:
    import json

    from helpers import FACETS

    from lise.extractor import RawExtraction, build_extraction_prompt
    from lise_swarm.harvesting import claims_from_response

    paper = make_paper(kernel, artifacts, doi="10.1/stray-key")
    prompt = build_extraction_prompt(kernel, paper, artifact_store=artifacts)
    line = next(line.strip() for line in prompt.text.splitlines() if line.strip())
    raw = RawExtraction(
        raw_json=json.dumps(
            {
                "claims": [
                    {
                        "text": "a finding",
                        "quote": line,
                        "locator": "Results",
                        "facets": dict(FACETS),
                    }
                ],
                "summary": "a provider's stray field",
            }
        ),
        model="fake",
    )

    claims, rejected, dropped, _reasons, _normalized = claims_from_response(
        prompt, raw, evidence_tier="abstract", session_id="s1"
    )

    assert len(claims) == 1, "a stray key must not crash the wave"
    assert rejected == 0
    assert dropped == ("summary",)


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


def test_a_fulltext_claim_is_linked_to_its_arm(kernel, artifacts) -> None:
    extractor = FakeExtractor()
    paper = make_paper(kernel, artifacts, doi="10.1/arm-link")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-arm"
            )
            return await harvester.harvest([paper])

    report = asyncio.run(scenario())
    assert report.claims == 1
    assert report.contexts == 1
    claim = kernel.corpus().claims_of(paper)[0]
    context_id = claim.payload["context_id"]
    assert context_id, "a claim read in an arm must name it"
    context = kernel.corpus().get(context_id)
    assert context is not None and context.kind == "context"
    assert context.payload["dosage_regime"] == "6:1 ketogenic diet"
    edges = kernel.corpus().links_of(claim.id)
    assert any(link.rel == "in_context" and link.dst_id == context_id for link in edges)


def test_an_unknown_arm_rejects_the_claim(kernel, artifacts) -> None:
    import json

    from lise.extractor import RawExtraction

    class BadArm(FakeExtractor):
        def complete(self, prompt):
            raw = super().complete(prompt)
            payload = json.loads(raw.raw_json)
            payload["claims"][0]["context"] = "arm_missing"
            return RawExtraction(raw_json=json.dumps(payload), model="fake")

    extractor = BadArm()
    paper = make_paper(kernel, artifacts, doi="10.1/bad-arm")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-bad"
            )
            return await harvester.harvest([paper])

    report = asyncio.run(scenario())
    assert report.claims == 0
    assert report.rejected == 1
    assert kernel.corpus().claims_of(paper) == []


def test_compile_contexts_refuses_a_duplicate_arm(kernel, artifacts) -> None:
    import json

    import pytest

    from lise.extractor import RawExtraction, build_extraction_prompt
    from lise.models import ValidationError
    from lise_swarm.harvesting import compile_contexts

    paper = make_paper(kernel, artifacts, doi="10.1/dup-strict")
    prompt = build_extraction_prompt(kernel, paper, artifact_store=artifacts, include_contexts=True)
    raw = FakeExtractor().complete(prompt)
    payload = json.loads(raw.raw_json)
    payload["contexts"].append(dict(payload["contexts"][0]))
    with pytest.raises(ValidationError, match="duplicate context arm"):
        compile_contexts(prompt, RawExtraction(raw_json=json.dumps(payload), model="fake"))


def test_a_duplicate_arm_is_dropped_not_written(kernel, artifacts) -> None:
    import json

    from lise.extractor import RawExtraction

    class DupArms(FakeExtractor):
        def complete(self, prompt):
            raw = super().complete(prompt)
            payload = json.loads(raw.raw_json)
            payload["contexts"].append(dict(payload["contexts"][0]))
            return RawExtraction(raw_json=json.dumps(payload), model="fake")

    extractor = DupArms()
    paper = make_paper(kernel, artifacts, doi="10.1/dup-arm")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-dup"
            )
            return await harvester.harvest([paper])

    report = asyncio.run(scenario())
    assert report.contexts == 1
    assert report.rejected == 1
    assert len(kernel.corpus().page(kind="context")) == 1


def test_the_deep_read_asks_for_its_domain_pack(kernel, artifacts) -> None:
    extractor = FakeExtractor()
    paper = make_paper(kernel, artifacts, doi="10.1/domain-full")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel,
                artifacts,
                extractor,
                committer,
                session_id="s1",
                domain="molecular_biology",
            )
            return await harvester.harvest([paper])

    asyncio.run(scenario())
    prompt = extractor.calls[0]
    assert prompt.domain == "molecular_biology"
    assert prompt.include_contexts is True
    assert prompt.prompt_version != "8b69546a1417"


def test_a_harvested_claim_passes_claimcheck_with_its_context(kernel, artifacts) -> None:
    import json

    from lise.claimcheck import check_claim
    from lise.extractor import RawExtraction

    class FakeChecker:
        def __init__(self) -> None:
            self.prompts = []

        def complete(self, prompt):
            self.prompts.append(prompt)
            return RawExtraction(raw_json=json.dumps({"verdict": "follows", "reason": ""}))

    extractor = FakeExtractor()
    paper = make_paper(kernel, artifacts, doi="10.1/claimcheck-context")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-cc"
            )
            return await harvester.harvest([paper])

    asyncio.run(scenario())
    claim = kernel.corpus().claims_of(paper)[0]
    context = kernel.corpus().get(claim.payload["context_id"])
    assert context is not None
    checker = FakeChecker()
    result = check_claim(kernel, claim.id, checker, context=context.payload)
    assert result["verdict"] == "follows"
    prompt_text = checker.prompts[0].text
    assert "dosage_regime: 6:1 ketogenic diet" in prompt_text
    assert "intervention: ketogenic diet" in prompt_text


def test_a_bad_arm_costs_the_arm_not_the_paper(kernel, artifacts) -> None:
    import json

    from lise.extractor import RawExtraction

    class BadArmQuote(FakeExtractor):
        def complete(self, prompt):
            raw = super().complete(prompt)
            payload = json.loads(raw.raw_json)
            # The arm is paraphrased, so it cannot be verified; the claim
            # itself quotes a real line and names no arm.
            payload["contexts"][0]["quote"] = "a sentence nobody wrote"
            payload["claims"][0].pop("context", None)
            return RawExtraction(raw_json=json.dumps(payload), model="fake")

    extractor = BadArmQuote()
    paper = make_paper(kernel, artifacts, doi="10.1/salvage-arm")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, extractor, committer, session_id="s1", run_id="run-salvage"
            )
            return await harvester.harvest([paper])

    report = asyncio.run(scenario())
    assert report.claims == 1, "a paraphrased arm must not erase the paper's claim"
    assert report.contexts == 0
    assert report.rejected == 1
    claim = kernel.corpus().claims_of(paper)[0]
    assert claim.payload["context_id"] is None


def test_a_table_row_block_is_stamped_as_table_evidence(kernel, artifacts) -> None:
    import json

    from helpers import FACETS, TEXT

    from lise.extractor import RawExtraction

    class CellExtractor(FakeExtractor):
        def complete(self, prompt):
            quote = "ketogenic diet reduced tumour volume to 140 mm3"
            return RawExtraction(
                raw_json=json.dumps(
                    {
                        "claims": [
                            {
                                "text": "The diet reduced tumour volume",
                                "quote": quote,
                                "locator": "Table 9",
                                "facets": dict(FACETS),
                            }
                        ]
                    }
                ),
                model="fake",
            )

    paper = make_paper(kernel, artifacts, doi="10.1/table-row")
    body = "ketogenic diet reduced tumour volume to 140 mm3"
    start = TEXT.index(body)
    kernel.corpus().index_paper_blocks(
        paper, [("Table 9", "table-row", start, start + len(body), body)]
    )

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            zoom = Tier3ZoomInExtractor(
                kernel, artifacts, CellExtractor(), committer, session_id="s1"
            )
            return await zoom.extract(paper, "Table 9")

    report = asyncio.run(scenario())
    assert report.claims == 1
    claim = kernel.corpus().claims_of(paper)[0]
    assert claim.payload["evidence_tier"] == "table"


def test_an_unnamed_arm_is_refused(kernel, artifacts) -> None:
    import json

    import pytest

    from lise.extractor import RawExtraction, build_extraction_prompt
    from lise.models import ValidationError
    from lise_swarm.harvesting import compile_contexts

    paper = make_paper(kernel, artifacts, doi="10.1/unnamed-arm")
    prompt = build_extraction_prompt(kernel, paper, artifact_store=artifacts, include_contexts=True)
    raw = FakeExtractor().complete(prompt)
    payload = json.loads(raw.raw_json)
    payload["contexts"][0].pop("name", None)
    with pytest.raises(ValidationError, match="must name its arm"):
        compile_contexts(prompt, RawExtraction(raw_json=json.dumps(payload), model="fake"))


def test_model_entities_are_dropped_with_an_audit_row(kernel, artifacts) -> None:
    import json

    from lise.extractor import RawExtraction

    class LooseExtractor(FakeExtractor):
        def complete(self, prompt):
            raw = super().complete(prompt)
            payload = json.loads(raw.raw_json)
            payload["entities"] = [{"type": "gene", "label": "MDM2"}]
            payload["mentions"] = [{"claim": 0, "entity": 0}]
            return RawExtraction(
                raw_json=json.dumps(payload),
                model=raw.model,
                prompt_tokens=raw.prompt_tokens,
                completion_tokens=raw.completion_tokens,
            )

    paper = make_paper(kernel, artifacts, doi="10.1/loose")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            harvester = Tier1AbstractHarvester(
                kernel, artifacts, LooseExtractor(), committer, session_id="s1"
            )
            return await harvester.harvest([paper])

    report = asyncio.run(scenario())
    assert report.dropped_response_keys == ("entities", "mentions")
    assert kernel.corpus().count(kind="entity") == 0
    rows = kernel.audit_by_action("dropped_response_keys")
    assert len(rows) == 1
    assert "entities" in rows[0]["detail"] and "mentions" in rows[0]["detail"]


def test_a_refused_arm_counts_the_claims_that_cite_it(kernel, artifacts) -> None:
    import json

    from lise.extractor import RawExtraction

    class BadArmExtractor(FakeExtractor):
        def complete(self, prompt):
            raw = super().complete(prompt)
            payload = json.loads(raw.raw_json)
            payload["claims"][0]["context"] = "arm_bad"
            payload["contexts"] = [
                {
                    "name": "arm_bad",
                    "system": "mouse",
                    "quote": "this Methods sentence is not in the paper",
                }
            ]
            return RawExtraction(raw_json=json.dumps(payload), model=raw.model)

    paper = make_paper(kernel, artifacts, doi="10.1/refused-arm")

    async def scenario():
        async with SingleWriterCommitter(kernel) as committer:
            ledger = SpendLedger()
            harvester = Tier2FullTextHarvester(
                kernel, artifacts, BadArmExtractor(), committer, session_id="s1"
            )
            report = await harvester.harvest([paper], ledger=ledger)
            return report, ledger.summary()

    report, summary = asyncio.run(scenario())
    assert report.arms_refused == 1
    assert report.claims_rejected == 1
    assert report.refused_arm_claim_refs == 1
    assert report.rejected == 2
    assert (summary.rejected_claims, summary.refused_arms) == (1, 1)
    assert kernel.corpus().count(kind="claim") == 0
    rows = kernel.audit_by_action("refused_arm_claim_refs")
    assert len(rows) == 1
    assert "arm_bad" in rows[0]["detail"]
