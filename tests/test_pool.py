"""Tests for the local pool catalogue and its snapshot builders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lise.pool import Pool, PoolError, init_pool, normalise_issn, quartiles
from lise.pool_build import (
    import_fulltext,
    import_scimago,
    import_works,
    refresh_quartiles,
)

SCIMAGO_HEADER = "Title,field,year,SJR,h-index,avg_citations,Issn,Sourceid\n"


def _scimago_csv(path: Path) -> Path:
    rows = [
        ("A", 1000, 2024, 10.0, 11112222),
        ("B", 1000, 2024, 8.0, 11112223),
        ("C", 1000, 2024, 6.0, 11112224),
        ("D", 1000, 2024, 4.0, 11112225),
        ("E", 1000, 2024, 2.0, 11112226),
        ("F", 1000, 2024, 1.0, 11112227),
        ("G", 1000, 2024, 0.5, 11112228),
        ("H", 1000, 2024, 0.1, 11112229),
    ]
    body = "".join(
        f"{title},{field},{year},{sjr},5,1.0,{issn},1\n" for title, field, year, sjr, issn in rows
    )
    path.write_text(SCIMAGO_HEADER + body, encoding="utf-8")
    return path


def _work(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "openalex_id": "W1",
        "doi": "10.1000/x",
        "pmcid": "PMC1",
        "title": "A work",
        "year": 2024,
        "issn_l": "1111-2222",
        "journal": "Journal A",
        "domain": "Life Sciences",
        "field": "Genetics",
        "subfield": "Molecular Biology",
        "topic": "Gene regulation",
        "is_oa": True,
        "license": "cc-by",
        "cited_by_count": 10,
    }
    base.update(changes)
    return base


def test_normalise_issn_accepts_both_forms() -> None:
    assert normalise_issn("11112222") == "1111-2222"
    assert normalise_issn("1111-222X") == "1111-222X"
    assert normalise_issn("") == ""
    assert normalise_issn("nope") == ""


def test_quartiles_split_a_cohort_into_equal_buckets() -> None:
    members = [(f"j{index}", float(10 - index)) for index in range(8)]

    ranked = quartiles(members)

    assert ranked["j0"] == "Q1"
    assert ranked["j1"] == "Q1"
    assert ranked["j2"] == "Q2"
    assert ranked["j7"] == "Q4"


def test_scimago_import_computes_quartiles_by_field_year(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    csv_path = _scimago_csv(tmp_path / "scimago.csv")

    written = import_scimago(csv_path, pool_path)

    assert written == 8
    with Pool(pool_path).connect() as connection:
        rows = dict(connection.execute("SELECT issn_l, quartile FROM journals").fetchall())
    assert rows["1111-2222"] == "Q1"
    assert rows["1111-2225"] == "Q2"
    assert rows["1111-2229"] == "Q4"


def test_query_filters_by_quartile_domain_and_year(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_scimago(_scimago_csv(tmp_path / "scimago.csv"), pool_path)
    import_works(
        pool_path,
        [
            _work(),
            _work(
                openalex_id="W2",
                doi="10.1000/y",
                pmcid="PMC2",
                issn_l="1111-2225",
                title="A weak work",
            ),
            _work(
                openalex_id="W3",
                doi="10.1000/z",
                pmcid=None,
                issn_l="1111-2222",
                domain="Physical Sciences",
                field="Physics",
                title="Another field",
            ),
        ],
    )
    refresh_quartiles(pool_path)
    pool = Pool(pool_path)

    q1 = pool.query(quartile=["Q1"], domain="Life Sciences")

    assert [row["openalex_id"] for row in q1] == ["W1"]
    assert q1[0]["quartile"] == "Q1"
    assert pool.query(year_from=2025) == []


def test_query_does_not_duplicate_a_work_with_two_journal_fields(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_scimago(_scimago_csv(tmp_path / "scimago.csv"), pool_path)
    with Pool(pool_path).connect() as connection:
        connection.execute(
            "INSERT INTO journals(issn_l, year, field, title, sjr, quartile) "
            "VALUES ('1111-2222', 2024, '2000', 'A', 9.0, 'Q2')"
        )
        connection.commit()
    import_works(pool_path, [_work()])
    refresh_quartiles(pool_path)

    rows = Pool(pool_path).query(domain="Life Sciences")

    assert len(rows) == 1
    assert rows[0]["quartile"] == "Q1"


def test_fulltext_import_marks_the_work(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work()])
    pool = Pool(pool_path)
    assert pool.query(has_full_text=True) == []

    import_fulltext(
        pool_path, [{"pmcid": "PMC1", "sha256": "a" * 64, "chars": 100, "source": "pmc"}]
    )

    rows = pool.query(has_full_text=True)
    assert [row["openalex_id"] for row in rows] == ["W1"]
    assert pool.stats()["with_full_text"] == 1


def test_get_resolves_doi_and_pmcid(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work()])
    pool = Pool(pool_path)

    assert pool.get("doi:10.1000/x")["openalex_id"] == "W1"
    assert pool.get("PMC1")["openalex_id"] == "W1"
    assert pool.get("W1")["openalex_id"] == "W1"
    assert pool.get("10.9999/missing") is None


def test_unknown_quartile_is_refused(tmp_path: Path) -> None:
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)

    with pytest.raises(PoolError, match="unknown quartile"):
        Pool(pool_path).query(quartile=["Q9"])


def test_query_accepts_work_topic_and_the_old_topic_alias(tmp_path: Path) -> None:
    """The OpenAlex topic is called work_topic; topic stays as a working alias."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(
        pool_path,
        [
            _work(openalex_id="W1", topic="Gene regulation"),
            _work(openalex_id="W2", doi="10.1000/y", pmcid="PMC2", topic="Coral reefs"),
        ],
    )
    pool = Pool(pool_path)

    assert [row["openalex_id"] for row in pool.query(work_topic="gene")] == ["W1"]
    assert [row["openalex_id"] for row in pool.query(topic="coral")] == ["W2"]
