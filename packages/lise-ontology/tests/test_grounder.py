"""Grounding: names to CURIEs without guessing and without a network."""

from __future__ import annotations

import time

from lise.kernel import SqliteKernel
from lise.models import canonical_payload
from lise_ontology.grounder import OntologyGrounder


def test_expands_the_articles_own_abbreviation(grounder: OntologyGrounder) -> None:
    assert grounder.ground("βHB").status == "unmatched"
    result = grounder.ground("βHB", local_abbrevs={"βHB": "beta-hydroxybutyrate"})
    assert result.status == "matched"
    assert result.curie == "CHEBI:17066"
    assert result.label == "3-hydroxybutyric acid"
    assert result.ontology == "ChEBI"


def test_synonyms_and_labels_resolve(grounder: OntologyGrounder) -> None:
    assert grounder.ground("beta-hydroxybutyrate").curie == "CHEBI:17066"
    assert grounder.ground("(R)-3-hydroxybutyrate").curie == "CHEBI:17066"
    assert grounder.ground("HepG2").curie == "Cellosaurus:CVCL_0027"
    assert grounder.ground("Hep G2").curie == "Cellosaurus:CVCL_0027"


def test_the_index_is_readable_from_another_thread(grounder: OntologyGrounder) -> None:
    """The web threadpool and the swarm's to_thread share one grounder."""
    import threading

    seen: list[str] = []
    errors: list[BaseException] = []

    def resolve() -> None:
        try:
            seen.append(grounder.ground("beta-hydroxybutyrate").curie or "")
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=resolve)
    worker.start()
    worker.join(timeout=10)
    assert errors == []
    assert seen == ["CHEBI:17066"]


def test_homonyms_never_merge(grounder: OntologyGrounder) -> None:
    il6 = grounder.ground("IL-6", entity_type="gene")
    il6r = grounder.ground("IL-6R", entity_type="gene")
    assert il6.curie == "HGNC:5961"
    assert il6r.curie == "HGNC:5963"
    assert il6.curie != il6r.curie
    epa = grounder.ground("EPA")
    epa_dha = grounder.ground("EPA+DHA")
    assert epa.curie == "CHEBI:16737"
    assert epa_dha.curie == "CHEBI:77013"
    assert epa.curie != epa_dha.curie


def test_ambiguity_is_reported_not_resolved(grounder: OntologyGrounder) -> None:
    result = grounder.ground("IL-6")
    assert result.status == "ambiguous"
    assert result.curie is None
    assert set(result.candidates) == {"HGNC:5961", "UniProt:P05231"}
    assert grounder.ground("IL-6", entity_type="gene").curie == "HGNC:5961"
    assert grounder.ground("IL-6", entity_type="protein").curie == "UniProt:P05231"


def test_organism_hint_settles_a_gene_homonym(grounder: OntologyGrounder) -> None:
    ambiguous = grounder.ground("p53")
    assert ambiguous.status == "ambiguous"
    assert ambiguous.curie is None
    assert set(ambiguous.candidates) == {"HGNC:11998", "MGI:98834"}
    assert grounder.ground("p53", organism_hint="human").curie == "HGNC:11998"
    assert grounder.ground("p53", organism_hint="mouse").curie == "MGI:98834"


def test_unknown_names_stay_unmatched(grounder: OntologyGrounder) -> None:
    result = grounder.ground("mystery protein xyz")
    assert result.status == "unmatched"
    assert result.curie is None
    assert result.candidates == ()
    assert grounder.ground("IL-6", entity_type="cell_line").status == "unmatched"


def test_ground_corpus_writes_only_resolved_curies(grounder: OntologyGrounder) -> None:
    with SqliteKernel(":memory:") as kernel:
        corpus = kernel.corpus()
        resolved = corpus.add_entity(
            "entity",
            canonical_payload("entity", {"type": "gene", "label": "IL-6", "source": "manual"}),
            session_id="s1",
        )
        ambiguous = corpus.add_entity(
            "entity",
            canonical_payload("entity", {"type": "gene", "label": "p53", "source": "manual"}),
            session_id="s1",
        )
        unknown = corpus.add_entity(
            "entity",
            canonical_payload("entity", {"type": "gene", "label": "Zzz", "source": "manual"}),
            session_id="s1",
        )
        report = grounder.ground_corpus(kernel)
        assert report.checked == 3
        assert report.matched == 1
        assert report.ambiguous == 1
        assert report.unmatched == 1
        assert corpus.get(resolved).payload["curie"] == "HGNC:5961"  # type: ignore[union-attr]
        assert corpus.get(ambiguous).payload.get("curie") is None  # type: ignore[union-attr]
        assert corpus.get(unknown).payload.get("curie") is None  # type: ignore[union-attr]
        assert report.resolved == {resolved: "HGNC:5961"}


def test_matched_result_carries_the_ontology_type(grounder: OntologyGrounder) -> None:
    result = grounder.ground("IL-6", entity_type="gene")

    assert result.status == "matched"
    assert result.entity_type == "gene"
    assert grounder.ground("unknown xyz").entity_type == ""


def test_ground_corpus_with_a_run_id_uses_only_that_runs_facets(
    grounder: OntologyGrounder,
) -> None:
    with SqliteKernel(":memory:") as kernel:
        corpus = kernel.corpus()
        paper = corpus.add_entity(
            "paper",
            canonical_payload(
                "paper",
                {
                    "title": "Test paper",
                    "authors": ["A"],
                    "year": 2020,
                    "doi": "10.1/run-scope",
                    "artifact_sha256": "a" * 64,
                },
            ),
            session_id="s1",
        )
        il6 = corpus.add_entity(
            "entity",
            canonical_payload("entity", {"type": "gene", "label": "IL-6", "source": "manual"}),
            session_id="s1",
        )
        hepg2 = corpus.add_entity(
            "entity",
            canonical_payload(
                "entity", {"type": "cell_type", "label": "HepG2", "source": "manual"}
            ),
            session_id="s1",
        )
        claim = corpus.add_entity(
            "claim",
            canonical_payload(
                "claim",
                {
                    "text": "IL-6 rose",
                    "paper_id": paper,
                    "locator": "Results",
                    "quote": "IL-6 rose",
                    "quote_offsets": [0, 9],
                    "facets": {
                        "system": "IL-6",
                        "intervention": "none",
                        "outcome": "level",
                        "direction": "increase",
                        "study_type": "in_vitro",
                        "outcome_class": "immune_response",
                    },
                },
            ),
            session_id="s1",
        )
        corpus.link(
            claim,
            paper,
            "claim_of",
            justification="test",
            source="test",
            run_id="run-1",
        )

        report = grounder.ground_corpus(kernel, run_id="run-1")

    assert report.checked == 1
    assert report.matched == 1
    assert report.resolved == {il6: "HGNC:5961"}
    assert report.resolved.get(hepg2) is None


def test_grounding_speed(grounder: OntologyGrounder) -> None:
    names = [
        "IL-6",
        "EPA",
        "HepG2",
        "p53",
        "human",
        "IL-6R",
        "EPA+DHA",
        "beta-hydroxybutyrate",
        "Hep G2",
        "Homo sapiens",
    ]
    calls = 10_000
    rates: list[float] = []
    for _ in range(5):
        started = time.perf_counter()
        for index in range(calls):
            grounder.ground(names[index % len(names)])
        rates.append(calls / (time.perf_counter() - started))
    median = sorted(rates)[2]
    assert median > 5_000, f"grounding speed {median:.0f}/s; runs {rates}"


def test_entity_type_is_case_insensitive(grounder: object) -> None:
    assert grounder.ground("IL-6", entity_type="GENE").curie == "HGNC:5961"  # type: ignore[attr-defined]


def test_ground_corpus_does_not_report_a_conflicting_existing_curie(grounder: object) -> None:
    from lise.kernel import SqliteKernel
    from lise.models import canonical_payload

    with SqliteKernel(":memory:") as kernel:
        node = kernel.corpus().add_entity(
            "entity",
            canonical_payload(
                "entity",
                {
                    "type": "gene",
                    "label": "IL-6",
                    "curie": "CHEBI:16737",
                    "source": "manual",
                },
            ),
            session_id="s1",
        )
        report = grounder.ground_corpus(kernel)  # type: ignore[attr-defined]
        assert report.matched == 1
        assert report.resolved == {}
        payload = kernel.corpus().get(node).payload  # type: ignore[union-attr]
        assert payload["curie"] == "CHEBI:16737"
