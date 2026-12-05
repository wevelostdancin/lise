"""Streaming snapshot loaders: local files in, the same lake rows out."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lise.models import ValidationError
from lise_lake.ingest_snapshots import (
    ingest_arxiv,
    ingest_openalex,
    ingest_pmc_inventory,
    ingest_pubmed_xml,
    ingest_vectors,
)
from lise_lake.store import LakeStore


def _openalex_line(work_id: str, **extra: object) -> str:
    row: dict[str, object] = {
        "id": f"https://openalex.org/{work_id}",
        "title": f"Title of {work_id}",
        "publication_year": 2020,
        "publication_date": "2020-03-01",
        "cited_by_count": 7,
        "open_access": {"is_oa": True, "oa_url": f"https://example.org/{work_id}.pdf"},
        "primary_location": {"license": "cc-by"},
        "is_retracted": False,
        "abstract_inverted_index": {"ketogenic": [0], "diet": [1], "works": [2]},
        "referenced_works": [],
    }
    row.update(extra)
    return json.dumps(row)


def test_openalex_loads_works_and_references(tmp_path: Path, lake: LakeStore) -> None:
    path = tmp_path / "works.jsonl"
    path.write_text(
        "\n".join(
            [
                _openalex_line(
                    "W1",
                    referenced_works=["https://openalex.org/W2"],
                    ids={"doi": "https://doi.org/10.1000/a", "pmid": "123"},
                ),
                _openalex_line("W2"),
                _openalex_line("W3"),
            ]
        )
    )
    report = ingest_openalex(path, lake)
    assert report.works == 3
    assert report.citations == 1
    assert lake.counts()["works"] == 3
    row = lake.get_many(["W1"])["W1"]
    assert row["title"] == "Title of W1"
    assert row["abstract"] == "ketogenic diet works"
    assert row["doi"] == "10.1000/a"
    assert row["pmid"] == "123"
    assert row["is_oa"] == 1
    assert row["license"] == "cc-by"
    assert row["oa_body_uri"] == "https://example.org/W1.pdf"
    assert lake.ancestors_of(["W1"]) == [("W2", 1)]


def test_openalex_counts_unknown_references(tmp_path: Path, lake: LakeStore) -> None:
    path = tmp_path / "works.jsonl"
    path.write_text(_openalex_line("W1", referenced_works=["https://openalex.org/W9"]))
    report = ingest_openalex(path, lake)
    assert report.works == 1
    assert report.citations == 0
    assert report.unknown_references == 1


def test_pubmed_xml_merges_into_the_openalex_work(tmp_path: Path, lake: LakeStore) -> None:
    openalex = tmp_path / "works.jsonl"
    openalex.write_text(_openalex_line("W10", ids={"pmid": "555"}))
    ingest_openalex(openalex, lake)
    xml = tmp_path / "pubmed.xml"
    xml.write_text(
        "<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>555</PMID><Article>"
        "<ArticleTitle>A pubmed title</ArticleTitle>"
        "<Abstract><AbstractText>An abstract from pubmed.</AbstractText></Abstract>"
        "<Journal><JournalIssue><PubDate><Year>2021</Year></PubDate></JournalIssue></Journal>"
        "</Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"
    )
    report = ingest_pubmed_xml(xml, lake)
    assert report.works == 1
    assert lake.counts()["works"] == 1
    row = lake.get_many(["W10"])["W10"]
    assert row["title"] == "A pubmed title"
    assert row["abstract"] == "An abstract from pubmed."
    assert row["year"] == 2021


def test_pmc_inventory_marks_open_access(tmp_path: Path, lake: LakeStore) -> None:
    lake.upsert_works([{"work_id": "W1", "pmcid": "PMC1", "title": "A", "abstract": ""}])
    inventory = tmp_path / "inventory.csv"
    inventory.write_text(
        "Accession ID,PMID,License,OA File Location\nPMC1,123,CC BY 4.0,oa_comm/xml/all/PMC1.xml\n"
    )
    report = ingest_pmc_inventory(inventory, lake)
    assert report.works == 1
    row = lake.get_many(["W1"])["W1"]
    assert row["is_oa"] == 1
    assert row["license"] == "CC BY 4.0"
    assert row["oa_body_uri"].endswith("PMC1.xml")


def test_arxiv_metadata_and_vectors(tmp_path: Path, lake: LakeStore) -> None:
    meta = tmp_path / "arxiv.jsonl"
    meta.write_text(
        json.dumps(
            {
                "id": "2401.00001",
                "title": "A preprint",
                "abstract": "Preprint abstract.",
                "published": "2024-01-02",
                "license": "cc-by",
            }
        )
    )
    assert ingest_arxiv(meta, lake).works == 1
    row = lake.get_many(["arxiv:2401.00001"])["arxiv:2401.00001"]
    assert row["arxiv_id"] == "2401.00001"
    assert row["published_day"] == "2024-01-02"
    vectors = tmp_path / "vectors.jsonl"
    vectors.write_text(
        "\n".join(
            [
                json.dumps({"work_id": "arxiv:2401.00001", "vector": [1.0, -1.0, 0.5]}),
                json.dumps({"work_id": "arxiv:2401.00001", "vector": [1.0, 1.0, -0.5]}),
            ]
        )
    )
    report = ingest_vectors(vectors, lake)
    assert report.vectors == 2
    assert lake.counts()["vectors"] == 1
    assert lake.vectors()["arxiv:2401.00001"].dims == 3


def test_reingest_is_idempotent(tmp_path: Path, lake: LakeStore) -> None:
    path = tmp_path / "works.jsonl"
    path.write_text(_openalex_line("W1"))
    ingest_openalex(path, lake)
    ingest_openalex(path, lake)
    assert lake.counts()["works"] == 1


def test_pubmed_keeps_nested_markup_text(tmp_path: Path, lake: LakeStore) -> None:
    xml = tmp_path / "nested.xml"
    xml.write_text(
        "<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>777</PMID><Article>"
        "<ArticleTitle>The <i>ketogenic</i> diet</ArticleTitle>"
        "<Abstract><AbstractText>Result <b>was</b> positive.</AbstractText></Abstract>"
        "<Journal><JournalIssue><PubDate><MedlineDate>2019 Jan-Feb</MedlineDate>"
        "</PubDate></JournalIssue></Journal></Article></MedlineCitation></PubmedArticle>"
        "</PubmedArticleSet>"
    )
    ingest_pubmed_xml(xml, lake)
    row = lake.get_many(["pmid:777"])["pmid:777"]
    assert row["title"] == "The ketogenic diet"
    assert row["abstract"] == "Result was positive."
    assert row["year"] == 2019


def test_openalex_id_merges_into_a_pubmed_work_and_keeps_its_references(
    tmp_path: Path, lake: LakeStore
) -> None:
    xml = tmp_path / "pubmed.xml"
    xml.write_text(
        "<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>555</PMID><Article>"
        "<ArticleTitle>Seed</ArticleTitle>"
        '<ELocationID EIdType="doi">10.1000/seed</ELocationID>'
        "</Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"
    )
    ingest_pubmed_xml(xml, lake)
    assert lake.counts()["works"] == 1
    works = tmp_path / "works.jsonl"
    works.write_text(
        "\n".join(
            [
                _openalex_line(
                    "W555",
                    ids={"pmid": "555", "doi": "https://doi.org/10.1000/seed"},
                ),
                _openalex_line("W9", referenced_works=["https://openalex.org/W555"]),
            ]
        )
    )
    report = ingest_openalex(works, lake)
    assert lake.counts()["works"] == 2
    assert report.citations == 1
    assert report.unknown_references == 0
    assert lake.ancestors_of(["W9"]) == [("pmid:555", 1)]


def test_vector_strings_are_refused(tmp_path: Path, lake: LakeStore) -> None:
    lake.upsert_works([{"work_id": "W1", "title": "A", "abstract": ""}])
    vectors = tmp_path / "vectors.jsonl"
    vectors.write_text(json.dumps({"work_id": "W1", "vector": "123"}))
    with pytest.raises(ValidationError, match="vector"):
        ingest_vectors(vectors, lake)


def test_a_duplicate_doi_inside_one_snapshot_is_one_work(tmp_path: Path, lake: LakeStore) -> None:
    works = tmp_path / "works.jsonl"
    works.write_text(
        "\n".join(
            [
                _openalex_line("W1", ids={"doi": "https://doi.org/10.1000/dup"}),
                _openalex_line("W2", ids={"doi": "https://doi.org/10.1000/dup"}),
                _openalex_line("W3", referenced_works=["https://openalex.org/W2"]),
            ]
        )
    )
    report = ingest_openalex(works, lake)
    assert report.works == 3
    assert lake.counts()["works"] == 2
    assert report.citations == 1
    assert report.unknown_references == 0


def test_arxiv_rows_merge_into_a_doi_work(tmp_path: Path, lake: LakeStore) -> None:
    works = tmp_path / "works.jsonl"
    works.write_text(_openalex_line("W1", ids={"doi": "https://doi.org/10.1000/pre"}))
    ingest_openalex(works, lake)
    meta = tmp_path / "arxiv.jsonl"
    meta.write_text(
        json.dumps(
            {
                "id": "2402.00002",
                "doi": "10.1000/pre",
                "title": "Preprint version",
                "abstract": "Same paper.",
                "published": "2024-02-02",
            }
        )
    )
    ingest_arxiv(meta, lake)
    assert lake.counts()["works"] == 1
    row = lake.get_many(["W1"])["W1"]
    assert row["arxiv_id"] == "2402.00002"
