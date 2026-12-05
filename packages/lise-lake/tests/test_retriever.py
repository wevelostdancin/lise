"""Hybrid retrieval: BM25, binary dense, co-citation snowball, RRF."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise.models import ValidationError
from lise_lake.retriever import LakeRetrievalResult, LakeRetriever
from lise_lake.store import LakeStore
from lise_ontology.builder import build_ontology
from lise_ontology.grounder import OntologyGrounder

ONTOLOGY = {
    "ontology": "test",
    "terms": [
        {
            "curie": "TST:1",
            "label": "tumour",
            "synonyms": ["tumor", "neoplasm"],
            "ontology": "TST",
            "entity_type": "phenotype",
        }
    ],
}


def _work(work_id: str, title: str, abstract: str = "", **extra: object) -> dict[str, object]:
    row: dict[str, object] = {
        "work_id": work_id,
        "title": title,
        "abstract": abstract,
        "year": 2020,
        "is_oa": True,
        "license": "cc-by",
    }
    row.update(extra)
    return row


def _seed_retraction_lake(store: LakeStore) -> None:
    store.upsert_works(
        [
            _work("W_retracted", "Ketogenic diet shrinks tumours", year=2021, is_retracted=True),
            _work("W_good", "Ketogenic diet and tumour volume", year=2020),
        ]
    )


def test_search_returns_ranked_candidates(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W1", "Ketogenic diet reduces tumour volume"),
            _work("W2", "Standard chow and body weight", year=2015),
            _work("W3", "Unrelated physics", year=2020),
        ]
    )
    result = LakeRetriever(lake).search("ketogenic tumour", limit=10)
    assert isinstance(result, LakeRetrievalResult)
    assert [candidate.work_id for candidate in result.candidates] == ["W1"]
    assert result.candidates[0].retrieval_sources == ("bm25",)
    assert result.stats["bm25"] >= 1
    assert result.candidates[0].rrf_score > 0


def test_retracted_works_never_reach_candidates(lake: LakeStore) -> None:
    _seed_retraction_lake(lake)
    result = LakeRetriever(lake).search("ketogenic diet tumour", limit=10)
    assert {candidate.work_id for candidate in result.candidates} == {"W_good"}
    assert {candidate.work_id for candidate in result.excluded_retracted} == {"W_retracted"}
    assert result.stats["excluded_retracted"] == 1


def test_year_filters_apply_to_every_source(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W1985", "Fat oxidation in transplanted tissue", year=1985),
            _work("W2020", "Ketogenic diet and tumour volume", year=2020),
        ]
    )
    lake.add_citations([("W2020", "W1985")])
    narrow = LakeRetriever(lake).search("ketogenic tumour", year_from=2000, limit=10)
    assert {candidate.work_id for candidate in narrow.candidates} == {"W2020"}
    wide = LakeRetriever(lake).search("ketogenic tumour", limit=10)
    assert {candidate.work_id for candidate in wide.candidates} == {"W1985", "W2020"}


def test_co_citation_snowball_finds_a_historical_ancestor(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W_seed", "Ketogenic diet reduces tumour growth", year=2020),
            _work("W_sister", "Ketogenic diet and tumour metabolism", year=2019),
            _work("W_ancestor", "Fat oxidation in transplanted tissue", year=1985),
            _work("W_other", "Standard chow and body weight", year=2020),
        ]
    )
    lake.add_citations([("W_seed", "W_ancestor"), ("W_sister", "W_ancestor")])
    result = LakeRetriever(lake).search("ketogenic diet tumour", limit=10)
    ids = [candidate.work_id for candidate in result.candidates]
    assert "W_ancestor" in ids
    ancestor = next(c for c in result.candidates if c.work_id == "W_ancestor")
    assert "snowball" in ancestor.retrieval_sources
    assert result.stats["snowball"] >= 1
    assert ids[0] in {"W_seed", "W_sister"}


def test_dense_index_adds_semantic_candidates(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W_aligned", "Fatty acid oxidation in liver"),
            _work("W_opposite", "Unrelated metallurgy"),
        ]
    )
    lake.upsert_vectors(
        [("W_aligned", [1.0, 1.0, 1.0, 1.0]), ("W_opposite", [-1.0, -1.0, -1.0, -1.0])]
    )
    result = LakeRetriever(lake).search("metallurgy", limit=10, query_vector=[1.0, 1.0, 1.0, 1.0])
    ids = {candidate.work_id for candidate in result.candidates}
    assert "W_aligned" in ids
    aligned = next(c for c in result.candidates if c.work_id == "W_aligned")
    assert "dense" in aligned.retrieval_sources
    assert result.stats["dense"] >= 1


def test_ontology_expansion_bridges_synonyms(tmp_path: Path, lake: LakeStore) -> None:
    ontology_path = tmp_path / "terms.json"
    ontology_path.write_text(json.dumps(ONTOLOGY))
    db = tmp_path / "ontology.db"
    build_ontology([ontology_path], db)
    with OntologyGrounder(db) as grounder:
        lake.upsert_works(
            [
                _work("W_british", "Tumour volume fell on a ketogenic diet"),
                _work("W_other", "Standard chow and body weight"),
            ]
        )
        plain = LakeRetriever(lake).search("neoplasm", limit=10)
        assert {candidate.work_id for candidate in plain.candidates} == set()
        expanded = LakeRetriever(lake, grounder=grounder).search("neoplasm", limit=10)
        assert {candidate.work_id for candidate in expanded.candidates} == {"W_british"}


def test_search_is_deterministic(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W1", "Ketogenic diet and tumour volume"),
            _work("W2", "Ketogenic diet and tumours"),
            _work("W3", "Ketogenic diet in mice"),
        ]
    )
    retriever = LakeRetriever(lake)
    first = retriever.search("ketogenic diet tumour", limit=10)
    second = retriever.search("ketogenic diet tumour", limit=10)
    assert [c.work_id for c in first.candidates] == [c.work_id for c in second.candidates]
    assert [c.rrf_score for c in first.candidates] == [c.rrf_score for c in second.candidates]


def test_empty_query_is_refused(lake: LakeStore) -> None:
    with pytest.raises(ValidationError, match="query"):
        LakeRetriever(lake).search("   ", limit=10)


def test_retracted_hits_beyond_the_limit_are_still_reported(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W_good", "Ketogenic diet and tumour volume in mice"),
            _work("W_ret", "Ketogenic diet", is_retracted=True),
        ]
    )
    result = LakeRetriever(lake).search("ketogenic diet tumour", limit=1)
    assert len(result.candidates) == 1
    assert {candidate.work_id for candidate in result.excluded_retracted} == {"W_ret"}
    assert result.stats["excluded_retracted"] == 1


def test_a_retracted_work_cannot_seed_the_snowball(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work("W_good", "Ketogenic diet and tumour metabolism", year=2020),
            _work("W_ret", "Ketogenic diet tumour trial retracted", year=2021, is_retracted=True),
            _work("W_anc", "Fat oxidation in transplanted tissue", year=1985),
        ]
    )
    lake.add_citations([("W_ret", "W_anc")])
    result = LakeRetriever(lake).search("ketogenic diet tumour", limit=10)
    assert {candidate.work_id for candidate in result.candidates} == {"W_good"}
    assert "W_anc" not in {candidate.work_id for candidate in result.candidates}


def test_snowball_respects_hops_and_frontier_order(lake: LakeStore) -> None:
    from lise_lake.snowball import co_citation_snowball

    lake.upsert_works(
        [
            {"work_id": "A", "title": "A", "abstract": ""},
            {"work_id": "B", "title": "B", "abstract": ""},
            {"work_id": "C", "title": "C", "abstract": ""},
        ]
    )
    lake.add_citations([("A", "B"), ("B", "C")])
    assert co_citation_snowball(lake, ["A"], hops=0) == []
    assert co_citation_snowball(lake, ["A"], hops=1) == [("B", 1)]
    assert co_citation_snowball(lake, ["A"], hops=2) == [("B", 1), ("C", 1)]


def test_a_dimension_mismatch_is_refused(lake: LakeStore) -> None:
    lake.upsert_works([_work("W1", "Ketogenic diet")])
    lake.upsert_vectors([("W1", [1.0, -1.0, 1.0, -1.0])])
    with pytest.raises(ValidationError, match="dimension"):
        LakeRetriever(lake).search("ketogenic", query_vector=[1.0, 2.0, 3.0])
