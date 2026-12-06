"""Gate 11.A-3: a fresh serve run lights up BioDB without a manual seed."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from lise.artifacts import FileArtifactStore
from lise.extractor import ExtractionPrompt, RawExtraction
from lise.kernel import SqliteKernel
from lise.models import Paper
from lise.service import attach_paper
from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder
from lise_swarm.engine import ResearchSwarm
from lise_web.app import create_app
from lise_web.bio import DynamicBioProvider
from lise_web.services import WebServices

TEXT = (
    "Methods: mice received MDM2 inhibition.\n"
    "Results: MDM2 inhibition reduced tumour volume to 140 mm3.\n"
)
FACETS = {
    "system": "MDM2",
    "intervention": "MDM2 inhibition",
    "outcome": "tumour volume",
    "outcome_class": "tumor_burden",
    "direction": "decrease",
    "study_type": "in_vivo",
}


class _Extractor:
    """A deterministic transport: the model names a real ontology term."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction:
        quote = next(
            line.strip() for line in prompt.text.splitlines() if "MDM2 inhibition reduced" in line
        )
        payload = {
            "claims": [
                {
                    "text": "MDM2 inhibition reduced tumour volume",
                    "quote": quote,
                    "locator": "Results",
                    "facets": FACETS,
                }
            ]
        }
        return RawExtraction(raw_json=json.dumps(payload), model="fake")


def test_a_fresh_serve_run_writes_entities_and_serves_their_curies(tmp_path: Path) -> None:
    db = tmp_path / "corpus.db"
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    terms = tmp_path / "terms.json"
    terms.write_text(
        json.dumps(
            {
                "ontology": "tst",
                "terms": [
                    {
                        "curie": "UniProt:Q00987",
                        "label": "MDM2",
                        "synonyms": ["mouse double minute 2"],
                        "ontology": "UniProt",
                        "entity_type": "protein",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ontology = tmp_path / "ontology.db"
    build_ontology([terms], ontology)
    grounder = OntologyGrounder(ontology)
    try:
        with SqliteKernel(db) as kernel:
            paper = attach_paper(
                kernel,
                Paper(
                    title="MDM2 tumour study",
                    authors=("A",),
                    year=2024,
                    doi="10.1000/fresh-entities",
                    license="cc-by",
                    allowed_use="open",
                ),
                session_id="s1",
                artifact_store=artifacts,
                artifact_text=TEXT,
            )
            services = WebServices(
                store=kernel,
                artifacts=artifacts,
                swarm_factory=lambda: ResearchSwarm(
                    kernel,
                    artifacts,
                    extractor=_Extractor(),
                    grounder=grounder,
                    session_id="web",
                ),
                bio=DynamicBioProvider(store=kernel, artifacts=artifacts),
                grounder=grounder,
            )
            with TestClient(create_app(services)) as client:
                response = client.post(
                    "/api/runs", json={"question": "MDM2 tumour volume", "paper_ids": [paper]}
                )
                assert response.status_code == 201, response.text
                run_id = response.json()["run_id"]
                summary = {}
                for _ in range(500):
                    summary = client.get(f"/api/runs/{run_id}").json()
                    if summary["status"] != "running":
                        break
                assert summary["status"] == "completed", summary

                bio = client.get(f"/api/runs/{run_id}/bio").json()
                assert bio["enabled"] is True
                assert "UNIPROT:Q00987" in bio["curies"], bio
                assert bio["facts"], "the fixture transport must answer the run's CURIE"

            assert kernel.corpus().count(kind="entity") == 1
            entity = next(iter(kernel.corpus().page(kind="entity")))
            assert str(entity.payload["curie"]).upper() == "UNIPROT:Q00987"
    finally:
        grounder.close()
