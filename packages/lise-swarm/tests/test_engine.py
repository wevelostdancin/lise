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
    # Usage frames interleave with the waves; the wave skeleton is unchanged.
    assert [event.stage for event in events if event.stage != "usage"] == [
        "wave_0_pool",
        "wave_1_abstract_map",
        "wave_2_deep_delta",
        "completed",
    ]
    usage = [event for event in events if event.stage == "usage"]
    assert usage and all(event.counters["extractor_calls"] == 1 for event in usage)
    assert sum(event.counters["prompt_tokens"] for event in usage) == (
        result.spend_summary.prompt_tokens
    )
    assert sum(event.counters["completion_tokens"] for event in usage) == (
        result.spend_summary.completion_tokens
    )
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


# --- pass 8: an empty working corpus fed from the lake ------------------------

REPO_ROOT = Path(__file__).resolve().parents[3]
JATS_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "jats_article.xml"


def _jats_body(filler: str, cell: str) -> bytes:
    """A JATS article long enough for a deep read, with one table cell target."""
    raw = JATS_FIXTURE.read_text(encoding="utf-8")
    paragraphs = "".join(f"<p>{filler} paragraph {index}.</p>" for index in range(120))
    extra = (
        '<sec sec-type="results"><title>Results</title>'
        "<p>The intervention lowered tissue mass in the cohort.</p>"
        + paragraphs
        + '<table-wrap id="t9"><label>Table 9</label><table><tr><td>'
        + cell
        + "</td></tr></table></table-wrap></sec>"
    )
    return raw.replace("</body>", extra + "</body>").encode("utf-8")


def _empty_corpus_lake(tmp_path: Path) -> LakeStore:
    """50 works: 44 abstracts, 4 open JATS bodies, 2 retracted."""
    lake = LakeStore(tmp_path / "lake.db")
    rows: list[dict[str, object]] = []
    for index in range(44):
        rows.append(
            {
                "work_id": f"W_A{index}",
                "doi": f"10.2000/w-a{index}",
                "title": f"Ketogenic diet and tumour volume, cohort {index}",
                "abstract": (f"The ketogenic diet reduced tumour volume in cohort {index}."),
                "year": 2018,
                "is_oa": True,
                "license": "cc-by",
            }
        )
    body_root = tmp_path / "bodies"
    body_root.mkdir()
    for index in range(4):
        name = f"w-f{index}.xml"
        (body_root / name).write_bytes(
            _jats_body(
                "Additional method detail without the search terms",
                "The exact dose was 0.42 mg per kg",
            )
        )
        rows.append(
            {
                "work_id": f"W_F{index}",
                "doi": f"10.2000/w-f{index}",
                "pmcid": f"PMC99{index}",
                "title": f"Ketogenic diet tumour deep-read study {index}",
                "abstract": "An abstract that the deep read will replace.",
                "year": 2019,
                "is_oa": True,
                "license": "cc-by",
                "oa_body_uri": f"https://example.test/oa/{name}",
            }
        )
    rows.append(
        {
            "work_id": "W_NOID",
            "title": "ketogenic diet tumour without any identifier",
            "abstract": "The ketogenic diet reduced tumour volume.",
            "year": 2016,
            "is_oa": True,
            "license": "cc-by",
        }
    )
    rows.append(
        {
            "work_id": "W_NOYEAR",
            "doi": "10.2000/w-noyear",
            "title": "ketogenic diet tumour without a year",
            "abstract": "The ketogenic diet reduced tumour volume.",
            "is_oa": True,
            "license": "cc-by",
        }
    )
    rows.append(
        {
            "work_id": "W_CLOSED",
            "doi": "10.2000/w-closed",
            "title": "ketogenic diet tumour behind a closed licence",
            "abstract": "The ketogenic diet reduced tumour volume.",
            "year": 2015,
            "is_oa": False,
            "license": "all rights reserved",
        }
    )
    for index in range(2):
        rows.append(
            {
                "work_id": f"W_R{index}",
                "doi": f"10.2000/w-r{index}",
                "title": f"Retracted ketogenic diet tumour work {index}",
                "abstract": "The ketogenic diet reduced tumour volume.",
                "year": 2017,
                "is_oa": True,
                "license": "cc-by",
                "is_retracted": True,
            }
        )
    lake.upsert_works(rows)
    return lake


def test_an_empty_corpus_is_materialized_from_the_lake_and_never_read_twice(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    """Gate: 0 papers + a 50-work lake -> one pass reads, the next one is free."""
    lake = _empty_corpus_lake(tmp_path)
    extractor = FakeExtractor()
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=extractor,
        retriever=LakeRetriever(lake),
        session_id="s1",
        fulltext_root=tmp_path / "bodies",
    )
    query = ResearchQuery("ketogenic diet tumour", max_abstracts=300, max_fulltexts=40)
    first = asyncio.run(engine.run(query))

    assert kernel.corpus().count(kind="paper") == 48, "retracted works must not be written"
    assert first.prisma_summary["pool"] == 48
    assert first.spend_summary.extractor_calls == 48, "44 abstracts + 4 deep reads"
    assert first.prisma_summary["abstract_triage"] == 44
    assert first.prisma_summary["deep_read"] == 4
    fulltext_papers = [
        entity.id
        for entity in kernel.corpus().page(kind="paper", limit=100)
        if entity.payload.get("pmcid")
    ]
    assert len(fulltext_papers) == 4
    hits = kernel.corpus().search_paper_blocks("exact dose", paper_ids=fulltext_papers, limit=10)
    assert hits, "the parsed bodies must be indexed for Zoom-In"

    calls_after_first = len(extractor.calls)
    second = asyncio.run(engine.run(query))
    assert len(extractor.calls) == calls_after_first, "no document may be read twice"
    assert second.spend_summary.extractor_calls == 0
    assert kernel.corpus().count(kind="paper") == 48, "no duplicate paper"
    # Every refusal is a logged decision, not a silent drop.
    assert first.prisma_summary["excluded_retracted"] == 2
    assert first.prisma_summary["excluded_no_identifier"] == 1
    assert first.prisma_summary["excluded_no_year"] == 1
    assert first.prisma_summary["excluded_license"] == 1

    zoomed = asyncio.run(engine.run(ResearchQuery("exact dose 0.42 mg"), paper_ids=fulltext_papers))
    assert zoomed.prisma_summary["section_zoom"] >= 1
    zoom_claims = [
        claim
        for paper_id in fulltext_papers
        for claim in kernel.corpus().claims_of(paper_id)
        if claim.payload["evidence_tier"] == "table"
    ]
    assert zoom_claims
    payload = zoom_claims[0].payload
    entity = kernel.corpus().get(payload["paper_id"])
    text = artifacts.get(str(entity.payload["artifact_sha256"]))
    start, end = payload["quote_offsets"]
    assert text[start:end] == payload["quote"]

    calls_after_zoom = len(extractor.calls)
    again = asyncio.run(engine.run(ResearchQuery("exact dose 0.42 mg"), paper_ids=fulltext_papers))
    assert len(extractor.calls) == calls_after_zoom, "a zoomed block is memory too"
    assert again.spend_summary.extractor_calls == 0
    lake.close()


def test_follow_up_zoom_reads_an_unread_block_exactly_once(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    body = "The exact dose was 0.42 mg per kg"
    text = LONG_TEXT + "\n" + body + "\n"
    paper = make_paper(kernel, artifacts, doi="10.1000/follow-up-zoom", text=text)
    extractor = FakeExtractor()
    engine = ResearchSwarm(kernel, artifacts, extractor=extractor, session_id="s1")
    run = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour"), paper_ids=[paper]))
    assert engine.pool_of(run.run_id) == [paper]

    start = text.index(body)
    kernel.corpus().index_paper_blocks(
        paper, [("Table 3", "table-row", start, start + len(body), body)]
    )
    report = asyncio.run(engine.zoom(run.run_id, "exact dose 0.42"))
    assert report.blocks == ((paper, "Table 3"),)
    assert report.claims == 1
    claim = kernel.corpus().claims_of(paper)[-1]
    assert claim.payload["evidence_tier"] == "table"
    assert claim.payload["locator"] == "Table 3"

    again = asyncio.run(engine.zoom(run.run_id, "exact dose 0.42"))
    assert again.blocks == ()
    assert again.claims == 0


def test_zoom_never_reads_a_paper_outside_the_run_pool(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    other = make_paper(
        kernel, artifacts, doi="10.1000/other-pool", text=LONG_TEXT + "\nexact dose 9 mg\n"
    )
    paper = make_paper(
        kernel, artifacts, doi="10.1000/zoom-pool", text=LONG_TEXT + "\nexact dose 1 mg\n"
    )
    engine = ResearchSwarm(kernel, artifacts, extractor=FakeExtractor(), session_id="s1")
    run = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour"), paper_ids=[paper]))
    body = "exact dose 9 mg"
    text_other = artifacts.get(str(kernel.corpus().get(other).payload["artifact_sha256"]))
    offset = text_other.index(body)
    kernel.corpus().index_paper_blocks(
        other, [("Table 9", "table-row", offset, offset + len(body), body)]
    )
    report = asyncio.run(engine.zoom(run.run_id, "exact dose"))
    assert report.blocks == ()


def test_zoom_without_an_extractor_is_a_refusal(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    engine = ResearchSwarm(kernel, artifacts, session_id="s1")
    with pytest.raises(ValidationError, match="extractor"):
        asyncio.run(engine.zoom("swarm-missing", "dose"))


def test_falsification_unavailable_reason_is_a_fixed_code(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore
) -> None:
    paper = make_paper(kernel, artifacts, doi="10.1000/no-claims")
    engine = ResearchSwarm(kernel, artifacts, falsifier=FakeExtractor())
    result = asyncio.run(engine.run(ResearchQuery("ketogenic diet tumour"), paper_ids=[paper]))
    assert result.falsification == {
        "available": False,
        "reason_code": "no_claims",
        "reason": "the run has no claims to falsify",
    }
