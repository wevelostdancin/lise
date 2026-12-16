"""FastAPI read model over the lise corpus: REST, SSE and a built-SPA fallback.

The HTTP layer contains no provenance arithmetic. It validates inputs, starts
runs, and returns the strict read models from `views.py`.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from lise.config import Config, default_config_path
from lise.decisions import list_decisions
from lise.ingest.bibtex import import_bibtex
from lise.ingest.pdf import MAX_PDF_BYTES, PdfImportItem, import_pdf
from lise.models import FEEDBACK_VERDICTS, MAX_FEEDBACK_NOTE_CHARS, ValidationError
from lise.questions import get_question, list_questions, question_diff
from lise.service import list_feedback, record_feedback
from lise_swarm.models import ResearchQuery, plan_to_dict
from lise_swarm.planner import QueryPlanner
from lise_web import settings as settings_api
from lise_web import views
from lise_web.answer import answer_view, search_view
from lise_web.runs import RunRecord, RunRegistry
from lise_web.services import WebServices
from lise_web.settings import SettingsStore

__all__ = ["create_app"]

_LOG = logging.getLogger("lise_web.app")
_ALLOWED_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
_PAPER_ID = re.compile(r"[A-Za-z0-9:_-]{1,128}")
#: Requests over this size are refused before a parser is called.
MAX_IMPORT_BYTES = MAX_PDF_BYTES
_UPLOAD_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_filename(value: str) -> str:
    """A header-safe file stem; a topic id is client-visible but not trusted."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", value)[:120]
    return cleaned or "topic"


class _UploadTooLarge(ValueError):
    """A multipart part is over the import ceiling."""


def _bounded_part(payload: bytes) -> bytes:
    if len(payload) > MAX_IMPORT_BYTES:
        raise _UploadTooLarge(f"upload exceeds the {MAX_IMPORT_BYTES} byte limit")
    return payload


def _parse_multipart(content_type: str, body: bytes) -> list[tuple[str, str | None, bytes]]:
    """Read multipart/form-data with the stdlib; no form framework needed."""
    match = re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))', content_type)
    if match is None:
        raise ValueError("a multipart boundary is required")
    delimiter = b"--" + (match.group(1) or match.group(2)).encode("ascii", errors="replace")
    parts: list[tuple[str, str | None, bytes]] = []
    for chunk in body.split(delimiter):
        if not chunk or chunk.startswith(b"--") or chunk in (b"\r\n", b"\n"):
            continue
        headers, separator, payload = chunk.partition(b"\r\n\r\n")
        if not separator:
            continue
        head = headers.decode("latin-1", errors="replace")
        name = re.search(r'\bname="([^"]+)"', head)
        if name is None:
            continue
        filename = re.search(r'\bfilename="([^"]*)"', head)
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        parts.append((name.group(1), filename.group(1) if filename else None, payload))
    return parts


async def _import_parts(request: Request) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """Split one bounded multipart body into form fields and uploaded files."""
    limit = MAX_IMPORT_BYTES + 4 * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            length = int(declared)
        except ValueError:
            raise ValueError("invalid Content-Length") from None
        if length > limit:
            raise _UploadTooLarge(f"upload exceeds the {MAX_IMPORT_BYTES} byte limit")
    # A lying or absent Content-Length must not make us buffer an entire body.
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _UploadTooLarge(f"upload exceeds the {MAX_IMPORT_BYTES} byte limit")
        chunks.append(chunk)
    body = b"".join(chunks)
    parts = _parse_multipart(request.headers.get("content-type", ""), body)
    form = {
        name: payload.decode("utf-8", errors="replace")
        for name, filename, payload in parts
        if filename is None and name != "files"
    }
    files = [
        (filename, payload) for field, filename, payload in parts if field == "files" and filename
    ]
    return form, files


def _optional_int(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError("year must be an integer") from exc


def _bib_refusal(problem: str) -> dict[str, Any]:
    return {
        "ok": False,
        "key": "",
        "paper_id": None,
        "full_text": False,
        "pdf": None,
        "problem": problem,
    }


def _upload_name(name: str | None) -> str:
    """A basename safe to write into a temporary directory."""
    base = (name or "upload").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return _UPLOAD_NAME.sub("_", base)[:120].strip("._") or "upload"


def _import_response(reports: list[dict[str, Any]], status: int) -> JSONResponse:
    """Always answer with the per-file report, including on refusal."""
    return JSONResponse({"files": reports}, status_code=status)


def _bounded_int(raw: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = raw.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise HTTPException(status_code=422, detail=f"{key} must be an integer in {low}..{high}")
    return value


def _validate_run_body(raw: Any) -> dict[str, Any]:
    """Validate POST /api/runs strictly without adding a declared dependency."""
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="body must be a JSON object")
    question = raw.get("question")
    if not isinstance(question, str) or not 1 <= len(question) <= 2000:
        raise HTTPException(status_code=422, detail="question must be 1..2000 characters")
    domain = raw.get("domain", "biomed")
    if not isinstance(domain, str) or not domain.strip():
        raise HTTPException(status_code=422, detail="domain must be a non-empty string")
    years: dict[str, int | None] = {}
    for key in ("year_from", "year_to"):
        value = raw.get(key)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise HTTPException(status_code=422, detail=f"{key} must be an integer or null")
        years[key] = value
    if (
        years["year_from"] is not None
        and years["year_to"] is not None
        and int(years["year_from"]) > int(years["year_to"])
    ):
        raise HTTPException(status_code=422, detail="year_from must not be after year_to")
    paper_ids = raw.get("paper_ids")
    if paper_ids is not None:
        if not isinstance(paper_ids, list) or any(not isinstance(item, str) for item in paper_ids):
            raise HTTPException(status_code=422, detail="paper_ids must be a list of strings")
        if len(paper_ids) > 500:
            raise HTTPException(status_code=422, detail="paper_ids must contain at most 500 ids")
        if any(_PAPER_ID.fullmatch(item) is None for item in paper_ids):
            raise HTTPException(
                status_code=422,
                detail="each paper id must match [A-Za-z0-9:_-]{1,128}",
            )
    return {
        "question": question,
        "domain": domain,
        "year_from": years["year_from"],
        "year_to": years["year_to"],
        "max_abstracts": _bounded_int(raw, "max_abstracts", 300, 1, 300),
        "max_fulltexts": _bounded_int(raw, "max_fulltexts", 40, 1, 40),
        "token_budget": _bounded_int(raw, "token_budget", 500_000, 1_000, 500_000),
        "paper_ids": paper_ids,
    }


def _validate_feedback_body(raw: Any) -> tuple[str, str | None]:
    """Validate a verdict before it reaches the store, so errors stay 422."""
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="body must be a JSON object")
    verdict = raw.get("verdict")
    if verdict not in FEEDBACK_VERDICTS:
        raise HTTPException(
            status_code=422, detail=f"verdict must be one of {list(FEEDBACK_VERDICTS)}"
        )
    note = raw.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > MAX_FEEDBACK_NOTE_CHARS):
        raise HTTPException(
            status_code=422,
            detail=f"note must be a string of at most {MAX_FEEDBACK_NOTE_CHARS} characters",
        )
    return verdict, note


def _validate_zoom_body(raw: Any) -> dict[str, Any]:
    """Validate the follow-up zoom request strictly."""
    if not isinstance(raw, dict):
        raise HTTPException(status_code=422, detail="body must be a JSON object")
    focus = raw.get("focus_query")
    if not isinstance(focus, str) or not 1 <= len(focus) <= 500 or not focus.strip():
        raise HTTPException(status_code=422, detail="focus_query must be 1..500 characters")
    max_blocks = raw.get("max_blocks", 10)
    if isinstance(max_blocks, bool) or not isinstance(max_blocks, int) or not 1 <= max_blocks <= 20:
        raise HTTPException(status_code=422, detail="max_blocks must be an integer in 1..20")
    return {"focus_query": " ".join(focus.split()), "max_blocks": max_blocks}


def _services(request: Request) -> WebServices:
    services: WebServices = request.app.state.services
    return services


def _registry(request: Request) -> RunRegistry:
    registry: RunRegistry = request.app.state.registry
    return registry


def _settings(request: Request) -> SettingsStore:
    settings: SettingsStore = request.app.state.settings
    return settings


def _loopback_denied() -> HTTPException:
    return HTTPException(status_code=403, detail="settings are available on loopback only")


def _require_loopback(request: Request) -> None:
    """Settings and first-run import are local-only, even behind a proxy.

    Fail-closed: a missing client is refused, IPv4-mapped IPv6 loopback is
    accepted, and X-Forwarded-For is ignored. TestClient defaults to the host
    "testclient", so tests must pass client=("127.0.0.1", port) explicitly.
    """
    client = request.client
    if client is None:
        raise _loopback_denied()
    try:
        address = ipaddress.ip_address(client.host)
    except ValueError:
        raise _loopback_denied() from None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if str(address) not in ("127.0.0.1", "::1"):
        raise _loopback_denied()


# Module-level singletons keep FastAPI's dependency injection while avoiding
# a call in an argument default (ruff B008).
_SVC = Depends(_services)
_REG = Depends(_registry)
_SETTINGS = Depends(_settings)
_LOCAL = Depends(_require_loopback)
_BODY = Body(...)


#: Error codes that mean the stored manifest cannot be vouched for. A run in
#: this state may be summarised (the client must learn what happened) but never
#: serves a matrix, a context list or an export.
_UNVERIFIED_ERRORS = frozenset({"manifest_mismatch", "manifest_unavailable"})


def _run_or_404(registry: RunRegistry, run_id: str) -> RunRecord:
    # Kept synchronous: the registry read is a dict lookup guarded by its lock.
    record = registry.peek(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"unknown run {run_id!r}")
    return record


def _content_run(registry: RunRegistry, run_id: str) -> RunRecord:
    """A record whose content may be served.

    A restored run is replayed here (once), and a manifest that no longer
    matches its digest is refused with 409: the summary is the only place that
    explains the failure, and no read model may imply the run is intact.
    """
    record = _run_or_404(registry, run_id)
    registry.ensure_result(record)
    if record.error in _UNVERIFIED_ERRORS:
        raise HTTPException(
            status_code=409,
            detail=record.error_message or "the stored manifest cannot be verified",
        )
    return record


def _deep_checks(svc: WebServices) -> dict[str, str]:
    """Probe every dependency the first run needs; a probe never raises."""
    checks: dict[str, str] = {}
    try:
        svc.store.get_run("__health__")
    except Exception:
        _LOG.exception("deep health: the database is not readable")
        checks["database"] = "error"
    else:
        checks["database"] = "ok"
    try:
        svc.artifacts.has("0" * 64)
    except Exception:
        _LOG.exception("deep health: the artifact store is not readable")
        checks["artifacts"] = "error"
    else:
        checks["artifacts"] = "ok"
    dist = svc.frontend_dist
    checks["frontend"] = "ok" if dist is not None and (dist / "index.html").is_file() else "missing"
    if svc.demo:
        checks["model_key"] = "demo"
    else:
        checks["model_key"] = "ok" if svc.model_configured else "missing"
    checks["lake"] = "ok" if svc.lake_available else "missing"
    return checks


def _event_id(header: str | None, *query: str | None) -> int:
    """Header wins; the first parsable query value is used; garbage is ignored."""
    for candidate in (header, *query):
        if candidate is None:
            continue
        try:
            return int(candidate)
        except (TypeError, ValueError):
            continue
    return -1


def create_app(services: WebServices, settings: SettingsStore | None = None) -> FastAPI:
    """Build one app for a set of injected services."""
    registry = RunRegistry(services)
    # No settings argument means hermetic defaults: the demo stand and the
    # existing tests must never depend on a local config.toml. Only serve
    # loads the disk layers and passes them explicitly.
    settings_store = (
        settings
        if settings is not None
        else SettingsStore(config=Config(), path=default_config_path())
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # History is read from the database before the first request; a run's
        # results stay lazy until a client opens them.
        await registry.hydrate()
        try:
            yield
        finally:
            await registry.shutdown()

    app = FastAPI(title="lise-web", version="0.1.0", lifespan=lifespan)
    app.state.services = services
    app.state.registry = registry
    app.state.settings = settings_store
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(_ALLOWED_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(views.ViewError)
    async def _view_error(_request: Request, exc: views.ViewError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail})

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        _LOG.exception("unhandled error on %s", request.url.path)
        del exc
        return JSONResponse(status_code=500, content={"detail": "internal_error"})

    def _answer_body(record: RunRecord, svc: WebServices) -> dict[str, Any]:
        """One deterministic answer built only from the run's verified views."""
        summary = registry.summary(record)
        run_key = record.swarm_run_id or record.run_id
        return answer_view(
            question=record.question,
            matrix=views.matrix_view(
                svc,
                record.run_id,
                "all",
                record.plan,
                paper_ids=record.paper_ids,
                swarm_run_id=record.swarm_run_id,
            ),
            funnel=summary["prisma"],
            falsification=views.falsification_view(svc, record.result),
            bio=svc.bio.snapshot(paper_ids=record.paper_ids, run_id=run_key).as_dict(
                target_organism=svc.target_organism
            ),
            warnings=summary["warnings"],
        )

    @app.get("/api/health")
    def health(svc: WebServices = _SVC, deep: int = 0) -> dict[str, Any]:
        """Liveness, plus the dependency checks a first run needs.

        Deep checks never fail closed: a broken database is reported as a
        status, not as a 500, so the UI can explain what to fix.
        """
        body: dict[str, Any] = {
            "status": "ok",
            "pid": os.getpid(),
            "version": "0.1.0",
            "demo": svc.demo,
            "model": svc.model_name,
        }
        if deep:
            checks = _deep_checks(svc)
            body["checks"] = checks
            blocking = ("database", "artifacts", "model_key")
            body["status"] = (
                "degraded" if any(checks[key] in ("error", "missing") for key in blocking) else "ok"
            )
        return body

    @app.get("/api/demo")
    def demo(svc: WebServices = _SVC) -> dict[str, Any]:
        if not svc.demo:
            raise HTTPException(status_code=404, detail="demo stand is not enabled")
        return {
            "question": svc.demo_question,
            "topic_id": svc.demo_topic_id,
            "paper_ids": list(svc.demo_paper_ids),
            "bio_curies": list(svc.demo_bio_curies),
            "target_organism": svc.target_organism,
        }

    @app.post("/api/runs", status_code=201)
    async def create_run(
        body: Any = _BODY,
        svc: WebServices = _SVC,
        registry: RunRegistry = _REG,
    ) -> dict[str, Any]:
        data = _validate_run_body(body)
        question = " ".join(str(data["question"]).split())
        if not question:
            raise HTTPException(status_code=422, detail="question must not be blank")
        query = ResearchQuery(
            question=question,
            domain=str(data["domain"]),
            year_from=data["year_from"],
            year_to=data["year_to"],
            max_abstracts=data["max_abstracts"],
            max_fulltexts=data["max_fulltexts"],
            token_budget=data["token_budget"],
        )
        try:
            plan = QueryPlanner().build(query)
        except (ValidationError, ValueError) as exc:
            # An unknown domain pack raises plain ValueError in lise.domains;
            # a client mistake is a 422, never a 500.
            raise HTTPException(status_code=422, detail="invalid research plan") from exc
        plan_data = plan_to_dict(plan)
        record = await registry.create(
            query,
            plan_data,
            topic_id=svc.demo_topic_id or None,
        )
        raw_ids = data["paper_ids"]
        # The demo stand has no lake retriever; its seeded pool is the explicit
        # pool a live run would get from the retriever. A caller-supplied pool
        # always wins, so the API stays the same outside demo mode.
        if raw_ids:
            pool = tuple(raw_ids)
        elif svc.demo and svc.demo_paper_ids:
            pool = tuple(svc.demo_paper_ids)
        else:
            pool = None
        registry.start(record, query, pool)
        return {"run_id": record.run_id, "status": "running", "plan": plan_data}

    @app.get("/api/runs")
    async def list_runs(registry: RunRegistry = _REG) -> dict[str, Any]:
        runs = await registry.list_runs()
        return {"runs": [record.list_item() for record in runs]}

    @app.get("/api/runs/{run_id}")
    def run_summary(
        run_id: str,
        registry: RunRegistry = _REG,
    ) -> dict[str, Any]:
        return registry.summary(_run_or_404(registry, run_id))

    @app.get("/api/runs/{run_id}/events")
    async def run_events(
        run_id: str,
        registry: RunRegistry = _REG,
        last_event_id_header: str | None = Header(default=None, alias="Last-Event-ID"),
        # `since` is the public query name; `last_event_id` stays for older tabs.
        since: str | None = Query(default=None),
        last_event_id: str | None = Query(default=None),
    ) -> StreamingResponse:
        record = _run_or_404(registry, run_id)
        after = _event_id(last_event_id_header, since, last_event_id)
        return StreamingResponse(
            registry.frames(record, after_seq=after),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    @app.get("/api/runs/{run_id}/matrix")
    def run_matrix(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
        evidence: Literal["all", "full_text"] = "all",
    ) -> dict[str, Any]:
        record = _content_run(registry, run_id)
        return views.matrix_view(
            svc,
            record.run_id,
            evidence,
            record.plan,
            paper_ids=record.paper_ids,
            swarm_run_id=record.swarm_run_id,
        )

    @app.delete("/api/runs/{run_id}")
    async def cancel_run(
        run_id: str,
        registry: RunRegistry = _REG,
    ) -> Response:
        """Stop a running run (202) or acknowledge a finished one (204)."""
        record = registry.cancel_target(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id!r}")
        outcome, stopped = await registry.cancel(record)
        if outcome == "finished":
            return Response(status_code=204)
        return JSONResponse(
            status_code=202,
            content={"run_id": record.run_id, "status": record.status, "stopped": stopped},
        )

    @app.post("/api/runs/{run_id}/zoom", status_code=202)
    async def run_zoom(
        run_id: str,
        body: Any = _BODY,
        registry: RunRegistry = _REG,
    ) -> dict[str, Any]:
        record = _run_or_404(registry, run_id)
        data = _validate_zoom_body(body)
        if not registry.start_zoom(record, str(data["focus_query"]), int(data["max_blocks"])):
            raise HTTPException(
                status_code=409,
                detail="a zoom needs a completed run and no running zoom",
            )
        return {"run_id": record.run_id, "status": "running"}

    @app.get("/api/runs/{run_id}/contexts")
    def run_contexts(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        record = _content_run(registry, run_id)
        return views.contexts_view(svc, record.swarm_run_id or record.run_id)

    @app.get("/api/runs/{run_id}/falsification")
    def run_falsification(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        record = _content_run(registry, run_id)
        return views.falsification_view(svc, record.result)

    @app.get("/api/runs/{run_id}/prisma")
    def run_prisma(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        record = _content_run(registry, run_id)
        funnel = registry.summary(record)["prisma"]
        return views.prisma_view(svc, record.swarm_run_id or record.run_id, funnel=funnel)

    @app.get("/api/runs/{run_id}/decisions")
    def run_decisions(
        run_id: str,
        stage: str | None = None,
        svc: WebServices = _SVC,
    ) -> list[dict[str, Any]]:
        """One run's audit journal; an unknown run is a 404, never an empty list."""
        if svc.store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail=f"unknown run {run_id!r}")
        return list_decisions(svc.store, run_id, stage=stage)

    @app.get("/api/questions")
    def questions_list(
        limit: int = 50,
        svc: WebServices = _SVC,
    ) -> list[dict[str, Any]]:
        return list_questions(svc.store, limit=limit)

    @app.get("/api/questions/{question_id}")
    def questions_show(
        question_id: str,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        try:
            return get_question(svc.store, question_id)
        except ValidationError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/questions/{question_id}/diff")
    def questions_diff(
        question_id: str,
        frm: int = Query(1, alias="from", ge=1),
        to: int = Query(2, ge=1),
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        try:
            get_question(svc.store, question_id)
        except ValidationError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        try:
            return question_diff(svc.store, question_id, frm, to)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/bio")
    def run_bio(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        record = _content_run(registry, run_id)
        return svc.bio.snapshot(
            paper_ids=record.paper_ids,
            run_id=record.swarm_run_id or record.run_id,
        ).as_dict(target_organism=svc.target_organism)

    @app.get("/api/runs/{run_id}/feedback")
    def run_feedback(
        run_id: str,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        return {"feedback": [row.as_dict() for row in list_feedback(svc.store, run_id=run_id)]}

    @app.get("/api/runs/{run_id}/answer")
    def run_answer(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        return _answer_body(_content_run(registry, run_id), svc)

    @app.get("/api/runs/{run_id}/answer.md")
    def run_answer_md(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> Response:
        record = _content_run(registry, run_id)
        stem = _safe_filename(f"lise-answer-{record.run_id}")
        return Response(
            content=_answer_body(record, svc)["markdown"],
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{stem}.md"'},
        )

    @app.get("/api/overview")
    def overview(svc: WebServices = _SVC) -> dict[str, Any]:
        """Read-only orientation counts over claim_index; no params."""
        return svc.store.corpus().overview()

    @app.get("/api/search")
    def search(
        q: str = Query(...),
        kind: Literal["claims", "papers"] = "claims",
        limit: int = 20,
        cursor: str | None = None,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        if not q.strip():
            raise HTTPException(status_code=422, detail="q must not be blank")
        try:
            return search_view(svc.store, q, kind, min(200, max(1, limit)), cursor)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/papers/{paper_id}/excerpt")
    def paper_excerpt(
        paper_id: str,
        start: int,
        end: int,
        svc: WebServices = _SVC,
        pad: int = 160,
    ) -> dict[str, Any]:
        return views.excerpt_view(svc, paper_id, start, end, pad)

    @app.post("/api/claims/{claim_id}/feedback")
    def claim_feedback(
        claim_id: str,
        raw: Any = _BODY,
        svc: WebServices = _SVC,
    ) -> dict[str, Any]:
        verdict, note = _validate_feedback_body(raw)
        try:
            row = record_feedback(svc.store, claim_id, verdict, note=note)
        except ValidationError as exc:
            raise HTTPException(status_code=404, detail=f"unknown claim {claim_id!r}") from exc
        return row.as_dict()

    @app.get("/api/topics/{topic_id}/bibtex")
    def topic_bibtex(
        topic_id: str,
        svc: WebServices = _SVC,
    ) -> Response:
        return Response(
            content=views.bibtex_bytes(svc, topic_id),
            media_type="text/plain; charset=utf-8",
        )

    @app.get("/api/topics/{topic_id}/pack")
    def topic_pack(
        topic_id: str,
        svc: WebServices = _SVC,
    ) -> Response:
        return Response(
            content=views.pack_bytes(svc, topic_id),
            media_type="application/gzip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{_safe_filename(topic_id)}.lise-pack.tar.gz"'
                )
            },
        )

    @app.get("/api/runs/{run_id}/bibtex")
    def run_bibtex(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> Response:
        record = _content_run(registry, run_id)
        if record.status == "running":
            raise HTTPException(status_code=409, detail="a run exports after it finishes")
        return Response(
            content=views.run_bibtex_bytes(svc, record),
            media_type="text/plain; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{_safe_filename(record.run_id)}.bib"'
            },
        )

    @app.get("/api/runs/{run_id}/pack")
    def run_pack(
        run_id: str,
        registry: RunRegistry = _REG,
        svc: WebServices = _SVC,
    ) -> Response:
        record = _content_run(registry, run_id)
        if record.status == "running":
            raise HTTPException(status_code=409, detail="a run exports after it finishes")
        return Response(
            content=views.run_pack_bytes(svc, record),
            media_type="application/gzip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{_safe_filename(record.run_id)}.lise-pack.tar.gz"'
                )
            },
        )

    @app.post("/api/import/pdf")
    async def upload_pdf(
        request: Request,
        svc: WebServices = _SVC,
        _local: None = _LOCAL,
    ) -> JSONResponse:
        """Import researcher-owned PDFs; refusals keep their per-file reason."""
        try:
            parts = await _import_parts(request)
        except _UploadTooLarge as exc:
            return _import_response([PdfImportItem(ok=False, problem=str(exc)).as_dict()], 413)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        form, files = parts
        if not files or not form.get("session", "").strip():
            raise HTTPException(
                status_code=422, detail="at least one file and a session are required"
            )
        reports: list[dict[str, Any]] = []
        status = 200
        for upload in files:
            try:
                raw = _bounded_part(upload[1])
            except _UploadTooLarge as exc:
                reports.append(PdfImportItem(ok=False, problem=str(exc)).as_dict())
                status = 413
                continue
            try:
                item = import_pdf(
                    svc.store,
                    svc.artifacts,
                    pdf=raw,
                    filename=_upload_name(upload[0]),
                    session_id=form["session"].strip(),
                    license=form.get("license", ""),
                    parser=form.get("parser", "grobid").strip() or "grobid",
                    endpoint=form.get("endpoint", "").strip(),
                    parser_fn=svc.pdf_parser,
                    transport=svc.pdf_transport,
                    title=form.get("title", ""),
                    authors=tuple(
                        name.strip() for name in form.get("author", "").split(";") if name.strip()
                    ),
                    year=_optional_int(form.get("year")),
                    topic_id=form.get("topic", "").strip() or None,
                    run_id=form.get("run_id", "").strip() or None,
                )
            except Exception as exc:
                # A broken upload never becomes a 500; never echo its contents.
                item = PdfImportItem(ok=False, problem=f"import failed: {type(exc).__name__}")
            reports.append(item.as_dict())
            if not item.ok and status == 200:
                status = 422
        return _import_response(reports, status)

    @app.post("/api/import/bibtex")
    async def upload_bibtex(
        request: Request,
        svc: WebServices = _SVC,
        _local: None = _LOCAL,
    ) -> JSONResponse:
        """Import a BibTeX library plus any PDFs uploaded alongside it."""
        try:
            form, files = await _import_parts(request)
        except _UploadTooLarge as exc:
            report = _bib_refusal(str(exc))
            return _import_response([report], 413)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not files or not form.get("session", "").strip():
            raise HTTPException(
                status_code=422, detail="at least one file and a session are required"
            )
        oversize = False
        with tempfile.TemporaryDirectory(prefix="lise-import-") as directory:
            pdf_dir = Path(directory)
            libraries: list[str] = []
            for filename, payload in files:
                try:
                    raw = _bounded_part(payload)
                except _UploadTooLarge:
                    oversize = True
                    continue
                name = _upload_name(filename)
                if name.lower().endswith(".pdf"):
                    (pdf_dir / name).write_bytes(raw)
                elif name.lower().endswith((".bib", ".bibtex")):
                    libraries.append(raw.decode("utf-8-sig", errors="replace"))
            if not any(library.strip() for library in libraries):
                return _import_response(
                    [_bib_refusal("no BibTeX file was uploaded")], 413 if oversize else 422
                )
            try:
                items = import_bibtex(
                    svc.store,
                    svc.artifacts,
                    text="\n".join(libraries),
                    session_id=form["session"].strip(),
                    pdf_dir=pdf_dir,
                    license=form.get("license", ""),
                    parser=form.get("parser", "grobid").strip() or "grobid",
                    endpoint=form.get("endpoint", "").strip(),
                    parser_fn=svc.pdf_parser,
                    transport=svc.pdf_transport,
                    topic_id=form.get("topic", "").strip() or None,
                    run_id=form.get("run_id", "").strip() or None,
                )
            except Exception as exc:
                # Same promise as /api/import/pdf: errors are reports, not 500s.
                return _import_response([_bib_refusal(f"import failed: {type(exc).__name__}")], 422)
        reports = [item.as_dict() for item in items]
        status = 413 if oversize else (422 if any(not item["ok"] for item in reports) else 200)
        return _import_response(reports, status)

    @app.get("/api/settings")
    def get_settings(
        store: SettingsStore = _SETTINGS,
        _local: None = _LOCAL,
    ) -> dict[str, Any]:
        """Public settings only: the API key value is never part of this body."""
        return store.snapshot()

    @app.put("/api/settings")
    def put_settings(
        body: Any = _BODY,
        store: SettingsStore = _SETTINGS,
        _local: None = _LOCAL,
    ) -> dict[str, Any]:
        """Validate and persist settings; api_key is write-only (never stored)."""
        try:
            store.update(body)
        except (ValidationError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return store.snapshot()

    @app.post("/api/settings/test")
    def test_settings(
        store: SettingsStore = _SETTINGS,
        _local: None = _LOCAL,
    ) -> dict[str, Any]:
        """One max_tokens=1 call; the transient PUT key is consumed and no key is reported."""
        return store.test_connection()

    @app.get("/api/setup/status")
    def setup_status(
        svc: WebServices = _SVC,
        store: SettingsStore = _SETTINGS,
        _local: None = _LOCAL,
    ) -> dict[str, Any]:
        """What the first-run wizard still needs; all counts come from the store."""
        return settings_api.setup_status(svc.store, store)

    @app.post("/api/setup/import")
    def setup_import(
        body: Any = _BODY,
        svc: WebServices = _SVC,
        _local: None = _LOCAL,
    ) -> dict[str, Any]:
        """Import a pack from an absolute existing file; refusals are 422."""
        if not isinstance(body, dict) or "path" not in body:
            raise HTTPException(status_code=422, detail="body must contain a path")
        try:
            return settings_api.import_pack_path(body["path"], svc.store, svc.artifacts)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str, svc: WebServices = _SVC) -> Response:
        """Serve the built SPA, or an honest hint when no build is present."""
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail=f"unknown path /{full_path}")
        dist = svc.frontend_dist
        if dist is None or not (dist / "index.html").is_file():
            if not full_path:
                return JSONResponse(
                    {
                        "status": "ok",
                        "hint": "the frontend build is not present; run npm run build",
                    }
                )
            raise HTTPException(status_code=404, detail=f"unknown path /{full_path}")
        index = dist / "index.html"
        if not full_path:
            return FileResponse(index)
        candidate = (dist / full_path).resolve()
        root = dist.resolve()
        if candidate.is_file() and candidate.is_relative_to(root):
            return FileResponse(candidate)
        return FileResponse(index)

    return app
