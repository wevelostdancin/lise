"""Import API: multipart doors, loopback guard and honest refusal statuses."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lise.ingest.pdf import PdfRequest
from lise_web.app import create_app
from lise_web.services import WebServices

TEI = (
    b"<TEI><text><body><div>"
    b"<p>A measured effect was observed in the treated group.</p>"
    b"</div></body></text></TEI>"
)
PDF = b"%PDF-1.7\n1 0 obj<</Type/Catalog>>endobj\n%%EOF\n"
BIB = """@article{doe2024,
  title = {A Measured Effect}, author = {Doe, Jane},
  year = {2024}, doi = {10.1000/alpha}, journal = {Journal of Examples}
}
@article{local2022,
  title = {The Local Paper}, author = {Lee, Kim},
  year = {2022}, doi = {10.1000/gamma}, journal = {Local Journal}
}
"""
# A routable literal: validation never needs DNS and the transport is injected.
ENDPOINT = "http://93.184.216.34:8070"
FORM = {
    "license": "CC BY 4.0",
    "parser": "grobid",
    "endpoint": ENDPOINT,
    "session": "s1",
    "author": "Doe J",
}


def _transport(body: bytes = TEI) -> Any:
    def send(_request: PdfRequest) -> bytes:
        return body

    return send


@pytest.fixture
def local_client(services: WebServices) -> Any:
    patched = replace(services, pdf_transport=_transport())
    with TestClient(create_app(patched), client=("127.0.0.1", 1234)) as client:
        yield client


def test_pdf_upload_returns_a_per_file_report(services: WebServices, local_client: Any) -> None:
    from lise_lake.parsers import PdfExternalAdapter

    patched = replace(
        services, pdf_transport=_transport(), pdf_parser=PdfExternalAdapter().from_grobid_tei
    )
    with TestClient(create_app(patched), client=("127.0.0.1", 1234)) as client:
        response = client.post(
            "/api/import/pdf",
            files={"files": ("paper.pdf", PDF, "application/pdf")},
            data=FORM,
        )

    assert response.status_code == 200, response.text
    item = response.json()["files"][0]
    assert set(item) == {"ok", "paper_id", "full_text", "problem"}
    assert item["ok"] is True and item["full_text"] is True
    assert item["problem"] is None
    assert patched.store.corpus().get(item["paper_id"]) is not None


def test_import_is_loopback_only(services: WebServices) -> None:
    with TestClient(create_app(services)) as client:
        response = client.post(
            "/api/import/pdf",
            files={"files": ("paper.pdf", PDF, "application/pdf")},
            data=FORM,
        )
    assert response.status_code == 403


def test_missing_license_is_a_422(local_client: Any) -> None:
    form = dict(FORM)
    del form["license"]
    response = local_client.post(
        "/api/import/pdf", files={"files": ("paper.pdf", PDF, "application/pdf")}, data=form
    )
    assert response.status_code == 422
    assert response.json()["files"][0]["ok"] is False


def test_non_open_license_is_a_422(local_client: Any) -> None:
    response = local_client.post(
        "/api/import/pdf",
        files={"files": ("paper.pdf", PDF, "application/pdf")},
        data=dict(FORM, license="CC BY-NC 4.0"),
    )
    assert response.status_code == 422
    assert "non-commercial" in response.json()["files"][0]["problem"]


def test_broken_parse_is_a_422_not_a_500(services: WebServices) -> None:
    patched = replace(services, pdf_transport=_transport(b"<not-tei"))
    with TestClient(create_app(patched), client=("127.0.0.1", 1234)) as client:
        response = client.post(
            "/api/import/pdf", files={"files": ("paper.pdf", PDF, "application/pdf")}, data=FORM
        )
    assert response.status_code == 422
    assert response.json()["files"][0]["ok"] is False


def test_oversize_upload_is_a_413(services: WebServices, monkeypatch: pytest.MonkeyPatch) -> None:
    import lise_web.app as web_app

    monkeypatch.setattr(web_app, "MAX_IMPORT_BYTES", 64)
    patched = replace(services, pdf_transport=_transport())
    with TestClient(create_app(patched), client=("127.0.0.1", 1234)) as client:
        response = client.post(
            "/api/import/pdf",
            files={"files": ("big.pdf", b"x" * 128, "application/pdf")},
            data=FORM,
        )
    assert response.status_code == 413
    assert "limit" in response.json()["files"][0]["problem"]


class _FakeRequest:
    def __init__(self, chunks: list[bytes], length: int | None = None) -> None:
        self.headers = {"content-type": "multipart/form-data; boundary=x"}
        if length is not None:
            self.headers["content-length"] = str(length)
        self._chunks = chunks
        self.consumed = 0

    async def stream(self) -> Any:
        for chunk in self._chunks:
            self.consumed += 1
            yield chunk


def test_content_length_over_limit_is_refused_without_reading_the_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lise_web.app as web_app

    monkeypatch.setattr(web_app, "MAX_IMPORT_BYTES", 64)
    request = _FakeRequest([b"x"], length=10 * 1024 * 1024)

    with pytest.raises(ValueError, match="limit"):
        asyncio.run(web_app._import_parts(request))
    assert request.consumed == 0


def test_streamed_body_stops_at_the_limit_without_buffering_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import lise_web.app as web_app

    monkeypatch.setattr(web_app, "MAX_IMPORT_BYTES", 64)
    request = _FakeRequest([b"x" * (4 * 1024 * 1024)] * 4)

    with pytest.raises(ValueError, match="limit"):
        asyncio.run(web_app._import_parts(request))
    assert request.consumed == 2


def test_bibtex_upload_matches_the_uploaded_pdf(local_client: Any) -> None:
    response = local_client.post(
        "/api/import/bibtex",
        files=[
            ("files", ("library.bib", BIB, "text/plain")),
            ("files", ("local2022.pdf", PDF, "application/pdf")),
        ],
        data=FORM,
    )

    assert response.status_code == 200, response.text
    items = response.json()["files"]
    assert [item["key"] for item in items] == ["doe2024", "local2022"]
    assert items[1]["full_text"] is True
    assert items[0]["full_text"] is False
    assert "PDF" in items[0]["problem"]


def test_bibtex_without_a_bib_file_is_a_422(local_client: Any) -> None:
    response = local_client.post(
        "/api/import/bibtex",
        files={"files": ("paper.pdf", PDF, "application/pdf")},
        data=FORM,
    )
    assert response.status_code == 422


def test_transport_failure_is_reported_not_a_500(services: WebServices) -> None:
    def broken(_request: PdfRequest) -> bytes:
        raise OSError("parser offline")

    patched = replace(services, pdf_transport=broken)
    with TestClient(create_app(patched), client=("127.0.0.1", 1234)) as client:
        response = client.post(
            "/api/import/pdf", files={"files": ("paper.pdf", PDF, "application/pdf")}, data=FORM
        )
    assert response.status_code == 422
    assert "offline" in response.json()["files"][0]["problem"]
