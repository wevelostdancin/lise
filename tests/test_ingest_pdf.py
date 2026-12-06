"""The researcher-owned PDF door: transport seam, parser, licence and artifacts."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import InMemoryArtifactStore
from lise.cli import main
from lise.ingest.pdf import MAX_PDF_BYTES, PdfRequest, import_pdf, parse_pdf
from lise.service import paper_text
from lise_lake.parsers import PdfExternalAdapter

TEI = (
    b"<TEI><text><body><div>"
    b"<p>A measured effect was observed in the treated group.</p>"
    b"<p>The control group did not change.</p>"
    b"</div></body></text></TEI>"
)
DOCLING = json.dumps(
    {
        "status": "success",
        "document": {
            "json_content": {
                "texts": [
                    {"text": "A measured effect was observed in the treated group."},
                    {"text": "The control group did not change."},
                ]
            }
        },
    }
).encode()
PDF = b"%PDF-1.7\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n"
ENDPOINT = "http://127.0.0.1:8070"


def _transport(body: bytes = TEI) -> tuple[Any, list[PdfRequest]]:
    seen: list[PdfRequest] = []

    def send(request: PdfRequest) -> bytes:
        seen.append(request)
        return body

    return send, seen


def _import(tmp_path: Path, **overrides: Any) -> Any:
    from lise.kernel import SqliteKernel

    store = SqliteKernel(overrides.pop("db", tmp_path / "refusal.db"))
    options: dict[str, Any] = {
        "pdf": PDF,
        "filename": "paper.pdf",
        "session_id": "s1",
        "license": "CC BY 4.0",
        "parser": "grobid",
        "endpoint": ENDPOINT,
        "parser_fn": PdfExternalAdapter().from_grobid_tei,
        "transport": _transport(TEI)[0],
        "title": "Own Paper",
        "authors": ("Doe J",),
        "year": 2024,
    }
    options.update(overrides)
    from lise.artifacts import InMemoryArtifactStore as Store

    result = import_pdf(store, Store(), **options)
    store.close()
    return result


def test_grobid_request_uses_multipart_input_field_and_tei_adapter() -> None:
    send, seen = _transport(TEI)
    parsed = parse_pdf(
        PDF,
        parser="grobid",
        endpoint=ENDPOINT,
        filename="paper.pdf",
        transport=send,
        parser_fn=PdfExternalAdapter().from_grobid_tei,
    )

    assert seen[0].url == ENDPOINT + "/api/processFulltextDocument"
    assert b'name="input"; filename="paper.pdf"' in seen[0].data
    assert PDF in seen[0].data
    assert "measured effect" in parsed.text
    assert parsed.offset_map["normalizer"] == "lise.external/1"


def test_docling_request_uses_base64_source_and_json_adapter() -> None:
    send, seen = _transport(DOCLING)
    parsed = parse_pdf(
        PDF,
        parser="docling",
        endpoint=ENDPOINT,
        filename="paper.pdf",
        transport=send,
        parser_fn=PdfExternalAdapter().from_docling_json,
    )

    request = seen[0]
    assert request.url == ENDPOINT + "/v1/convert/source"
    payload = json.loads(request.data)
    assert payload["file_sources"][0]["base64_string"] == base64.b64encode(PDF).decode()
    assert "control group" in parsed.text


def test_missing_license_refuses_before_the_parser_is_called(tmp_path: Path) -> None:
    def forbidden(_request: PdfRequest) -> bytes:
        raise AssertionError("no request may be sent for a refused licence")

    item = _import(tmp_path, license="", transport=forbidden)

    assert item.ok is False
    assert item.paper_id is None
    assert "license" in (item.problem or "").lower()


def test_non_open_license_refuses_before_a_paper_is_created(tmp_path: Path) -> None:
    def forbidden(_request: PdfRequest) -> bytes:
        raise AssertionError("no request may be sent for a refused licence")

    item = _import(tmp_path, license="CC BY-NC 4.0", transport=forbidden)

    assert item.ok is False
    assert "non-commercial" in (item.problem or "")


def test_empty_parse_is_refused_without_a_paper(tmp_path: Path) -> None:
    item = _import(tmp_path, transport=_transport(b"<TEI><text><body></body></text></TEI>")[0])

    assert item.ok is False
    assert "no text" in (item.problem or "").lower()
    assert item.paper_id is None


def test_valid_parse_attaches_text_and_offset_map(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    db = tmp_path / "corpus.db"
    artifacts = InMemoryArtifactStore()
    with SqliteKernel(db) as store:
        item = import_pdf(
            store,
            artifacts,
            pdf=PDF,
            filename="paper.pdf",
            session_id="s1",
            license="CC BY 4.0",
            parser="grobid",
            endpoint=ENDPOINT,
            parser_fn=PdfExternalAdapter().from_grobid_tei,
            transport=_transport(TEI)[0],
            title="Own Paper",
            authors=("Doe J",),
            year=2024,
            run_id="run-1",
        )
        papers = SqliteCorpusStore(store).by_session("s1")
        assert item.ok is True and item.paper_id is not None
        assert item.full_text is True
        assert len(papers) == 1
        assert papers[0].payload["artifact_map_sha256"]
        assert "measured effect" in (paper_text(store, papers[0], artifact_store=artifacts) or "")


def test_default_parser_resolves_the_lake_adapter() -> None:
    from lise.ingest.pdf import default_parser

    parsed = default_parser("grobid")(TEI)
    assert "control group" in parsed.text


def test_urllib_transport_reports_status_without_echoing_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error

    import lise.ingest.pdf as pdf_module

    def fail(_request: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError("http://parser.invalid/x", 503, "nope", {}, None)

    monkeypatch.setattr(pdf_module.urllib.request, "urlopen", fail)
    with pytest.raises(ValueError, match="HTTP 503") as excinfo:
        pdf_module.urllib_transport(PdfRequest(ENDPOINT, b"data", {}))
    assert "parser.invalid" not in str(excinfo.value)


def test_pdf_size_limit_is_fifty_mib() -> None:
    assert MAX_PDF_BYTES == 50 * 1024 * 1024


def test_cli_ingest_pdf_writes_a_paper_and_prints_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import lise.ingest.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "urllib_transport", _transport(TEI)[0])
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(PDF)
    db = tmp_path / "corpus.db"

    code = main(
        [
            "ingest-pdf",
            "--db",
            str(db),
            "--artifacts",
            str(tmp_path / "artifacts"),
            "--session",
            "s1",
            "--file",
            str(pdf_path),
            "--parser",
            "grobid",
            "--endpoint",
            ENDPOINT,
            "--title",
            "Own Paper",
            "--author",
            "Doe J",
            "--year",
            "2024",
            "--license",
            "CC BY 4.0",
            "--json",
        ]
    )

    out = capsys.readouterr()
    assert code == 0, out.err
    report = json.loads(out.out)
    assert report["ok"] is True
    assert report["full_text"] is True
    assert report["paper_id"]


def test_cli_broken_parse_is_a_refusal_with_a_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import lise.ingest.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "urllib_transport", _transport(b"<not-tei")[0])
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(PDF)

    code = main(
        [
            "ingest-pdf",
            "--db",
            str(tmp_path / "corpus.db"),
            "--session",
            "s1",
            "--file",
            str(pdf_path),
            "--parser",
            "grobid",
            "--endpoint",
            ENDPOINT,
            "--license",
            "CC BY 4.0",
            "--json",
        ]
    )

    out = capsys.readouterr()
    assert code == 1
    report = json.loads(out.out)
    assert report["ok"] is False
    assert "parse failed" in report["problem"]


def test_cli_refuses_a_missing_license(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(PDF)

    with pytest.raises(SystemExit) as excinfo:
        main(
            [
                "ingest-pdf",
                "--db",
                str(tmp_path / "corpus.db"),
                "--session",
                "s1",
                "--file",
                str(pdf_path),
                "--parser",
                "grobid",
                "--endpoint",
                ENDPOINT,
            ]
        )

    assert excinfo.value.code == 2
    assert "--license" in capsys.readouterr().err
