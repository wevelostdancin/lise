"""Tests for the local pool catalogue and its snapshot builders."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lise.pool import Pool, PoolError, init_pool, normalise_issn, quartiles
from lise.pool_build import (
    import_fulltext,
    import_scimago,
    import_topics,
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


def test_pmc_versions_reads_the_version_the_catalogue_recorded(tmp_path: Path) -> None:
    """The bridge asks for a version, so the catalogue must not hide it."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_works(pool_path, [_work(pmcid="PMC1"), _work(openalex_id="W2", pmcid="PMC2")])
    import_fulltext(
        pool_path,
        [
            {"pmcid": "PMC1", "pmc_version": "PMC1.3", "source": "pmc-oa"},
            {"pmcid": "PMC2", "source": "pmc-oa"},
            {"pmcid": "PMC3", "pmc_version": "", "source": "pmc-oa"},
        ],
    )

    versions = Pool(pool_path).pmc_versions(["pmc1", "PMC2", "PMC3", "PMC404", ""])

    assert versions == {"PMC1": "PMC1.3"}
    assert Pool(pool_path).pmc_versions([]) == {}


def test_pmc_versions_ask_in_batches_the_database_can_take(tmp_path: Path) -> None:
    """A plan of ten thousand rows must not hit SQLite's parameter limit."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    rows = [
        {"pmcid": f"PMC{index}", "pmc_version": f"PMC{index}.1", "source": "pmc-oa"}
        for index in range(1, 1202)
    ]
    import_fulltext(pool_path, rows)

    versions = Pool(pool_path).pmc_versions([row["pmcid"] for row in rows])

    assert len(versions) == 1201
    assert versions["PMC1201"] == "PMC1201.1"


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


def _topics_json(path: Path) -> Path:
    """A three-topic vocabulary in the shape OpenAlex publishes."""
    records = [
        {
            "id": "T1",
            "display_name": "Gene Regulation",
            "description": "How genes are switched on and off.",
            "keywords": ["Transcription", "Promoter"],
            "subfield": {"id": "13", "display_name": "Genetics"},
            "field": {"id": "1", "display_name": "Biology"},
            "domain": {"id": "1", "display_name": "Life Sciences"},
        },
        {
            "id": "T2",
            "display_name": "Coral Reef Bleaching",
            "description": "Thermal stress on reef ecosystems.",
            "keywords": ["Coral", "Climate"],
            "subfield": {"id": "23", "display_name": "Ecology"},
            "field": {"id": "2", "display_name": "Environmental Science"},
            "domain": {"id": "3", "display_name": "Physical Sciences"},
        },
        {
            "id": "T3",
            "display_name": "Protein Folding",
            "description": "Chaperones and misfolding diseases.",
            "keywords": ["Chaperone", "Amyloid"],
            "subfield": {"id": "13", "display_name": "Genetics"},
            "field": {"id": "1", "display_name": "Biology"},
            "domain": {"id": "1", "display_name": "Life Sciences"},
        },
    ]
    path.write_text(json.dumps(records), encoding="utf-8")
    return path


def test_import_topics_fills_the_vocabulary(tmp_path: Path) -> None:
    """The vocabulary is loaded with its hierarchy and stays searchable."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    imported = import_topics(_topics_json(tmp_path / "topics.json"), pool_path)

    assert imported == 3
    with Pool(pool_path).connect() as connection:
        row = connection.execute(
            "SELECT display_name, keywords, subfield, field, domain FROM topics WHERE id = ?",
            ("T2",),
        ).fetchone()
        assert row["display_name"] == "Coral Reef Bleaching"
        assert row["keywords"] == "Coral; Climate"
        assert row["domain"] == "Physical Sciences"
    assert Pool(pool_path).topics_count() == 3


def test_resolve_topics_turns_free_text_into_canonical_ids(tmp_path: Path) -> None:
    """A phrase resolves to the vocabulary id, and an id resolves to itself."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)
    pool = Pool(pool_path)

    assert pool.resolve_topics("protein folding")[0] == "T3"
    assert pool.resolve_topics("T2") == ["T2"]
    assert pool.resolve_topics("   ") == []
    assert pool.resolve_topics("coral bleaching") == ["T2"]


def test_query_by_topic_finds_a_work_through_its_second_topic(tmp_path: Path) -> None:
    """A work is found by any of its topics, which one column could not do."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)
    import_works(
        pool_path,
        [
            _work(
                openalex_id="W1",
                topic="Gene Regulation",
                topic_id="T1",
                work_topics=[{"topic_id": "T1", "score": 0.9}, {"topic_id": "T3", "score": 0.6}],
            ),
            _work(
                openalex_id="W2",
                topic="Coral Reef Bleaching",
                topic_id="T2",
                work_topics=[{"topic_id": "T2", "score": 0.9}],
                doi="10.1000/y",
                pmcid="PMC2",
            ),
        ],
    )
    pool = Pool(pool_path)

    assert [row["openalex_id"] for row in pool.query(work_topic="protein folding")] == ["W1"]
    assert [row["openalex_id"] for row in pool.query(work_topic="coral bleaching")] == ["W2"]
    assert pool.query(work_topic="amber deposits") == []


def test_topic_query_answers_correctly_on_both_plans(tmp_path: Path) -> None:
    """A small topic fetches candidates, a large one scans ranked order: both agree."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)
    works: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    for index in range(3_200):
        works.append(
            _work(
                openalex_id=f"W{index}",
                doi=f"10.1000/{index}",
                pmcid=f"PMC{index}",
                topic="Gene Regulation",
                topic_id="T1",
                cited_by_count=index,
            )
        )
        links.append({"topic_id": "T1", "score": 1.0})
    import_works(
        pool_path, [dict(work, work_topics=[link]) for work, link in zip(works, links, strict=True)]
    )
    import_works(
        pool_path,
        [
            _work(
                openalex_id="WX",
                doi="10.1000/x",
                pmcid="PMCX",
                topic="Coral",
                topic_id="T2",
                work_topics=[{"topic_id": "T2", "score": 1.0}],
                cited_by_count=5,
            )
        ],
    )
    pool = Pool(pool_path)

    large = pool.query(work_topic="gene regulation", limit=5)
    small = pool.query(work_topic="coral reef", limit=5)

    assert [row["openalex_id"] for row in small] == ["WX"]
    assert len(large) == 5
    assert large[0]["cited_by_count"] == 3199


def test_reimport_replaces_the_topic_links_of_a_work(tmp_path: Path) -> None:
    """A work that lost a topic loses the link too, instead of keeping a stale one."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)
    three = dict(
        _work(openalex_id="W1", topic_id="T1"),
        work_topics=[
            {"topic_id": "T1", "score": 1.0},
            {"topic_id": "T2", "score": 0.5},
            {"topic_id": "T3", "score": 0.2},
        ],
    )
    import_works(pool_path, [three])
    one = dict(
        _work(openalex_id="W1", topic_id="T2"),
        work_topics=[{"topic_id": "T2", "score": 0.9}],
    )

    import_works(pool_path, [one])

    with Pool(pool_path).connect() as connection:
        links = connection.execute(
            "SELECT topic_id FROM work_topics WHERE work_id = ? ORDER BY topic_id", ("W1",)
        ).fetchall()
    assert [row[0] for row in links] == ["T2"]
    assert [row["openalex_id"] for row in Pool(pool_path).query(work_topic="gene regulation")] == []


def test_primary_topic_is_the_highest_score_one() -> None:
    """The primary topic does not depend on the order the snapshot lists them in."""
    from lise.pool_build import openalex_row

    work = {
        "id": "https://openalex.org/W9",
        "title": "A paper",
        "publication_year": 2024,
        "topics": [
            {
                "id": "https://openalex.org/T1",
                "display_name": "Small",
                "score": 0.2,
                "domain": {"display_name": "Life Sciences"},
                "field": {"display_name": "Biology"},
                "subfield": {"display_name": "Genetics"},
            },
            {
                "id": "https://openalex.org/T2",
                "display_name": "Main",
                "score": 0.9,
                "domain": {"display_name": "Life Sciences"},
                "field": {"display_name": "Biology"},
                "subfield": {"display_name": "Ecology"},
            },
        ],
    }

    row = openalex_row(work)

    assert row["topic_id"] == "T2"
    assert row["topic"] == "Main"
    assert row["subfield"] == "Ecology"
    assert [link["topic_id"] for link in row["work_topics"]] == ["T1", "T2"]


def test_overlapping_topics_are_counted_as_works_not_links(tmp_path: Path) -> None:
    """A work carrying two resolved topics must not push the query onto the slow plan."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)
    works = []
    for index in range(2_000):
        works.append(
            dict(
                _work(openalex_id=f"W{index}", doi=f"10.1/{index}", pmcid=f"PMC{index}"),
                work_topics=[{"topic_id": "T1", "score": 1.0}, {"topic_id": "T2", "score": 0.5}],
            )
        )
    import_works(pool_path, works)
    pool = Pool(pool_path)

    with pool.connect() as connection:
        clause, params = pool._topic_clause(connection, "gene regulation protein folding")

    # 4000 links but 2000 works: the small-plan branch is the right one.
    assert clause.startswith("w.openalex_id IN")
    assert params
    assert len(pool.query(work_topic="gene regulation protein folding", limit=10)) == 10


def test_resolve_topics_refuses_noise(tmp_path: Path) -> None:
    """Operator words, stopwords, bare numbers and long input resolve to nothing."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)
    pool = Pool(pool_path)

    for noise in (
        "' OR '1'='1",
        "OR",
        "AND NOT NEAR",
        "the of and",
        "2024",
        "*",
        "()",
        "кириллица",
        "😀😀",
        " ".join(["1"] * 5_000),
    ):
        assert pool.resolve_topics(noise) == [], noise


def test_resolve_topics_keeps_meaningful_words_around_stopwords(tmp_path: Path) -> None:
    """A stopword inside a real query is dropped, not allowed to steer the match."""
    pool_path = tmp_path / "pool.db"
    init_pool(pool_path)
    import_topics(_topics_json(tmp_path / "topics.json"), pool_path)

    assert Pool(pool_path).resolve_topics("coral OR bleaching") == ["T2"]
