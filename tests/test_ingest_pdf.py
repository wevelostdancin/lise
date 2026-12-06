"""The researcher-owned PDF door: transport seam, parser, licence and artifacts."""

from __future__ import annotations

import base64
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

from lise.artifacts import InMemoryArtifactStore, check_quote, normalize_text, sha256_of
from lise.cli import main
from lise.ingest.offsets import OffsetMap
from lise.ingest.pdf import PdfRequest, _endpoint_url, import_pdf, parse_pdf
from lise.models import Claim
from lise.service import attach_claim, paper_text
from lise_lake.parsers import PdfExternalAdapter, verify_offset_map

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
# A routable literal: validation never needs DNS and the transport is injected.
ENDPOINT = "http://93.184.216.34:8070"

_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex
_REAL_CREATE_CONNECTION = socket.create_connection


class _RedirectToOtherHost(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.send_response(302)
        self.send_header("Location", "http://other.example.test/evil")
        self.end_headers()

    def log_message(self, *_args: Any) -> None:
        pass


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

    class FailingOpener:
        def open(self, *_args: Any, **_kwargs: Any) -> Any:
            return fail(None)

    monkeypatch.setattr(
        pdf_module.urllib.request, "build_opener", lambda *_a, **_kw: FailingOpener()
    )
    with pytest.raises(ValueError, match="HTTP 503") as excinfo:
        pdf_module.urllib_transport(PdfRequest(ENDPOINT, b"data", {}))
    assert "parser.invalid" not in str(excinfo.value)


def test_pdf_over_the_patched_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import lise.ingest.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "MAX_PDF_BYTES", 64)
    with pytest.raises(ValueError, match="limit"):
        parse_pdf(
            b"x" * 128,
            parser="grobid",
            endpoint=ENDPOINT,
            transport=_transport(TEI)[0],
            parser_fn=PdfExternalAdapter().from_grobid_tei,
        )


def test_parser_response_over_the_patched_limit_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lise.ingest.pdf as pdf_module

    class BigResponse:
        def __enter__(self) -> BigResponse:
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def read(self, _limit: int) -> bytes:
            return b"x" * 128

    monkeypatch.setattr(pdf_module, "MAX_PDF_BYTES", 64)
    monkeypatch.setattr(
        pdf_module.urllib.request,
        "build_opener",
        lambda *_a, **_kw: type("Opener", (), {"open": lambda *_x, **_y: BigResponse()})(),
    )
    with pytest.raises(ValueError, match="limit"):
        pdf_module.urllib_transport(PdfRequest(ENDPOINT, b"data", {}))


NFD_QUOTE = "cafe\u0301"
NFC_QUOTE = "café"


def _nfd_tei() -> bytes:
    return (
        f"<TEI><text><body><div>"
        f"<p>{NFD_QUOTE} was measured in the treated group.</p>"
        f"</div></body></text></TEI>"
    ).encode()


def test_nfd_text_is_normalized_before_the_offset_map_is_built() -> None:
    tei = _nfd_tei()
    parsed = parse_pdf(
        PDF,
        parser="grobid",
        endpoint=ENDPOINT,
        transport=_transport(tei)[0],
        parser_fn=PdfExternalAdapter().from_grobid_tei,
    )

    stored = normalize_text(parsed.text)
    quote = NFC_QUOTE
    start = stored.index(quote)
    assert quote in stored and NFD_QUOTE not in stored
    assert check_quote(stored, (start, start + len(quote)), quote) is None
    offset_map = OffsetMap.from_json(json.dumps(parsed.offset_map))
    assert offset_map.chars == len(stored)
    assert offset_map.text_sha256 == sha256_of(stored)
    block = offset_map.block_at(start, start + len(quote))
    assert block is not None and block.locator == "p1"
    assert block.start == 0 and block.end == len(stored)
    assert block.start <= start and start + len(quote) <= block.end
    verify_offset_map(tei, parsed)


def test_nfd_quote_offsets_survive_pdf_import(tmp_path: Path) -> None:
    from lise.kernel import SqliteKernel
    from lise.store import SqliteCorpusStore

    artifacts = InMemoryArtifactStore()
    tei = _nfd_tei()
    with SqliteKernel(tmp_path / "corpus.db") as store:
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
            transport=_transport(tei)[0],
            title="Own Paper",
            authors=("Doe J",),
            year=2024,
        )
        paper = SqliteCorpusStore(store).by_session("s1")[0]
        text = paper_text(store, paper, artifact_store=artifacts)
        assert item.ok is True and text is not None
        start = text.index(NFC_QUOTE)
        claim_id = attach_claim(
            store,
            Claim(
                text="A café effect was measured",
                paper_id=item.paper_id or "",
                locator="p1",
                quote=NFC_QUOTE,
                quote_offsets=(start, start + len(NFC_QUOTE)),
            ),
            session_id="s1",
            artifact_store=artifacts,
        )
        assert claim_id


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1:8070",
        "http://10.0.0.5",
        "http://0x7f000001",
        "http://2130706433",
        "http://[::1]",
        "ftp://parser.example.org",
        "http://user:secret@parser.example.org",  # pragma: allowlist secret
    ],
)
def test_endpoint_url_refuses_unsafe_addresses(endpoint: str) -> None:
    with pytest.raises(ValueError, match="endpoint"):
        _endpoint_url(endpoint, "grobid")


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "169.254.169.254", "10.1.2.3", "0.0.0.0", "224.0.0.1", "::1", "fd00::1"],
)
def test_endpoint_refuses_a_hostname_resolving_to_a_private_address(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    import lise.ingest.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "_resolve_ips", lambda _host, _port: (address,), raising=False)
    with pytest.raises(ValueError, match="endpoint"):
        _endpoint_url("http://parser.example.org", "grobid")


def test_urllib_transport_refuses_a_cross_host_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    import lise.ingest.pdf as pdf_module

    # The socket guard normally forbids real connections; this one test needs a
    # loopback redirect server, restored for its own lifetime only.
    monkeypatch.setattr(socket.socket, "connect", _REAL_CONNECT)
    monkeypatch.setattr(socket.socket, "connect_ex", _REAL_CONNECT_EX)
    monkeypatch.setattr(socket, "create_connection", _REAL_CREATE_CONNECTION)
    monkeypatch.setattr(
        pdf_module, "_resolve_ips", lambda _host, _port: ("93.184.216.34",), raising=False
    )

    def local_only(host: str, port: int, *_args: Any, **_kwargs: Any) -> Any:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(socket, "getaddrinfo", local_only)
    server = HTTPServer(("127.0.0.1", 0), _RedirectToOtherHost)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        request = PdfRequest(f"http://93.184.216.34:{port}/upload", b"data", {})
        with pytest.raises(ValueError, match="redirect"):
            pdf_module.urllib_transport(request, timeout=5.0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_urllib_transport_error_never_echoes_the_endpoint_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lise.ingest.pdf as pdf_module

    def fail(_request: Any, **_kwargs: Any) -> Any:
        raise ValueError("unknown url type: http://parser.invalid/x?api_key=TOPSECRET")

    class FailingOpener:
        def open(self, *_args: Any, **_kwargs: Any) -> Any:
            return fail(None)

    monkeypatch.setattr(
        pdf_module.urllib.request, "build_opener", lambda *_a, **_kw: FailingOpener()
    )
    with pytest.raises(ValueError) as excinfo:
        pdf_module.urllib_transport(
            PdfRequest("http://93.184.216.34/x?api_key=TOPSECRET", b"data", {})
        )
    assert "parser.invalid" not in str(excinfo.value)
    assert "TOPSECRET" not in str(excinfo.value)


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
