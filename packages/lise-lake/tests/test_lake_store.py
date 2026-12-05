"""LakeStore: works, citations and BM25 over one local SQLite file."""

from __future__ import annotations

from pathlib import Path

import pytest

from lise.models import ValidationError
from lise_lake.store import LakeStore


def _work(work_id: str, **fields: object) -> dict[str, object]:
    row: dict[str, object] = {"work_id": work_id, "title": "", "abstract": ""}
    row.update(fields)
    return row


def test_init_is_idempotent(tmp_path: Path) -> None:
    first = LakeStore(tmp_path / "lake.db")
    first.upsert_works([_work("W1", title="Ketogenic diet")])
    first.close()
    second = LakeStore(tmp_path / "lake.db")
    assert second.counts() == {"works": 1, "citations": 0, "vectors": 0}
    second.close()


def test_upsert_merges_and_is_idempotent(lake: LakeStore) -> None:
    lake.upsert_works(
        [_work("W1", title="Original title", abstract="Original abstract", year=2020)]
    )
    lake.upsert_works(
        [_work("W1", doi="10.1000/x", cited_by_count=5, is_retracted=1, title="Updated title")]
    )
    lake.upsert_works([_work("W1", title="")])
    rows = lake.get_many(["W1"])
    assert len(lake.get_many(["W1"])) == 1
    assert lake.counts()["works"] == 1
    stored = rows["W1"]
    assert stored["title"] == "Updated title"
    assert stored["abstract"] == "Original abstract"
    assert stored["doi"] == "10.1000/x"
    assert stored["cited_by_count"] == 5
    assert stored["is_retracted"] == 1
    assert stored["year"] == 2020


def test_bm25_ranks_and_filters(lake: LakeStore) -> None:
    lake.upsert_works(
        [
            _work(
                "W1",
                title="Ketogenic diet reduces tumour volume",
                abstract="Ketogenic diet reduced tumour growth in mice.",
                year=2020,
            ),
            _work(
                "W2",
                title="Standard chow and body weight",
                abstract="Standard chow did not change tumour volume.",
                year=2010,
            ),
            _work(
                "W3",
                title="Unrelated physics paper",
                abstract="Alloys and dislocations.",
                year=2020,
            ),
        ]
    )
    hits = lake.search_lexical("ketogenic tumour", limit=10)
    assert [work_id for work_id, _score in hits][:1] == ["W1"]
    assert {work_id for work_id, _score in lake.search_lexical("tumour volume", limit=10)} == {
        "W1",
        "W2",
    }
    dated = lake.search_lexical("tumour volume", limit=10, year_from=2015)
    assert {work_id for work_id, _score in dated} == {"W1"}
    with pytest.raises(ValidationError, match="query"):
        lake.search_lexical("   ", limit=10)


def test_citations_have_both_directions(lake: LakeStore) -> None:
    lake.upsert_works(
        [_work("W" + str(index), title="Work " + str(index)) for index in range(1, 5)]
    )
    lake.add_citations([("W1", "W2"), ("W3", "W2"), ("W2", "W4")])
    assert lake.counts()["citations"] == 3
    assert lake.ancestors_of(["W1", "W3"]) == [("W2", 2)]
    assert lake.descendants_of(["W2"]) == [("W1", 1), ("W3", 1)]
    assert lake.ancestors_of(["W2"]) == [("W4", 1)]
    assert lake.descendants_of(["W4"]) == [("W2", 1)]
    assert lake.ancestors_of(["missing"]) == []


def test_vectors_are_quantized_and_cached(lake: LakeStore) -> None:
    lake.upsert_works([_work("W1", title="A"), _work("W2", title="B")])
    lake.upsert_vectors([("W1", [1.0, -2.0, 3.0, 0.0]), ("W2", [-1.0, 2.0, -3.0, 1.0])])
    assert lake.counts()["vectors"] == 2
    stored = lake.vectors()
    assert set(stored) == {"W1", "W2"}
    assert stored["W1"].dims == 4
    assert stored["W1"].bits != stored["W2"].bits
    lake.upsert_vectors([("W1", [1.0, -2.0, 3.0, 0.0])])
    assert lake.counts()["vectors"] == 2


def test_citations_of_unknown_works_are_refused(lake: LakeStore) -> None:
    lake.upsert_works([_work("W1", title="A")])
    with pytest.raises(ValidationError, match="unknown work"):
        lake.add_citations([("W1", "missing")])


def test_aliases_survive_a_source_merge(lake: LakeStore) -> None:
    lake.upsert_works([{"work_id": "pmid:555", "pmid": "555", "doi": "10.1/x", "title": "A"}])
    lake.add_alias("W555", "pmid:555")
    lake.add_alias("W555", "pmid:555")
    assert lake.resolve_alias("W555") == "pmid:555"
    assert lake.resolve_alias("W999") is None
    with pytest.raises(ValidationError, match="unknown work"):
        lake.add_alias("W1", "missing")
    with pytest.raises(ValidationError, match="alias"):
        lake.add_alias("W555", "other")


def test_self_edges_are_validated_then_ignored(lake: LakeStore) -> None:
    lake.upsert_works([_work("W1", title="A")])
    with pytest.raises(ValidationError, match="unknown work"):
        lake.add_citations([("missing", "missing")])
    assert lake.add_citations([("W1", "W1")]) == 0
    assert lake.counts()["citations"] == 0


def test_a_future_schema_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "lake.db"
    store = LakeStore(path)
    with store._conn:
        store._conn.execute("UPDATE lake_meta SET value = '99' WHERE key = 'schema_version'")
    store.close()
    with pytest.raises(ValidationError, match="schema"):
        LakeStore(path)


def test_buffered_citations_are_resolved_and_counted(lake: LakeStore) -> None:
    lake.upsert_works([_work("W1", title="A"), _work("W2", title="B")])
    lake.buffer_citations([("W1", "W2"), ("W1", "W2"), ("W1", "missing")])
    inserted, unknown = lake.resolve_buffered_citations()
    assert inserted == 1
    assert unknown == 1
    assert lake.counts()["citations"] == 1
    assert lake.resolve_buffered_citations() == (0, 0)
