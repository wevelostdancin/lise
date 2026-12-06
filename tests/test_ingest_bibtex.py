"""BibTeX import: three entries, one nearby PDF, no invented metadata."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_ingest_pdf import ENDPOINT, PDF, TEI, _transport  # test-local fixtures

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.ingest.bibtex import import_bibtex, parse_bibtex
from lise.service import paper_text
from lise_lake.parsers import PdfExternalAdapter

BIB = """% a exported library
@article{doe2024,
  title = {A Measured Effect},
  author = {Doe, Jane and Roe, John},
  year = {2024},
  doi = {10.1000/alpha},
  journal = {Journal of Examples}
}
@inproceedings{smith2023,
  title = {A Conference Note},
  author = {Smith, Ada},
  year = {2023},
  doi = {10.1000/beta},
  booktitle = {Proceedings of Examples}
}
@article{local2022,
  title = {The Local Paper},
  author = {Lee, Kim},
  year = {2022},
  doi = {10.1000/gamma},
  journal = {Local Journal}
}
@misc{ignored2021, title = {Ignored}, year = {2021}}
"""


def test_parse_bibtex_reads_three_supported_entries() -> None:
    entries = parse_bibtex(BIB)

    assert [entry.key for entry in entries] == ["doe2024", "smith2023", "local2022"]
    assert entries[0].title == "A Measured Effect"
    assert entries[0].authors == ("Jane Doe", "John Roe")
    assert entries[0].year == 2024
    assert entries[0].doi == "10.1000/alpha"
    assert entries[0].journal == "Journal of Examples"
    assert entries[1].kind == "inproceedings"


def test_import_bibtex_creates_papers_and_attaches_the_nearby_pdf(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    (tmp_path / "local2022.pdf").write_bytes(PDF)
    artifacts = InMemoryArtifactStore()
    with SqliteKernel(tmp_path / "corpus.db") as store:
        items = import_bibtex(
            store,
            artifacts,
            text=BIB,
            session_id="s1",
            pdf_dir=tmp_path,
            license="CC BY 4.0",
            parser="grobid",
            endpoint=ENDPOINT,
            transport=_transport(TEI)[0],
            parser_fn=PdfExternalAdapter().from_grobid_tei,
        )
        papers = SqliteCorpusStore(store).by_session("s1")

        assert len(items) == 3
        assert [item.key for item in items] == ["doe2024", "smith2023", "local2022"]
        assert all(item.ok for item in items)
        assert len(papers) == 3
        assert items[2].full_text is True
        assert items[2].pdf == "local2022.pdf"
        assert all(item.pdf is None for item in items[:2])
        assert all("PDF" in (item.problem or "") for item in items[:2])
        with_text = [paper for paper in papers if paper.payload.get("artifact_sha256")]
        assert len(with_text) == 1
        assert "measured effect" in (
            paper_text(store, with_text[0], artifact_store=artifacts) or ""
        )


def test_missing_pdf_never_fails_the_bib_entry(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    with SqliteKernel(tmp_path / "corpus.db") as store:
        items = import_bibtex(
            store,
            InMemoryArtifactStore(),
            text=BIB,
            session_id="s1",
            pdf_dir=tmp_path,
            license="CC BY 4.0",
            parser_fn=PdfExternalAdapter().from_grobid_tei,
        )

        assert all(item.ok for item in items)
        assert all(item.full_text is False for item in items)
        assert all("PDF" in (item.problem or "") for item in items)
        assert len(SqliteCorpusStore(store).by_session("s1")) == 3


def test_bibtex_entry_without_doi_and_pdf_is_a_reported_problem(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    bib = "@article{nodoisplay, title = {No Identity}, author = {Doe J}, year = {2020}}"
    with SqliteKernel(tmp_path / "corpus.db") as store:
        items = import_bibtex(store, InMemoryArtifactStore(), text=bib, session_id="s1")

        assert items[0].ok is False
        assert "DOI" in (items[0].problem or "")
        assert SqliteCorpusStore(store).by_session("s1") == []


METADATA_ONLY = (
    "@article{meta2024, title = {A Metadata Note}, author = {Doe, Jane}, "
    "year = {2024}, doi = {10.1000/delta}}"
)


def test_metadata_only_entry_with_non_commercial_license_is_refused(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    with SqliteKernel(tmp_path / "corpus.db") as store:
        items = import_bibtex(
            store,
            InMemoryArtifactStore(),
            text=METADATA_ONLY,
            session_id="s1",
            license="CC BY-NC 4.0",
        )
        assert items[0].ok is False
        assert "non-commercial" in (items[0].problem or "")
        assert SqliteCorpusStore(store).by_session("s1") == []


def test_metadata_only_entry_with_empty_license_is_refused(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    with SqliteKernel(tmp_path / "corpus.db") as store:
        items = import_bibtex(
            store,
            InMemoryArtifactStore(),
            text=METADATA_ONLY,
            session_id="s1",
            license="",
        )
        assert items[0].ok is False
        assert "license" in (items[0].problem or "").lower()
        assert SqliteCorpusStore(store).by_session("s1") == []


def test_metadata_only_entry_with_open_license_is_attached(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    with SqliteKernel(tmp_path / "corpus.db") as store:
        items = import_bibtex(
            store,
            InMemoryArtifactStore(),
            text=METADATA_ONLY,
            session_id="s1",
            license="CC BY 4.0",
        )
        papers = SqliteCorpusStore(store).by_session("s1")
        assert items[0].ok is True
        assert items[0].paper_id is not None
        assert len(papers) == 1
        assert papers[0].payload["allowed_use"] == "open"
        assert papers[0].payload["license"] == "CC BY 4.0"


def test_cli_ingest_bibtex_uses_the_same_pdf_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import lise.ingest.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "urllib_transport", _transport(TEI)[0])
    (tmp_path / "local2022.pdf").write_bytes(PDF)
    bib_path = tmp_path / "library.bib"
    bib_path.write_text(BIB, encoding="utf-8")

    code = main(
        [
            "ingest-bibtex",
            "--db",
            str(tmp_path / "corpus.db"),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--session",
            "s1",
            "--file",
            str(bib_path),
            "--pdf-dir",
            str(tmp_path),
            "--license",
            "CC BY 4.0",
            "--endpoint",
            ENDPOINT,
            "--json",
        ]
    )

    out = capsys.readouterr()
    assert code == 0, out.err
    report = json.loads(out.out)
    assert len(report) == 3
    assert report[2]["full_text"] is True
