"""lise-web serve: one command, real databases, the same HTTP contract."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from lise.artifacts import FileArtifactStore
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper, StudyContext, canonical_payload
from lise.service import attach_claim, attach_context, attach_paper
from lise_lake.store import LakeStore
from lise_ontology.builder import build_ontology
from lise_web import cli, serve
from lise_web.app import create_app

CLAIM_FACETS = {
    "system": "Mus musculus",
    "intervention": "ketogenic diet",
    "outcome": "tumour volume",
    "outcome_class": "tumor_burden",
    "study_type": "in_vivo",
}
TEXT_A = "Methods: mice received a ketogenic diet.\nResults: ketogenic diet reduced tumour volume to 140 mm3.\n"
TEXT_B = "Methods: mice received a ketogenic diet.\nResults: ketogenic diet raised tumour volume to 900 mm3.\n"


def _seed(tmp_path: Path) -> tuple[Path, Path, Path, list[str]]:
    db = tmp_path / "corpus.db"
    artifacts = FileArtifactStore(tmp_path / "artifacts")
    papers: list[str] = []
    with SqliteKernel(db) as kernel:
        for index, (text, direction) in enumerate(((TEXT_A, "decrease"), (TEXT_B, "increase"))):
            paper_id = attach_paper(
                kernel,
                Paper(
                    title=f"Ketogenic diet tumour study {index}",
                    authors=("A",),
                    year=2020,
                    doi=f"10.1000/serve-{index}",
                    license="cc-by",
                    allowed_use="open",
                ),
                session_id="s1",
                artifact_store=artifacts,
                artifact_text=text,
            )
            papers.append(paper_id)
            quote = (
                "ketogenic diet reduced tumour volume"
                if direction == "decrease"
                else ("ketogenic diet raised tumour volume")
            )
            start = text.index(quote)
            claim_id = attach_claim(
                kernel,
                Claim(
                    text="The diet changed tumour volume",
                    paper_id=paper_id,
                    locator="Results",
                    quote=quote,
                    quote_offsets=(start, start + len(quote)),
                    facets={**CLAIM_FACETS, "direction": direction},
                ),
                session_id="s1",
                artifact_store=artifacts,
            )
            if index == 0:
                entity_id = kernel.corpus().add_entity(
                    "entity",
                    canonical_payload(
                        "entity",
                        {
                            "type": "protein",
                            "label": "MDM2",
                            "curie": "UniProt:Q00987",
                            "source": "manual",
                        },
                    ),
                    session_id="s1",
                )
                kernel.corpus().link(
                    claim_id,
                    entity_id,
                    "mentions",
                    justification="the claim names MDM2",
                    source=paper_id,
                )
                context_quote = "mice received a ketogenic diet"
                c_start = text.index(context_quote)
                attach_context(
                    kernel,
                    StudyContext(
                        paper_id=paper_id,
                        name="arm_kd",
                        system="Mus musculus",
                        study_type="in_vivo",
                        intervention="ketogenic diet",
                        locator="Methods",
                        quote=context_quote,
                        quote_offsets=(c_start, c_start + len(context_quote)),
                        dosage_regime="6:1 ketogenic diet",
                    ),
                    session_id="s1",
                    artifact_store=artifacts,
                )
    lake = LakeStore(tmp_path / "lake.db")
    lake.upsert_works(
        [
            {
                "work_id": f"W{index}",
                "doi": f"10.1000/serve-{index}",
                "title": f"Ketogenic diet tumour study {index}",
                "abstract": "ketogenic diet tumour volume",
                "year": 2020,
                "is_oa": True,
                "license": "cc-by",
            }
            for index in range(2)
        ]
    )
    lake.close()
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
    return db, tmp_path / "lake.db", ontology, papers


def test_serve_builds_services_over_real_databases(tmp_path: Path) -> None:
    db, lake, ontology, papers = _seed(tmp_path)
    args = serve.build_parser().parse_args(
        [
            "--db",
            str(db),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--lake",
            str(lake),
            "--ontology",
            str(ontology),
        ]
    )
    app = serve.build_services(args)
    try:
        with TestClient(create_app(app.services)) as client:
            response = client.post(
                "/api/runs",
                json={
                    "question": "ketogenic diet tumour volume",
                    "paper_ids": papers,
                },
            )
            assert response.status_code == 201, response.text
            run_id = response.json()["run_id"]
            for _ in range(500):
                summary = client.get(f"/api/runs/{run_id}").json()
                if summary["status"] != "running":
                    break
            assert summary["status"] == "completed", summary

            matrix = client.get(f"/api/runs/{run_id}/matrix")
            assert matrix.status_code == 200, matrix.text
            assert matrix.json()["summary"]["pairs"] >= 1

            contexts = client.get(f"/api/runs/{run_id}/contexts")
            assert contexts.status_code == 200
            assert isinstance(contexts.json()["contexts"], list)

            bio = client.get(f"/api/runs/{run_id}/bio")
            assert bio.status_code == 200, bio.text
            body = bio.json()
            assert body["enabled"] is True
            # The core canonicalises the prefix to upper case; the bus still
            # routes it to the UniProt adapter.
            assert "UNIPROT:Q00987" in body["curies"]
            assert body["facts"], "the fixture transport must answer the CURIE"
            assert isinstance(body["flags"], list)
            assert "skipped" in body
    finally:
        app.close()


def test_serve_refuses_a_model_without_a_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("LISE_LLM_API_KEY", raising=False)
    code = serve.main(
        [
            "--db",
            str(tmp_path / "db.sqlite"),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--model",
            "fake/model",
        ]
    )
    assert code == 2


def test_the_cli_dispatches_demo_and_serve() -> None:
    assert cli.main([]) == 0
    assert cli.main(["unknown"]) == 2
