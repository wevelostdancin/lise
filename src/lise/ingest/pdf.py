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
import ipaddress
import json
import re
import socket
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
    "FullTextParser",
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


def _unsafe_address(value: str) -> bool:
    """Whether a literal host/IP describes an address no parser may reach.

    inet_aton also covers hex, decimal and short numeric forms that urlsplit
    treats as a hostname but the OS resolves to a loopback or private address.
    """
    text = value.strip().strip("[]").rstrip(".")
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.inet_aton(text))
        except (OSError, ValueError):
            return False
    return (
        address.is_loopback
        or address.is_link_local
        or address.is_private
        or address.is_unspecified
        or address.is_multicast
    )


def _resolve_ips(host: str, port: int) -> tuple[str, ...]:
    """Resolve a hostname with the system resolver; tests inject a fake one."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise PdfImportError("endpoint could not be resolved") from None
    return tuple(str(info[4][0]) for info in infos)


def _validate_endpoint(url: str) -> tuple[str, int | None]:
    """Check scheme, credentials and every address a request could reach."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PdfImportError("endpoint must be an http(s) URL")
    if parts.username or parts.password:
        raise PdfImportError("endpoint must not carry credentials")
    try:
        port = parts.port
    except ValueError:
        raise PdfImportError("endpoint has an invalid port") from None
    host = parts.hostname.lower()
    if _unsafe_address(host):
        raise PdfImportError("endpoint address is not routable")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        default_port = 443 if parts.scheme == "https" else 80
        resolved = _resolve_ips(host, port or default_port)
        if not resolved or any(_unsafe_address(ip) for ip in resolved):
            raise PdfImportError("endpoint resolves to a non-routable address") from None
    return host, port


def _endpoint_url(endpoint: str, kind: str) -> str:
    _validate_endpoint(endpoint)
    return endpoint.strip().rstrip("/") + _SUFFIXES[kind]


class _SameHostRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-check each hop and refuse to leave the validated parser host."""

    max_redirections = 5

    def __init__(self, host: str) -> None:
        self._host = host

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        host, _port = _validate_endpoint(newurl)
        if host != self._host:
            raise PdfImportError("parser redirect to another host is refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_parser(kind: str) -> FullTextParser:
    """Resolve the lake adapter by name; the core has no static package import."""
    if kind not in _SUFFIXES:
        raise PdfImportError(f"unknown parser {kind!r}: expected grobid or docling")
    try:
        module = importlib.import_module("lise_lake.parsers")
        adapter = module.PdfExternalAdapter()
    except ImportError as exc:
        raise PdfImportError("PDF parsing needs the lise-lake workspace package") from exc
    parser: FullTextParser = (
        adapter.from_grobid_tei if kind == "grobid" else adapter.from_docling_json
    )
    return parser


def urllib_transport(request: PdfRequest, *, timeout: float = _TIMEOUT) -> bytes:
    """The real transport: validated redirects, a bounded body, no URL in reasons."""
    host, _port = _validate_endpoint(request.url)
    opener = urllib.request.build_opener(_SameHostRedirectHandler(host))
    try:
        with opener.open(
            urllib.request.Request(
                request.url,
                data=request.data,
                headers=dict(request.headers),
                method="POST",
            ),
            timeout=timeout,
        ) as response:
            body: bytes = response.read(MAX_PDF_BYTES + 1)
    except PdfImportError:
        raise
    except urllib.error.HTTPError as exc:
        raise PdfImportError(f"parser returned HTTP {exc.code}") from None
    except Exception:
        # InvalidURL and URLError echo the whole URL, query string and all.
        raise PdfImportError("parser request failed") from None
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
