"""Structural hypothesis candidates: generation, ranking and idempotency."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from lise import hypotheses
from lise.cli import main
from lise.kernel import SqliteKernel
from lise.models import Claim, Paper
from lise.service import attach_claim, attach_paper, create_hypothesis


def _facets(
    arm: str,
    outcome: str,
    direction: str,
    study_type: str,
    *,
    outcome_class: str | None = None,
) -> dict[str, str]:
    facets = {
        "system": "tumour",
        "intervention": arm,
        "outcome": outcome,
        "direction": direction,
        "study_type": study_type,
    }
    if outcome_class is not None:
        facets["outcome_class"] = outcome_class
    return facets


def _spec(pmcid: str, arm: str, outcome: str, direction: str, study_type: str) -> dict[str, Any]:
    text = f"{arm} {direction} {outcome} in {study_type} model {pmcid}."
    return {
        "pmcid": pmcid,
        "text": text,
        "facets": _facets(arm, outcome, direction, study_type),
    }


def _seed(kernel: SqliteKernel, specs: list[dict[str, Any]]) -> list[str]:
    paper_ids: dict[str, str] = {}
    ids: list[str] = []
    for spec in specs:
        pmcid = str(spec["pmcid"])
        if pmcid not in paper_ids:
            paper_ids[pmcid] = attach_paper(
                kernel,
                Paper(
                    title=f"Paper {pmcid}",
                    authors=("A. Author",),
                    year=2024,
                    pmcid=pmcid,
                    doi=f"10.1000/{pmcid.lower()}",
                ),
                session_id="s",
            )
        text = str(spec["text"])
        ids.append(
            attach_claim(
                kernel,
                Claim(
                    text=text,
                    paper_id=paper_ids[pmcid],
                    locator="section:Results",
                    quote=text,
                    quote_offsets=(0, len(text)),
                    facets=spec["facets"],
                ),
                session_id="s",
                require_artifact=False,
            )
        )
    return ids


def _contradiction_specs() -> list[dict[str, Any]]:
    return [
        _spec(
            f"PMC000000{index}",
            "ketogenic diet vs standard diet",
            "tumour burden",
            direction,
            "in_vivo",
        )
        for index, direction in enumerate(("decrease", "increase", "decrease", "increase"), 1)
    ]


def test_empty_corpus_returns_an_empty_result(kernel: SqliteKernel) -> None:
    result = hypotheses.generate_candidates(kernel)

    assert result["candidates"] == []
    assert result["counts"] == {
        "contradiction": 0,
        "empty_cell": 0,
        "negative_result": 0,
        "emitted": 0,
    }
    assert result["scan"]["algorithm"] == hypotheses.CANDIDATE_ALGORITHM


def test_contradiction_cluster_is_one_candidate(kernel: SqliteKernel) -> None:
    _seed(kernel, _contradiction_specs())

    result = hypotheses.generate_candidates(kernel)
    found = [c for c in result["candidates"] if c["kind"] == "contradiction"]

    assert len(found) == 1
    candidate = found[0]
    assert len(candidate["support"]["claims"]) == 4
    assert len(candidate["support"]["papers"]) == 4
    assert "ketogenic diet" in candidate["text"]
    assert "tumour burden" in candidate["text"]
    assert "in_vivo" in candidate["text"]
    assert "limited recall" in " ".join(candidate["provenance"]["limitations"])
    assert candidate["provenance"]["source"] == "corpus_conflicts"


def test_empty_cells_are_pruned_and_never_existing(kernel: SqliteKernel) -> None:
    specs = (
        [_spec(f"PMC00000{i}", "diet A", "growth X", "decrease", "rct") for i in (1, 2)]
        + [_spec(f"PMC0000{i}", "diet B", "growth X", "decrease", "rct") for i in (11, 12)]
        + [_spec(f"PMC0000{i}", "diet C", "growth Y", "decrease", "rct") for i in (21, 22)]
    )
    _seed(kernel, specs)

    result = hypotheses.generate_candidates(kernel, min_support=2, top_k_per_cell=1)
    found = [c for c in result["candidates"] if c["kind"] == "empty_cell"]

    assert len(found) == 2
    assert found[0]["provenance"]["source"] == "claim_index"
    assert any(
        "entity-resolved" in line or "text-normalized" in line
        for line in found[0]["provenance"]["limitations"]
    )
    assert found[0]["subject"]["arm"] in ("diet a", "diet b")

    unpruned = hypotheses.generate_candidates(kernel, min_support=2, top_k_per_cell=3)
    found_unpruned = [c for c in unpruned["candidates"] if c["kind"] == "empty_cell"]
    assert len(found_unpruned) == 3
    triples = {
        (c["subject"]["arm"], c["subject"]["outcome"], c["subject"]["study_type"])
        for c in found_unpruned
    }
    assert ("diet a", "growth x", "rct") not in triples
    assert ("diet b", "growth x", "rct") not in triples
    assert ("diet c", "growth y", "rct") not in triples


def test_negative_results_come_only_from_no_effect(kernel: SqliteKernel) -> None:
    specs = [
        _spec("PMC0000031", "diet A", "growth X", "no_effect", "in_vitro"),
        _spec("PMC0000032", "diet A", "growth X", "no_effect", "in_vitro"),
        _spec("PMC0000033", "diet A", "growth X", "increase", "in_vitro"),
    ]
    _seed(kernel, specs)

    result = hypotheses.generate_candidates(kernel, min_support=2)
    found = [c for c in result["candidates"] if c["kind"] == "negative_result"]

    assert len(found) == 1
    assert found[0]["support"]["count"] == 2
    assert "replicat" in found[0]["text"].lower()
    assert any("publication bias" in line.lower() for line in found[0]["provenance"]["limitations"])


def test_dedupe_key_ignores_support_and_distinguishes_subjects(kernel: SqliteKernel) -> None:
    _seed(kernel, _contradiction_specs())
    candidate = next(c for c in hypotheses.generate_candidates(kernel)["candidates"])
    grown = json.loads(json.dumps(candidate))
    grown["support"] = {"claims": [], "papers": [], "count": 99}
    grown["score"] = 0.9999

    assert hypotheses.dedupe_key(grown) == hypotheses.dedupe_key(candidate)
    other_kind = {**candidate, "kind": "empty_cell"}
    assert hypotheses.dedupe_key(other_kind) != hypotheses.dedupe_key(candidate)
    other_arm = {
        **candidate,
        "subject": {**candidate["subject"], "arm": "another arm"},
    }
    assert hypotheses.dedupe_key(other_arm) != hypotheses.dedupe_key(candidate)
    assert hypotheses.dedupe_key(candidate).startswith("hypothesis:")


def test_ranking_is_deterministic_and_components_recompute(kernel: SqliteKernel) -> None:
    _seed(kernel, _contradiction_specs())
    result = hypotheses.generate_candidates(kernel)
    candidates = result["candidates"]

    shuffled = list(candidates)
    random.Random(7).shuffle(shuffled)
    assert hypotheses._rank(shuffled) == hypotheses._rank(candidates)

    for candidate in candidates:
        components = candidate["components"]
        weighted = components["weighted"]
        assert set(components["weights"]) == {"testability", "cost", "plausibility"}
        assert set(weighted) == set(components["weights"])
        assert candidate["score"] == round(sum(weighted.values()), 4)
        assert 0.0 <= candidate["score"] <= 1.0
        assert 1 <= candidate["experiment_cost"]["ordinal"] <= 6
        assert 0.0 <= candidate["prior_plausibility"]["score"] <= 1.0
    keys = [(-c["score"], hypotheses._KIND_RANK[c["kind"]], c["dedupe_key"]) for c in candidates]
    assert keys == sorted(keys)


def test_ensure_and_materialize_are_idempotent(kernel: SqliteKernel) -> None:
    _seed(kernel, _contradiction_specs())
    candidate = next(c for c in hypotheses.generate_candidates(kernel)["candidates"])

    first = hypotheses.ensure_candidate(kernel, candidate, session_id="s")
    second = hypotheses.ensure_candidate(kernel, candidate, session_id="s")

    assert first["created"] is True
    assert second["created"] is False
    assert first["hypothesis_id"] == second["hypothesis_id"]
    assert kernel.corpus().count(kind="hypothesis") == 1
    assert len(kernel.corpus().hypothesis_versions(first["hypothesis_id"])) == 1

    rows = hypotheses.materialize_candidates(kernel, [candidate, candidate], session_id="s")
    assert len(rows) == 2
    assert rows[0]["created"] is False
    assert rows[1]["created"] is False
    assert kernel.corpus().count(kind="hypothesis") == 1


def test_materialize_creates_from_an_empty_corpus(kernel: SqliteKernel) -> None:
    _seed(kernel, _contradiction_specs())
    candidate = next(c for c in hypotheses.generate_candidates(kernel)["candidates"])

    rows = hypotheses.materialize_candidates(kernel, [candidate, candidate], session_id="s")

    assert [row["created"] for row in rows] == [True, False]
    assert rows[0]["hypothesis_id"] == rows[1]["hypothesis_id"]
    assert kernel.corpus().count(kind="hypothesis") == 1


def test_create_hypothesis_with_dedupe_key_reuses_existing(kernel: SqliteKernel) -> None:
    first = create_hypothesis(
        kernel, "A testable idea", session_id="s", dedupe_key="hypothesis:" + "a" * 32
    )
    second = create_hypothesis(
        kernel, "A testable idea", session_id="s", dedupe_key="hypothesis:" + "a" * 32
    )

    assert first == second
    assert kernel.corpus().count(kind="hypothesis") == 1


def test_cli_json_and_create(tmp_path: Path) -> None:
    db = tmp_path / "cli.db"
    with SqliteKernel(db) as kernel:
        _seed(kernel, _contradiction_specs())

    assert main(["hypotheses", "--db", str(db), "--json"]) == 0
    # The JSON door writes to stdout; main returns 0 for a non-empty result.
    with SqliteKernel(db) as kernel:
        _ = kernel.corpus().count(kind="hypothesis")

    assert main(["hypotheses", "--db", str(db), "--create", "--session", "s"]) == 0
    assert main(["hypotheses", "--db", str(db), "--create", "--session", "s"]) == 0
    with SqliteKernel(db) as kernel:
        assert kernel.corpus().count(kind="hypothesis") >= 1
