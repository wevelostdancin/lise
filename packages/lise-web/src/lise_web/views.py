"""Strict read models: every provenance value is computed here, never by a client.

A view never guesses an offset, a contradiction or an evidence tier. It reads
verified corpus rows, calls the same deterministic resolver the swarm used,
and returns exactly the shapes the web contract fixes.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lise.bibtex import export_bibtex
from lise.kernel import LiseStore
from lise.models import EVIDENCE_TIERS, CorpusEntity, ValidationError
from lise.packs import export_pack
from lise.service import paper_text
from lise.topics import get_topic
from lise_swarm.prisma_log import prisma_summary
from lise_web.services import WebServices

if TYPE_CHECKING:  # the registry imports the read models, not the other way round
    from lise_web.runs import RunRecord

__all__ = [
    "BadRequestError",
    "ConflictError",
    "NotFoundError",
    "ViewError",
    "bibtex_bytes",
    "contexts_view",
    "excerpt_view",
    "falsification_view",
    "matrix_view",
    "pack_bytes",
    "prisma_view",
    "run_bibtex_bytes",
    "run_pack_bytes",
]


class ViewError(Exception):
    """A client-facing read failure with a short, wire-safe detail."""

    status = 400

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class NotFoundError(ViewError):
    status = 404


class BadRequestError(ViewError):
    status = 400


class ConflictError(ViewError):
    status = 409


def _paper_meta(paper: CorpusEntity) -> dict[str, Any]:
    payload = paper.payload
    return {
        "paper_id": paper.id,
        "title": str(payload.get("title") or ""),
        "year": payload.get("year"),
        "doi": payload.get("doi"),
        "pmid": payload.get("pmid"),
        "pmcid": payload.get("pmcid"),
        "is_retracted": bool(payload.get("is_retracted")),
    }


def _claim_ref(entity: CorpusEntity, paper: CorpusEntity | None) -> dict[str, Any]:
    payload = entity.payload
    offsets = payload.get("quote_offsets")
    if not isinstance(offsets, (list, tuple)) or len(offsets) != 2:
        raise ConflictError(f"claim {entity.id} has no verified quote offsets")
    tier = str(payload.get("evidence_tier") or "")
    # All four canonical layers are readable evidence. A table or supplement
    # claim is not a weaker *conflict*: it is a different place in the article,
    # and refusing it here turned a real finding into a 409.
    if tier not in EVIDENCE_TIERS:
        raise ConflictError(f"claim {entity.id} has no evidence tier")
    return {
        "claim_id": entity.id,
        "citation_token": str(payload.get("citation_token") or ""),
        "quote": str(payload.get("quote") or ""),
        "quote_offsets": [int(offsets[0]), int(offsets[1])],
        "text": str(payload.get("text") or ""),
        "locator": str(payload.get("locator") or ""),
        "evidence_tier": tier,
        "facets": dict(payload.get("facets") or {}),
        "context_id": payload.get("context_id"),
        "paper": _paper_meta(paper) if paper is not None else {"paper_id": payload.get("paper_id")},
    }


#: What "deep evidence only" means: everything read inside the article body.
#: An abstract claim is a triage note, and the filter exists to keep it out.
_DEEP_TIERS = frozenset({"full_text", "table", "supplement"})


def _domain_of(plan: Mapping[str, Any]) -> str:
    return str(plan.get("domain") or "biomed")


def matrix_view(
    services: WebServices,
    run_id: str,
    evidence: str,
    plan: Mapping[str, Any] | None = None,
    *,
    paper_ids: Sequence[str] | None = None,
    swarm_run_id: str | None = None,
) -> dict[str, Any]:
    """Recompute the delta matrix and attach ClaimRefs, proofs and tier counts.

    The scan is corpus-wide by design, but a run's matrix must show only the
    evidence that run actually read: pairs are scoped to the explicit pool the
    run was given (and to claims produced under its swarm run id). Without this
    a second topic in the same database would silently leak foreign claims.
    """
    from lise.resolve import corpus_conflicts
    from lise_swarm.verdict_proof import build_verdict_proofs

    store = services.store
    delta = corpus_conflicts(store, domain=_domain_of(plan or {}))
    pairs = [pair for pair in delta.get("pairs") or () if isinstance(pair, Mapping)]
    ids: list[str] = []
    for pair in pairs:
        ids.extend(str(pair.get(side)) for side in ("a", "b"))
    corpus = store.corpus()
    entities = corpus.get_many(list(dict.fromkeys(ids)))
    pool = set(paper_ids or ())
    if pool or swarm_run_id:
        scoped: list[Mapping[str, Any]] = []
        for pair in pairs:
            keep = True
            for side in ("a", "b"):
                entity = entities.get(str(pair.get(side) or ""))
                if entity is None:
                    keep = False
                    break
                payload = entity.payload
                paper_id = str(payload.get("paper_id") or "")
                lineage_run = str((payload.get("lineage") or {}).get("run_id") or "")
                if pool:
                    if paper_id not in pool:
                        keep = False
                        break
                elif swarm_run_id and lineage_run != swarm_run_id:
                    keep = False
                    break
            if keep:
                scoped.append(pair)
        pairs = scoped
        delta = {**delta, "pairs": pairs}
    papers = {
        paper_id: corpus.get(str(entity.payload.get("paper_id") or ""))
        for paper_id, entity in entities.items()
        if entity.kind == "claim"
    }
    claims = {
        entity_id: entity.payload
        for entity_id, entity in entities.items()
        if entity.kind == "claim"
    }
    proofs = build_verdict_proofs(delta, claims, services.grounder)

    rendered: list[dict[str, Any]] = []
    for index, pair in enumerate(pairs):
        a_id = str(pair.get("a") or "")
        b_id = str(pair.get("b") or "")
        a_entity = entities.get(a_id)
        b_entity = entities.get(b_id)
        if a_entity is None or b_entity is None:
            continue
        a_ref = _claim_ref(a_entity, papers.get(a_id))
        b_ref = _claim_ref(b_entity, papers.get(b_id))
        if evidence == "full_text" and (
            a_ref["evidence_tier"] not in _DEEP_TIERS or b_ref["evidence_tier"] not in _DEEP_TIERS
        ):
            continue
        facets = dict(a_ref["facets"])
        group = " · ".join(
            part
            for part in (str(facets.get(key) or "") for key in ("system", "outcome", "study_type"))
            if part
        )
        proof = proofs[index].as_dict() if index < len(proofs) else None
        rendered.append(
            {
                "verdict": str(pair.get("verdict") or ""),
                "axes": [str(axis) for axis in pair.get("axes") or ()],
                "reason": str(pair.get("reason") or ""),
                "group": group,
                "a": a_ref,
                "b": b_ref,
                "proof": proof,
            }
        )

    tiers = {"full_text": 0, "table": 0, "supplement": 0, "abstract": 0}
    summary: dict[str, int] = {"contradiction": 0, "conditional_divergence": 0}
    for pair in rendered:
        for side in ("a", "b"):
            tier = str(pair[side]["evidence_tier"])
            if tier in tiers:
                tiers[tier] += 1
        verdict = pair["verdict"]
        if verdict in summary:
            summary[verdict] += 1
    summary["pairs"] = len(rendered)
    return {
        "run_id": run_id,
        "evidence": evidence,
        "tiers": tiers,
        "summary": summary,
        "pairs": rendered,
    }


def contexts_view(services: WebServices, run_id: str) -> dict[str, Any]:
    """Study contexts created by this run, each with server-resolved offsets."""
    with services.store.locked() as conn:
        rows = conn.execute(
            "SELECT id, payload FROM corpus_entities WHERE kind = 'context'"
            " AND json_extract(payload, '$.lineage.run_id') = ? ORDER BY id",
            (run_id,),
        ).fetchall()
    corpus = services.store.corpus()
    contexts: list[dict[str, Any]] = []
    for row in rows:
        payload = dict(json.loads(row["payload"]))
        offsets = payload.get("quote_offsets") or [0, 0]
        paper = corpus.get(str(payload.get("paper_id") or ""))
        contexts.append(
            {
                "context_id": str(row["id"]),
                "paper": _paper_meta(paper) if paper is not None else {},
                "name": str(payload.get("name") or ""),
                "system": str(payload.get("system") or ""),
                "study_type": str(payload.get("study_type") or ""),
                "intervention": str(payload.get("intervention") or ""),
                "comparator": str(payload.get("comparator") or ""),
                "dosage_regime": str(payload.get("dosage_regime") or ""),
                "assay_method": str(payload.get("assay_method") or ""),
                "sample_size": str(payload.get("sample_size") or ""),
                "pitfalls": [str(item) for item in payload.get("pitfalls") or ()],
                "locator": str(payload.get("locator") or ""),
                "quote": str(payload.get("quote") or ""),
                "quote_offsets": [int(offsets[0]), int(offsets[1])],
            }
        )
    return {"contexts": contexts}


def excerpt_view(
    services: WebServices,
    paper_id: str,
    start: int,
    end: int,
    pad: int = 160,
) -> dict[str, Any]:
    """Return a verified artifact slice with an exact highlighted span."""
    corpus = services.store.corpus()
    paper = corpus.get(paper_id)
    if paper is None or paper.kind != "paper":
        raise NotFoundError(f"unknown paper {paper_id!r}")
    try:
        text = paper_text(services.store, paper, artifact_store=services.artifacts)
    except ValidationError as exc:
        raise ConflictError("the artifact does not match its declared digest") from exc
    if text is None:
        raise ConflictError("the paper has no verifiable artifact")
    artifact_chars = len(text)
    if not isinstance(start, int) or not isinstance(end, int):
        raise BadRequestError("start and end must be integers")
    if not 0 <= start < end <= artifact_chars:
        raise BadRequestError("the span must satisfy 0 <= start < end <= artifact_chars")
    clean_pad = max(0, min(2000, int(pad)))
    context_start = max(0, start - clean_pad)
    context_end = min(artifact_chars, end + clean_pad)
    quote = text[start:end]

    matching: list[tuple[CorpusEntity, dict[str, Any]]] = []
    for entity in corpus.claims_of(paper_id, limit=200):
        payload = entity.payload
        offsets = payload.get("quote_offsets") or [0, 0]
        a, b = int(offsets[0]), int(offsets[1])
        if a < end and b > start:
            matching.append((entity, payload))
    refs = [_claim_ref(entity, paper) for entity, _payload in matching]
    payload_meta = paper.payload
    meta = _paper_meta(paper)
    meta.update(
        {
            "license": str(payload_meta.get("license") or ""),
            "allowed_use": str(payload_meta.get("allowed_use") or "unknown"),
            "is_retracted": bool(payload_meta.get("is_retracted")),
            "retraction_checked_at": payload_meta.get("retraction_checked_at"),
            "artifact_sha256": str(payload_meta.get("artifact_sha256") or ""),
        }
    )
    return {
        "paper": meta,
        "start": start,
        "end": end,
        "quote": quote,
        "context_start": context_start,
        "context_end": context_end,
        "context_text": text[context_start:context_end],
        "artifact_chars": artifact_chars,
        "locator": str(matching[0][1].get("locator") or "") if matching else "",
        "claims": refs,
    }


def falsification_view(services: WebServices, result: Any) -> dict[str, Any]:
    """The falsifier's stored payload verbatim, or an honest unavailable state."""
    stored = None if result is None else result.falsification
    if stored is None:
        return {"available": False}
    return {"available": True, **dict(stored)}


def _prisma_decision(stage: str) -> str:
    """The PRISMA decision a raw pipeline stage represents, decided server-side."""
    if stage.startswith("excluded"):
        return "excluded"
    if stage in {"abstract_triage", "deep_read", "section_zoom", "included"}:
        return "included"
    return "screened"


def prisma_view(
    services: WebServices,
    run_id: str,
    *,
    funnel: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Full selection log for one run, joined to paper titles and years."""
    summary = prisma_summary(services.store, run_id)
    if funnel is not None:
        # The rail and this tab must agree: same derived funnel, same run.
        summary = {
            **summary,
            **{
                key: funnel.get(key, 0)
                for key in ("identified", "screened", "eligible", "included")
            },
            "excluded": max(0, int(funnel.get("identified", 0)) - int(funnel.get("included", 0))),
        }
    with services.store.locked() as conn:
        rows = conn.execute(
            "SELECT l.paper_id, l.stage, l.reason, l.score,"
            " json_extract(e.payload, '$.title') AS title,"
            " json_extract(e.payload, '$.year') AS year"
            " FROM run_selection_log l"
            " LEFT JOIN corpus_entities e ON e.id = l.paper_id AND e.kind = 'paper'"
            " WHERE l.run_id = ? AND l.version = ("
            "   SELECT MAX(v.version) FROM run_selection_log AS v"
            "   WHERE v.run_id = l.run_id AND v.paper_id = l.paper_id AND v.stage = l.stage"
            " ) ORDER BY l.stage, l.paper_id",
            (run_id,),
        ).fetchall()
    rendered = [
        {
            "paper_id": str(row["paper_id"]),
            "title": str(row["title"] or ""),
            "year": row["year"],
            "stage": str(row["stage"]),
            "decision": _prisma_decision(str(row["stage"])),
            "reason": str(row["reason"] or ""),
            "score": float(row["score"] or 0.0),
        }
        for row in rows
    ]
    return {"summary": summary, "rows": rendered}


def _require_topic(store: LiseStore, topic_id: str) -> None:
    if get_topic(store, topic_id) is None:
        raise NotFoundError(f"unknown topic {topic_id!r}")


def bibtex_bytes(services: WebServices, topic_id: str) -> bytes:
    """BibTeX for one topic; an unknown topic is a 404, never an empty file."""
    _require_topic(services.store, topic_id)
    try:
        return export_bibtex(services.store.corpus(), topic_id=topic_id).encode("utf-8")
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc


def pack_bytes(services: WebServices, topic_id: str) -> bytes:
    """A canonical .lise-pack.tar.gz for one topic, built in a temp directory."""
    _require_topic(services.store, topic_id)
    with tempfile.TemporaryDirectory(prefix="lise-web-pack-") as tmp:
        out = Path(tmp) / f"{topic_id}.lise-pack.tar.gz"
        export_pack(
            services.store,
            out,
            topic_id=topic_id,
            artifact_store=services.artifacts,
        )
        return out.read_bytes()


def run_bibtex_bytes(services: WebServices, record: RunRecord) -> bytes:
    """BibTeX for one run's pool; no topic has to exist for a run to export."""
    try:
        return export_bibtex(services.store.corpus(), paper_ids=record.paper_ids).encode("utf-8")
    except ValueError as exc:
        raise NotFoundError(str(exc)) from exc


def run_pack_bytes(services: WebServices, record: RunRecord) -> bytes:
    """A verifiable .lise-pack.tar.gz of everything one run wrote.

    The scope is the run's lineage plus the papers it was given: a run that
    read a paper and rejected every claim still ships its bibliography, and no
    claim of a neighbouring run of the same web session can leak in.
    """
    with tempfile.TemporaryDirectory(prefix="lise-web-run-pack-") as tmp:
        out = Path(tmp) / f"{record.run_id}.lise-pack.tar.gz"
        export_pack(
            services.store,
            out,
            run_id=record.swarm_run_id or record.run_id,
            paper_ids=record.paper_ids,
            artifact_store=services.artifacts,
        )
        return out.read_bytes()
