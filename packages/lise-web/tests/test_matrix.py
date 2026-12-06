"""Delta matrix read model: exact shapes, server-side evidence filter."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from web_helpers import complete_run

from lise.models import Claim, Paper
from lise.service import attach_claim, attach_paper
from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder
from lise_web.services import WebServices

_CLAIM_KEYS = {
    "claim_id",
    "citation_token",
    "quote",
    "quote_offsets",
    "text",
    "locator",
    "evidence_tier",
    "facets",
    "context_id",
    "paper",
}
_PAPER_KEYS = {"paper_id", "title", "year", "doi", "pmid", "pmcid", "is_retracted"}
_PROOF_KEYS = {"a_citation", "b_citation", "verdict", "axes", "chain", "evidence_tiers"}


def test_matrix_shape_and_claim_refs(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    body = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    assert body["run_id"] == run_id
    assert body["evidence"] == "all"
    assert set(body["summary"]) == {"contradiction", "conditional_divergence", "pairs"}
    assert set(body["tiers"]) == {"full_text", "table", "supplement", "abstract"}
    assert body["pairs"]
    for pair in body["pairs"]:
        assert {"verdict", "axes", "reason", "group", "a", "b", "proof"} <= set(pair)
        for side in ("a", "b"):
            claim = pair[side]
            assert set(claim) >= _CLAIM_KEYS
            assert len(claim["quote_offsets"]) == 2
            assert claim["quote_offsets"][0] < claim["quote_offsets"][1]
            assert set(claim["paper"]) >= _PAPER_KEYS
            assert isinstance(claim["paper"]["is_retracted"], bool)
        proof = pair["proof"]
        assert proof is None or set(proof) == _PROOF_KEYS


def test_matrix_group_is_server_computed(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    pairs = demo_client.get(f"/api/runs/{run_id}/matrix").json()["pairs"]
    assert any(" · " in pair["group"] for pair in pairs)
    first = pairs[0]
    facets = first["a"]["facets"]
    expected = facets["system"] + " · " + facets["outcome"] + " · " + facets["study_type"]
    assert first["group"] == expected


def test_matrix_proof_is_verdict_proof(demo_client: TestClient, demo_services: WebServices) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    pairs = demo_client.get(f"/api/runs/{run_id}/matrix").json()["pairs"]
    proof_pairs = [pair for pair in pairs if pair["proof"] is not None]
    assert proof_pairs
    proof = proof_pairs[0]["proof"]
    assert proof["a_citation"] == proof_pairs[0]["a"]["citation_token"]
    assert proof["b_citation"] == proof_pairs[0]["b"]["citation_token"]
    assert isinstance(proof["axes"], dict)
    assert all(isinstance(step, list) and len(step) == 3 for step in proof["chain"])


def test_full_text_filter_changes_pairs_and_counts(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    all_view = demo_client.get(f"/api/runs/{run_id}/matrix?evidence=all").json()
    full_view = demo_client.get(f"/api/runs/{run_id}/matrix?evidence=full_text").json()
    assert len(full_view["pairs"]) < len(all_view["pairs"])
    assert full_view["summary"]["pairs"] == len(full_view["pairs"])
    assert full_view["tiers"] == {
        "full_text": 2 * len(full_view["pairs"]),
        "table": 0,
        "supplement": 0,
        "abstract": 0,
    }
    for pair in full_view["pairs"]:
        assert pair["a"]["evidence_tier"] == "full_text"
        assert pair["b"]["evidence_tier"] == "full_text"


def test_matrix_is_scoped_to_the_run_pool(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    """A second topic in the same DB must not leak claims into this run."""
    run_id, _ = complete_run(demo_client, demo_services)
    before = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    seed = before["pairs"][0]["a"]
    text = "Alien cohort increased tumour volume in an unrelated model."
    paper_id = attach_paper(
        demo_services.store,
        Paper(
            title="Alien paper",
            authors=("X",),
            year=2024,
            local_id="alien-1",
            source="manual",
            license="cc-by",
            allowed_use="open",
        ),
        session_id="alien",
        topic_id="alien-topic",
        artifact_store=demo_services.artifacts,
        artifact_text=text,
    )
    quote = text.split(".")[0] + "."
    attach_claim(
        demo_services.store,
        Claim(
            text="Alien finding",
            paper_id=paper_id,
            locator="Results",
            quote=quote,
            quote_offsets=(text.index(quote), text.index(quote) + len(quote)),
            facets=dict(seed["facets"]),
        ),
        session_id="alien",
        topic_id="alien-topic",
        artifact_store=demo_services.artifacts,
    )
    after = demo_client.get(f"/api/runs/{run_id}/matrix").json()
    assert after["summary"]["pairs"] == before["summary"]["pairs"]
    assert [(p["a"]["claim_id"], p["b"]["claim_id"]) for p in after["pairs"]] == [
        (p["a"]["claim_id"], p["b"]["claim_id"]) for p in before["pairs"]
    ]


def test_matrix_invalid_evidence_is_422(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    assert demo_client.get(f"/api/runs/{run_id}/matrix?evidence=wrong").status_code == 422


def test_matrix_paper_retraction_flag_is_real(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    pairs = demo_client.get(f"/api/runs/{run_id}/matrix").json()["pairs"]
    assert pairs
    for pair in pairs:
        for side in ("a", "b"):
            assert pair[side]["paper"]["is_retracted"] is False


def test_matrix_quotes_are_verbatim_spans(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    run_id, _ = complete_run(demo_client, demo_services)
    pairs = demo_client.get(f"/api/runs/{run_id}/matrix").json()["pairs"]
    checked = 0
    for pair in pairs:
        for side in ("a", "b"):
            paper_id = pair[side]["paper"]["paper_id"]
            start, end = pair[side]["quote_offsets"]
            span = demo_client.get(
                f"/api/papers/{paper_id}/excerpt",
                params={"start": start, "end": end, "pad": 0},
            ).json()
            assert span["quote"] == pair[side]["quote"]
            checked += 1
    assert checked == 2 * len(pairs)


_TABLE_TEXT = (
    "Methods\n"
    "Cells were treated with Nutlin-3a at 10 micromolar for 24 hours.\n"
    "Results\n"
    "Nutlin-3a increased cell viability in the tested cells.\n"
)
_TABLE_QUOTE = "Nutlin-3a increased cell viability in the tested cells."


def _table_paper_and_claim(services: WebServices) -> tuple[str, str]:
    """A paper and one claim read from a table, with the seed's conditions.

    The population is deliberately a different one: the pair then diverges by
    the population axis, which is what a VerdictProof has to explain.
    """
    paper_id = attach_paper(
        services.store,
        Paper(
            title="Table-tier viability panel",
            authors=("T",),
            year=2024,
            local_id="demo-table-tier",
            source="manual",
            license="cc-by",
            allowed_use="open",
        ),
        session_id="table",
        artifact_store=services.artifacts,
        artifact_text=_TABLE_TEXT,
    )
    start = _TABLE_TEXT.index(_TABLE_QUOTE)
    claim_id = attach_claim(
        services.store,
        Claim(
            text="Nutlin-3a raised viability in mouse embryonic fibroblasts",
            paper_id=paper_id,
            locator="Table 1",
            quote=_TABLE_QUOTE,
            quote_offsets=(start, start + len(_TABLE_QUOTE)),
            facets={
                "system": "mouse embryonic fibroblasts",
                "intervention": "Nutlin-3a",
                "outcome": "cell viability",
                "outcome_class": "cell_growth",
                "direction": "increase",
                "study_type": "in_vitro",
                "dosage": "10 micromolar",
            },
            evidence_tier="table",
        ),
        session_id="table",
        artifact_store=services.artifacts,
    )
    return paper_id, claim_id


def _grounder(tmp_path: Path) -> OntologyGrounder:
    terms = tmp_path / "terms.json"
    terms.write_text(
        json.dumps(
            {
                "ontology": "tst",
                "terms": [
                    {
                        "curie": "CL:0000001",
                        "label": "human MDM2 wild-type cells",
                        "synonyms": [],
                        "ontology": "CL",
                        "entity_type": "cell_line",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    db = tmp_path / "ontology.db"
    build_ontology([terms], db)
    return OntologyGrounder(db)


def test_a_table_claim_is_a_matrix_ref_not_a_conflict(
    demo_client: TestClient, demo_services: WebServices
) -> None:
    """A claim read from a table is evidence, not a 409."""
    paper_id, claim_id = _table_paper_and_claim(demo_services)
    pool = [*demo_services.demo_paper_ids, paper_id]
    run_id, _ = complete_run(demo_client, demo_services, paper_ids=pool)

    response = demo_client.get(f"/api/runs/{run_id}/matrix")
    assert response.status_code == 200, response.text
    body = response.json()
    table_sides = [
        pair[side]
        for pair in body["pairs"]
        for side in ("a", "b")
        if pair[side]["evidence_tier"] == "table"
    ]
    assert table_sides, "the table claim must reach the matrix"
    assert any(side["claim_id"] == claim_id for side in table_sides)
    assert body["tiers"]["table"] == len(table_sides)

    # Gate 2 also covers /excerpt for a table-tier claim: the read must be 200
    # and the span must carry the same tier, not 409.
    side = table_sides[0]
    span_start, span_end = side["quote_offsets"]
    excerpt = demo_client.get(
        f"/api/papers/{side['paper']['paper_id']}/excerpt",
        params={"start": span_start, "end": span_end, "pad": 0},
    )
    assert excerpt.status_code == 200, excerpt.text
    assert excerpt.json()["quote"] == side["quote"]
    assert any(ref["evidence_tier"] == "table" for ref in excerpt.json()["claims"])

    deep = demo_client.get(f"/api/runs/{run_id}/matrix?evidence=full_text").json()
    # "deep evidence" is the article body: full text, table and supplement stay,
    # and only the abstract triage layer is filtered out.
    assert all(
        pair[side]["evidence_tier"] != "abstract" for pair in deep["pairs"] for side in ("a", "b")
    )
    assert deep["tiers"]["table"] >= 1, "a table claim is deep evidence and must survive"
    assert deep["tiers"]["abstract"] == 0


def test_the_proof_chain_carries_the_curie_step(
    demo_client: TestClient, demo_services: WebServices, tmp_path: Path
) -> None:
    """The grounder the services were built with reaches VerdictProof."""
    paper_id, _claim_id = _table_paper_and_claim(demo_services)
    with _grounder(tmp_path) as grounder:
        demo_services.grounder = grounder
        pool = [*demo_services.demo_paper_ids, paper_id]
        run_id, _ = complete_run(demo_client, demo_services, paper_ids=pool)
        body = demo_client.get(f"/api/runs/{run_id}/matrix").json()

    proofs = [pair["proof"] for pair in body["pairs"] if pair["proof"] is not None]
    assert proofs
    assert any(step[1].startswith("curie:") for proof in proofs for step in proof["chain"])
