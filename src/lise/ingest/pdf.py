"""A door for the researcher's own PDFs, with the parser kept behind a seam.

The only network call is the parser endpoint: this module never fetches from the
open web. GROBID receives a multipart 'input' field and answers TEI; Docling
receives a base64 'file_sources' entry and answers JSON. Both answers go
through the existing PdfExternalAdapter from the lake package, resolved at
runtime so the stdlib core keeps its static import boundary intact.

A licence is required. It is checked before any request leaves the process, and
an empty or broken parse is a refusal: no paper is ever created without text.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from lise.artifacts import ArtifactStore
from lise.ingest.license import LicensePolicy
from lise.ingest.pipeline import FullTextParser, ParsedFullText
from lise.kernel import LiseStore
from lise.models import Lineage, Paper, ValidationError
from lise.service import attach_paper

__all__ = [
    "MAX_PDF_BYTES",
    "PdfImportItem",
    "PdfRequest",
    "PdfTransport",
    "default_parser",
    "import_pdf",
    "parse_pdf",
    "urllib_transport",
]

#: One uploaded PDF, and one parser answer, are capped at the web door's limit.
MAX_PDF_BYTES = 50 * 1024 * 1024
_TIMEOUT = 120.0
_SUFFIXES = {
    "grobid": "/api/processFulltextDocument",
    "docling": "/v1/convert/source",
}
_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


class PdfImportError(ValueError):
    """A refusal with a reason safe to show the researcher."""


@dataclass(frozen=True)
class PdfRequest:
    """One POST as the injected transport sees it (no secrets in this object)."""

    url: str
    data: bytes
    headers: dict[str, str]


PdfTransport = Any  # Callable[[PdfRequest], bytes], kept loose for injectable fakes


@dataclass(frozen=True)
class PdfImportItem:
    """The per-file report shared by the CLI and the HTTP API."""

    ok: bool
    paper_id: str | None = None
    full_text: bool = False
    problem: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "paper_id": self.paper_id,
            "full_text": self.full_text,
            "problem": self.problem,
        }


def _safe_filename(filename: str) -> str:
    return (
        _FILENAME.sub("_", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])[:120].strip("._")
        or "paper.pdf"
    )


def _endpoint_url(endpoint: str, kind: str) -> str:
    parts = urlsplit(endpoint.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PdfImportError("endpoint must be an http(s) URL")
    if parts.username or parts.password:
        raise PdfImportError("endpoint must not carry credentials")
    return endpoint.strip().rstrip("/") + _SUFFIXES[kind]


def default_parser(kind: str) -> FullTextParser:
    """Resolve the lake adapter by name; the core has no static package import."""
    if kind not in _SUFFIXES:
        raise PdfImportError(f"unknown parser {kind!r}: expected grobid or docling")
    try:
        module = importlib.import_module("lise_lake.parsers")
        adapter = module.PdfExternalAdapter()
    except ImportError as exc:
        raise PdfImportError("PDF parsing needs the lise-lake workspace package") from exc
    return adapter.from_grobid_tei if kind == "grobid" else adapter.from_docling_json


def urllib_transport(request: PdfRequest, *, timeout: float = _TIMEOUT) -> bytes:
    """The real transport: stdlib urllib, a bounded body, no URL in any reason."""
    try:
        # B310: _endpoint_url admits only http(s) and rejects userinfo; the
        # parser endpoint is supplied by the local caller (CLI or loopback API).
        with urllib.request.urlopen(  # nosec B310
            urllib.request.Request(
                request.url,
                data=request.data,
                headers=dict(request.headers),
                method="POST",
            ),
            timeout=timeout,
        ) as response:
            body = response.read(MAX_PDF_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise PdfImportError(f"parser returned HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise PdfImportError(f"parser request failed: {exc}") from None
    if len(body) > MAX_PDF_BYTES:
        raise PdfImportError("parser response exceeds the 50 MiB limit")
    return body


def _docling_source(raw: bytes) -> bytes:
    """Unwrap a Docling answer to the JSON document the adapter understands."""
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PdfImportError(f"docling response is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PdfImportError("docling response is not a JSON object")
    status = data.get("status")
    if status is not None and status not in ("success", "partial_success"):
        raise PdfImportError(f"docling conversion status is {status!r}")
    document = data.get("document")
    content = document.get("json_content") if isinstance(document, dict) else None
    if not isinstance(content, (dict, list)):
        raise PdfImportError("docling response has no document.json_content")
    return json.dumps(content, ensure_ascii=False).encode("utf-8")


def parse_pdf(
    pdf: bytes,
    *,
    parser: str,
    endpoint: str,
    parser_fn: FullTextParser | None = None,
    transport: PdfTransport | None = None,
    filename: str = "paper.pdf",
) -> ParsedFullText:
    """Send one PDF to the parser and return its ParsedFullText or a refusal."""
    if parser not in _SUFFIXES:
        raise PdfImportError(f"unknown parser {parser!r}: expected grobid or docling")
    if not isinstance(pdf, (bytes, bytearray)) or not pdf:
        raise PdfImportError("PDF file is empty")
    if len(pdf) > MAX_PDF_BYTES:
        raise PdfImportError("PDF exceeds the 50 MiB limit")
    url = _endpoint_url(endpoint, parser)
    name = _safe_filename(filename)
    if parser == "grobid":
        boundary = "----lisePdf" + hashlib.sha256(pdf).hexdigest()[:24]
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="input"; filename="{name}"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        data = head + bytes(pdf) + f"\r\n--{boundary}--\r\n".encode()
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/xml, text/xml",
        }
    else:
        payload = {
            "file_sources": [
                {"base64_string": base64.b64encode(bytes(pdf)).decode("ascii"), "filename": name}
            ],
            "options": {"to_formats": ["json"]},
        }
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
    request = PdfRequest(url, data, headers)
    send = transport or urllib_transport
    try:
        raw = send(request)
    except PdfImportError:
        raise
    except Exception as exc:
        raise PdfImportError(f"parser request failed: {exc}") from None
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise PdfImportError("parser returned an empty response")
    source = bytes(raw) if parser == "grobid" else _docling_source(bytes(raw))
    convert = parser_fn or default_parser(parser)
    try:
        parsed = convert(source)
    except Exception as exc:
        # ParseError is a SyntaxError, not a ValueError: every parser failure
        # must become a refusal with a reason, never a traceback.
        raise PdfImportError(f"parse failed: {type(exc).__name__}: {exc}") from None
    if not isinstance(parsed, ParsedFullText) or not parsed.text.strip():
        raise PdfImportError("parser returned no text")
    return parsed


def _year_of(parsed: ParsedFullText, fallback: datetime) -> int:
    match = re.match(r"(\d{4})", parsed.published_at or "")
    if match and 1500 <= int(match.group(1)) <= 2100:
        return int(match.group(1))
    # A Paper always needs a year; the import year is the honest fallback when
    # neither the caller nor the parser knows the publication year.
    return fallback.year


def import_pdf(
    store: LiseStore,
    artifacts: ArtifactStore,
    *,
    pdf: bytes,
    filename: str,
    session_id: str,
    license: str,
    parser: str,
    endpoint: str,
    parser_fn: FullTextParser | None = None,
    transport: PdfTransport | None = None,
    title: str = "",
    authors: tuple[str, ...] = (),
    year: int | None = None,
    topic_id: str | None = None,
    run_id: str | None = None,
    doi: str | None = None,
    local_id: str | None = None,
    now: datetime | None = None,
) -> PdfImportItem:
    """Admit one PDF: licence first, then parse, then attach text and its map."""
    allowed_use, rejection = LicensePolicy().decide(license)
    if rejection is not None:
        return PdfImportItem(ok=False, problem=rejection)
    try:
        parsed = parse_pdf(
            pdf,
            parser=parser,
            endpoint=endpoint,
            parser_fn=parser_fn,
            transport=transport,
            filename=filename,
        )
    except PdfImportError as exc:
        return PdfImportItem(ok=False, problem=str(exc))
    moment = now or datetime.now(UTC)
    clean_doi = (doi or "").strip() or None
    identity = local_id or (
        None if clean_doi else "pdf-" + hashlib.sha256(bytes(pdf)).hexdigest()[:16]
    )
    paper = Paper(
        title=(title or parsed.title or _safe_filename(filename)).strip(),
        authors=tuple(name.strip() for name in authors if name.strip()) or parsed.authors,
        year=year if year is not None else _year_of(parsed, moment),
        doi=clean_doi,
        local_id=identity,
        source="local_file",
        retrieved_at=moment.isoformat(),
        published_at=parsed.published_at,
        license=license,
        allowed_use=allowed_use,
    )
    try:
        paper_id = attach_paper(
            store,
            paper,
            session_id=session_id,
            topic_id=topic_id,
            audit=f"imported PDF {_safe_filename(filename)} via {parser}",
            artifact_store=artifacts,
            artifact_text=parsed.text,
            artifact_map=parsed.offset_map,
            lineage=Lineage(
                agent="researcher",
                tool=f"lise.ingest.pdf/{parser}",
                query=_safe_filename(filename),
                run_id=run_id or "",
            ),
            run_id=run_id,
        )
    except (ValidationError, ValueError, OSError) as exc:
        return PdfImportItem(ok=False, problem=f"attach refused: {exc}")
    return PdfImportItem(ok=True, paper_id=paper_id, full_text=True)
