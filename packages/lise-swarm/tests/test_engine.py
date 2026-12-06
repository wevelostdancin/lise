"""Engine: three waves, memory that never re-reads, replay from the manifest."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from helpers import FACETS, TEXT, FakeExtractor, make_paper

from lise.artifacts import InMemoryArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, ValidationError
from lise.resolve import corpus_conflicts
from lise.service import add_evidence, attach_claim, citecheck, create_hypothesis
from lise_lake.retriever import LakeRetriever
from lise_lake.store import LakeStore
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery
from lise_swarm.verdict_proof import build_verdict_proofs

LONG_TEXT = TEXT + ("Background context sentence. " * 300)


def _lake(tmp_path: Path, rows: list[tuple[str, str, str]]) -> LakeStore:
    store = LakeStore(tmp_path / "lake.db")
    store.upsert_works(
        [
            {
                "work_id": work_id,
                "doi": doi,
                "title": title,
                "abstract": title,
                "year": 2020,
                "is_oa": True,
                "license": "cc-by",
            }
            for work_id, doi, title in rows
        ]
    )
    return store


def test_run_writes_waves_claims_and_manifest(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    make_paper(kernel, artifacts, doi="10.1000/long", text=LONG_TEXT)
    make_paper(kernel, artifacts, doi="10.1000/short", text=TEXT)
    lake = _lake(
        tmp_path,
        [
            ("W1", "10.1000/long", "ketogenic diet tumour long study"),
            ("W2", "10.1000/short", "ketogenic diet tumour abstract"),
        ],
    )
    extractor = FakeExtractor(with_context=True)
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=extractor,
        retriever=LakeRetriever(lake),
        session_id="s1",
    )
    events = []
    result = asyncio.run(
        engine.run(
            ResearchQuery("ketogenic diet tumour", max_abstracts=10, max_fulltexts=10),
            on_event=events.append,
        )
    )
    assert [event.stage for event in events] == [
        "wave_0_pool",
        "wave_1_abstract_map",
        "wave_2_deep_delta",
        "completed",
    ]
    assert {event.run_id for event in events} == {result.run_id}
    assert len(extractor.calls) == 2
    assert result.spend_summary.extractor_calls == 2
    assert result.prisma_summary["pool"] == 2
    assert result.prisma_summary["abstract_triage"] == 1
    assert result.prisma_summary["deep_read"] == 1
    assert kernel.corpus().count(kind="claim") == 2
    assert result.plan.question == "ketogenic diet tumour"
    assert len(result.manifest_sha256) == 64
    assert kernel.get_run(result.run_id) is not None
    lake.close()


def test_second_run_never_calls_the_extractor_again(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    make_paper(kernel, artifacts, doi="10.1000/long", text=LONG_TEXT)
    make_paper(kernel, artifacts, doi="10.1000/short", text=TEXT)
    lake = _lake(
        tmp_path,
        [
            ("W1", "10.1000/long", "ketogenic diet tumour long study"),
            ("W2", "10.1000/short", "ketogenic diet tumour abstract"),
        ],
    )
    extractor = FakeExtractor(with_context=True)
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=extractor,
        retriever=LakeRetriever(lake),
        session_id="s1",
    )
    first = asyncio.run(
        engine.run(ResearchQuery("ketogenic diet tumour", max_abstracts=10, max_fulltexts=10))
    )
    calls_after_first = len(extractor.calls)
    related = ResearchQuery("ketogenic diet tumour growth", max_abstracts=10, max_fulltexts=10)
    second = asyncio.run(engine.run(related))
    assert len(extractor.calls) == calls_after_first
    assert second.spend_summary.extractor_calls == 0
    assert second.spend_summary.resumed_papers == 2
    assert second.prisma_summary["abstract_triage"] == 0
    assert second.prisma_summary["deep_read"] == 0
    assert engine.replay(second.run_id).as_dict() == second.as_dict()
    assert first.run_id != second.run_id
    lake.close()


def test_replay_rebuilds_a_stored_result(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    make_paper(kernel, artifacts, doi="10.1000/long", text=LONG_TEXT)
    lake = _lake(tmp_path, [("W1", "10.1000/long", "ketogenic diet tumour long study")])
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=FakeExtractor(with_context=True),
        retriever=LakeRetriever(lake),
        session_id="s1",
    )
    result = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour")))
    replayed = engine.replay(result.run_id)
    assert replayed.as_dict() == result.as_dict()
    with pytest.raises(ValidationError, match="unknown run"):
        engine.replay("swarm-missing")
    lake.close()


def test_verdict_proofs_explain_a_contradiction(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_a = make_paper(kernel, artifacts, doi="10.1/a")
    paper_b = make_paper(kernel, artifacts, doi="10.1/b")
    quote = "Results: ketogenic diet reduced tumour volume to 140 mm3."
    start, end = TEXT.index("Results:"), TEXT.index("Results:") + len(quote)

    def claim(paper_id: str, direction: str) -> str:
        return attach_claim(
            kernel,
            Claim(
                text="The diet changed tumour volume.",
                paper_id=paper_id,
                locator="Results",
                quote=quote,
                quote_offsets=(start, end),
                facets={**FACETS, "direction": direction},
            ),
            session_id="s1",
            artifact_store=artifacts,
        )

    claim(paper_a, "decrease")
    claim(paper_b, "increase")
    delta = corpus_conflicts(kernel, domain="biomed")
    assert delta["summary"]["contradiction"] == 1
    claims = {
        entity.id: entity.payload
        for entity in kernel.corpus()
        .get_many([pair["a"] for pair in delta["pairs"]] + [pair["b"] for pair in delta["pairs"]])
        .values()
    }
    proofs = build_verdict_proofs(delta, claims)
    assert len(proofs) == 1
    assert proofs[0].verdict == "contradiction"
    assert proofs[0].a_citation and proofs[0].b_citation
    assert proofs[0].evidence_tiers == ("full_text",)


def test_a_rerun_of_the_same_question_gets_its_own_run_id(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    make_paper(kernel, artifacts, doi="10.1000/rerun", text=LONG_TEXT)
    lake = _lake(tmp_path, [("W1", "10.1000/rerun", "ketogenic diet tumour study")])
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=FakeExtractor(),
        retriever=LakeRetriever(lake),
        session_id="s1",
    )
    query = ResearchQuery("ketogenic diet tumour")
    first = asyncio.run(engine.run(query))
    second = asyncio.run(engine.run(query))
    assert first.run_id != second.run_id
    assert engine.replay(first.run_id).as_dict() == first.as_dict()
    assert engine.replay(second.run_id).as_dict() == second.as_dict()
    assert second.spend_summary.extractor_calls == 0
    lake.close()


def test_a_tampered_manifest_is_refused_on_replay(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    make_paper(kernel, artifacts, doi="10.1000/tamper", text=LONG_TEXT)
    lake = _lake(tmp_path, [("W1", "10.1000/tamper", "ketogenic diet tumour study")])
    engine = ResearchSwarm(
        kernel, artifacts, extractor=FakeExtractor(), retriever=LakeRetriever(lake)
    )
    result = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour")))
    with kernel.write_transaction() as conn:
        row = conn.execute(
            "SELECT payload FROM corpus_runs WHERE id = ?", (result.run_id,)
        ).fetchone()
        payload = json.loads(row["payload"])
        payload["manifest_sha256"] = "0" * 64
        conn.execute(
            "UPDATE corpus_runs SET payload = ? WHERE id = ?",
            (json.dumps(payload), result.run_id),
        )
    with pytest.raises(ValidationError, match="digest"):
        engine.replay(result.run_id)
    lake.close()


def test_an_abstract_triaged_paper_is_promoted_to_a_deep_read(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    from lise.store import CoverageRecord

    paper = make_paper(kernel, artifacts, doi="10.1000/promote", text=LONG_TEXT)
    entity = kernel.corpus().get(paper)
    assert entity is not None
    kernel.corpus().record_coverage(
        CoverageRecord(
            paper_id=paper,
            artifact_sha256=str(entity.payload["artifact_sha256"]),
            pass_kind="abstract_triage",
            scope_key="abstract",
            domain="biomed",
            schema_sha256="schema",
            prompt_version="prompt",
            model="fake",
            claims_written=1,
        )
    )
    extractor = FakeExtractor()
    engine = ResearchSwarm(kernel, artifacts, extractor=extractor, session_id="s1")
    query = ResearchQuery("ketogenic diet tumour")
    result = asyncio.run(engine.run(query, paper_ids=[paper]))
    assert result.spend_summary.extractor_calls == 1
    coverage = kernel.corpus().coverage_of_many([paper])[paper]
    assert sorted(record.pass_kind for record in coverage) == [
        "abstract_triage",
        "canonical_fulltext",
    ]
    assert result.prisma_summary["deep_read"] == 1
    second = asyncio.run(engine.run(query, paper_ids=[paper]))
    assert second.spend_summary.extractor_calls == 0


def test_zoom_in_gate_finds_a_fact_missing_from_the_canonical_set(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    body = "The exact dose was 0.42 mg per kg."
    full_text = LONG_TEXT + "\n" + body + "\n"
    paper = make_paper(kernel, artifacts, doi="10.1000/zoom-gate", text=full_text)
    extractor = FakeExtractor()
    engine = ResearchSwarm(kernel, artifacts, extractor=extractor, session_id="s1")
    canonical = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour"), paper_ids=[paper]))
    canonical_quotes = {str(claim.payload["quote"]) for claim in kernel.corpus().claims_of(paper)}
    assert body not in canonical_quotes
    start = full_text.index(body)
    kernel.corpus().index_paper_blocks(
        paper, [("Table 3", "table", start, start + len(body), body)]
    )
    zoomed = asyncio.run(engine.run(ResearchQuery("exact dose 0.42 mg"), paper_ids=[paper]))
    assert zoomed.prisma_summary["section_zoom"] == 1
    claims = kernel.corpus().claims_of(paper)
    zoom_claim = next(claim for claim in claims if claim.payload["quote"] == body)
    payload = zoom_claim.payload
    assert payload["evidence_tier"] == "table"
    assert payload["locator"] == "Table 3"
    assert canonical.run_id != zoomed.run_id
    text = artifacts.get(str(kernel.corpus().get(paper).payload["artifact_sha256"]))
    q_start, q_end = payload["quote_offsets"]
    assert text[q_start:q_end] == body
    hypothesis = create_hypothesis(kernel, "The dose is 0.42 mg/kg", session_id="s1")
    add_evidence(kernel, hypothesis, zoom_claim.id, justification="table value", session_id="s1")
    assert citecheck(kernel, hypothesis, artifact_store=artifacts).problems == ()


def test_the_spend_summary_counts_rejected_claims(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper = make_paper(kernel, artifacts, doi="10.1000/reject-engine")
    engine = ResearchSwarm(kernel, artifacts, extractor=FakeExtractor(bad_claims=1))
    result = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour"), paper_ids=[paper]))
    assert result.spend_summary.rejected_claims == 1


def test_capped_papers_are_logged_not_silently_dropped(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    papers = [
        make_paper(kernel, artifacts, doi=f"10.1000/cap-{index}", text=TEXT) for index in range(3)
    ]
    engine = ResearchSwarm(kernel, artifacts, extractor=FakeExtractor())
    result = asyncio.run(
        engine.run(
            ResearchQuery("ketogenic diet tumour", max_abstracts=1),
            paper_ids=papers,
        )
    )
    assert result.prisma_summary["pool"] == 3
    assert result.prisma_summary["abstract_triage"] == 1
    assert result.prisma_summary["excluded_cap"] == 2
    assert (
        len(kernel.corpus().claims_of(papers[0]))
        + len(kernel.corpus().claims_of(papers[1]))
        + len(kernel.corpus().claims_of(papers[2]))
        == 1
    )


def test_two_concurrent_runs_get_two_ids_and_two_replays(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper = make_paper(kernel, artifacts, doi="10.1000/concurrent", text=TEXT)
    engine = ResearchSwarm(kernel, artifacts, extractor=FakeExtractor())
    query = ResearchQuery("ketogenic diet tumour")

    async def scenario():
        return await asyncio.gather(
            engine.run(query, paper_ids=[paper]),
            engine.run(query, paper_ids=[paper]),
        )

    first, second = asyncio.run(scenario())
    assert first.run_id != second.run_id
    assert engine.replay(first.run_id).as_dict() == first.as_dict()
    assert engine.replay(second.run_id).as_dict() == second.as_dict()


def _attach_direction_claim(
    kernel: SqliteKernel,
    artifacts: InMemoryArtifactStore,
    paper_id: str,
    *,
    text: str,
    direction: str,
    quote: str,
) -> str:
    """Attach one claim of a paper with a fixed direction and a verbatim quote."""
    start = TEXT.index(quote)
    return attach_claim(
        kernel,
        Claim(
            text=text,
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=(start, start + len(quote)),
            facets={**FACETS, "direction": direction},
        ),
        session_id="s1",
        artifact_store=artifacts,
    )


def test_the_delta_is_scoped_to_the_run_pool(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    """A second topic in one database must never reach this run's matrix."""
    paper_a = make_paper(kernel, artifacts, doi="10.1/pool-a")
    paper_b = make_paper(kernel, artifacts, doi="10.1/pool-b")
    _attach_direction_claim(
        kernel,
        artifacts,
        paper_a,
        text="The diet lowered tumour volume.",
        direction="decrease",
        quote="Results: ketogenic diet reduced tumour volume to 140 mm3.",
    )
    _attach_direction_claim(
        kernel,
        artifacts,
        paper_b,
        text="The diet raised tumour volume.",
        direction="increase",
        quote="Methods: mice received a ketogenic diet.",
    )
    assert corpus_conflicts(kernel, domain="biomed")["summary"]["contradiction"] == 1

    engine = ResearchSwarm(kernel, artifacts, session_id="s1")
    query = ResearchQuery("ketogenic diet tumour volume")

    scoped = asyncio.run(engine.run(query, paper_ids=[paper_a]))
    assert scoped.delta_matrix["summary"]["contradiction"] == 0

    both = asyncio.run(engine.run(query, paper_ids=[paper_a, paper_b]))
    assert both.delta_matrix["summary"]["contradiction"] == 1


class _RecordingFalsifier:
    """A falsifier that records the claims it was shown and answers plainly."""

    def __init__(self) -> None:
        self.prompts = []

    def complete(self, prompt):
        from lise.extractor import RawExtraction

        self.prompts.append(prompt)
        return RawExtraction(
            raw_json=json.dumps(
                {"test": "Measure tumour volume under both diets.", "counterexamples": []}
            ),
            model="fake",
        )


def test_the_falsifier_only_sees_the_run_pool(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper_a = make_paper(kernel, artifacts, doi="10.1/falsify-a")
    paper_b = make_paper(kernel, artifacts, doi="10.1/falsify-b")
    _attach_direction_claim(
        kernel,
        artifacts,
        paper_a,
        text="ketogenic diet tumour volume fell in A",
        direction="decrease",
        quote="Results: ketogenic diet reduced tumour volume to 140 mm3.",
    )
    _attach_direction_claim(
        kernel,
        artifacts,
        paper_b,
        text="ketogenic diet tumour volume rose in B",
        direction="increase",
        quote="Methods: mice received a ketogenic diet.",
    )
    falsifier = _RecordingFalsifier()
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=FakeExtractor(),
        falsifier=falsifier,
        session_id="s1",
    )
    result = asyncio.run(
        engine.run(ResearchQuery("ketogenic diet tumour volume"), paper_ids=[paper_a])
    )
    assert result.falsification is not None
    assert result.falsification["claims_seen"] >= 1
    assert falsifier.prompts
    shown = falsifier.prompts[-1].text
    assert "fell in A" in shown
    assert "rose in B" not in shown
