"""Ontology entities on a fresh corpus: matched only, observed and idempotent."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from helpers import make_paper

from lise.artifacts import InMemoryArtifactStore
from lise.extractor import ExtractionPrompt, RawExtraction
from lise.kernel import SqliteKernel
from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.engine import ResearchSwarm
from lise_swarm.models import ResearchQuery

TEXT = "Methods: MDM2 expression was measured.\nResults: MDM2 inhibition reduced tumour volume.\n"
FACETS = {
    "system": "MDM2",
    "intervention": "MDM2 inhibition",
    "outcome": "tumour volume",
    "outcome_class": "tumor_burden",
    "direction": "decrease",
    "study_type": "in_vivo",
}


class Mdm2Extractor:
    """A deterministic transport whose facets name a real ontology term."""

    def __init__(self) -> None:
        self.calls: list[ExtractionPrompt] = []

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        self.calls.append(prompt)
        quote = next(line for line in prompt.text.splitlines() if "MDM2 inhibition" in line)
        return RawExtraction(
            raw_json=json.dumps(
                {
                    "claims": [
                        {
                            "text": "MDM2 inhibition reduced tumour volume",
                            "quote": quote.strip(),
                            "locator": "Results",
                            "facets": FACETS,
                        }
                    ]
                }
            ),
            model="fake",
            prompt_tokens=11,
            completion_tokens=5,
        )


class AliasExtractor:
    """Two facet values that ground to the same CURIE (an alias of one term)."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        quote = next(line for line in prompt.text.splitlines() if "MDM2 inhibition" in line)
        return RawExtraction(
            raw_json=json.dumps(
                {
                    "claims": [
                        {
                            "text": "MDM2 inhibition reduced tumour volume",
                            "quote": quote.strip(),
                            "locator": "Results",
                            "facets": {
                                **FACETS,
                                "system": "MDM2",
                                "intervention": "MDM2 protein",
                            },
                        }
                    ]
                }
            ),
            model="fake",
            prompt_tokens=11,
            completion_tokens=5,
        )


def _ontology(tmp_path: Path, terms: list[dict[str, object]]) -> OntologyGrounder:
    source = tmp_path / "terms.json"
    source.write_text(json.dumps({"ontology": "tst", "terms": terms}), encoding="utf-8")
    db = tmp_path / "ontology.db"
    build_ontology([source], db)
    return OntologyGrounder(db)


def test_a_run_creates_entities_and_mentions_then_reuses_them(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    grounder = _ontology(
        tmp_path,
        [
            {
                "curie": "HGNC:6979",
                "label": "MDM2",
                "ontology": "HGNC",
                "entity_type": "gene",
            }
        ],
    )
    paper = make_paper(kernel, artifacts, doi="10.1000/mdm2", text=TEXT)
    extractor = Mdm2Extractor()
    engine = ResearchSwarm(
        kernel, artifacts, extractor=extractor, grounder=grounder, session_id="s1"
    )
    query = ResearchQuery("MDM2 tumour volume")

    first = asyncio.run(engine.run(query, paper_ids=[paper]))
    assert first.entities >= 1
    assert first.mentions >= 1
    assert first.entities_skipped >= 1
    assert kernel.corpus().count(kind="entity") == 1
    entity = next(iter(kernel.corpus().page(kind="entity")))
    assert entity.payload["curie"] == "HGNC:6979"
    assert entity.payload["type"] == "gene"
    assert kernel.corpus().links_to(entity.id, rel="mentions")

    replayed = engine.replay(first.run_id)
    assert (replayed.entities, replayed.mentions, replayed.entities_skipped) == (
        first.entities,
        first.mentions,
        first.entities_skipped,
    )

    second = asyncio.run(engine.run(query, paper_ids=[paper]))
    assert second.entities == 0
    assert second.mentions == 0
    assert kernel.corpus().count(kind="entity") == 1
    grounder.close()


def test_two_aliases_of_one_curie_are_counted_as_one_new_node(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    grounder = _ontology(
        tmp_path,
        [
            {"curie": "HGNC:6979", "label": "MDM2", "ontology": "HGNC", "entity_type": "gene"},
            {
                "curie": "HGNC:6979",
                "label": "MDM2 protein",
                "ontology": "HGNC",
                "entity_type": "gene",
            },
        ],
    )
    paper = make_paper(kernel, artifacts, doi="10.1000/alias", text=TEXT)
    engine = ResearchSwarm(
        kernel, artifacts, extractor=AliasExtractor(), grounder=grounder, session_id="s1"
    )

    result = asyncio.run(engine.run(ResearchQuery("MDM2 tumour volume"), paper_ids=[paper]))

    assert kernel.corpus().count(kind="entity") == 1
    assert result.entities == 1, "one CURIE is one node, even through two aliases"
    grounder.close()


def test_an_ambiguous_term_creates_no_node(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    grounder = _ontology(
        tmp_path,
        [
            {"curie": "HGNC:6979", "label": "MDM2", "ontology": "HGNC", "entity_type": "gene"},
            {"curie": "HGNC:6978", "label": "MDM2", "ontology": "HGNC", "entity_type": "gene"},
        ],
    )
    paper = make_paper(kernel, artifacts, doi="10.1000/ambiguous", text=TEXT)
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=Mdm2Extractor(),
        grounder=grounder,
        session_id="s1",
    )

    result = asyncio.run(engine.run(ResearchQuery("MDM2"), paper_ids=[paper]))

    assert result.entities == 0
    assert kernel.corpus().count(kind="entity") == 0
    grounder.close()


def test_an_unmatched_term_creates_no_node(
    kernel: SqliteKernel, artifacts: InMemoryArtifactStore, tmp_path: Path
) -> None:
    grounder = _ontology(
        tmp_path,
        [{"curie": "HGNC:11998", "label": "TP53", "ontology": "HGNC", "entity_type": "gene"}],
    )
    paper = make_paper(kernel, artifacts, doi="10.1000/unmatched", text=TEXT)
    engine = ResearchSwarm(
        kernel,
        artifacts,
        extractor=Mdm2Extractor(),
        grounder=grounder,
        session_id="s1",
    )

    result = asyncio.run(engine.run(ResearchQuery("MDM2"), paper_ids=[paper]))

    assert result.entities == 0
    assert result.entities_skipped >= 1
    assert kernel.corpus().count(kind="entity") == 0
    grounder.close()
