"""The decision journal: why an agent picked, refused or verified something.

A decision is an audit row, not prose. It is written once, through this service,
with a mandatory reason, a closed vocabulary and a pointer to the exact model
call that produced it. The database itself refuses an update or a delete.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Container, Mapping
from datetime import UTC, datetime
from typing import Any

from lise.kernel import LiseStore
from lise.models import ValidationError, canonical_payload

__all__ = [
    "DECISION_ACTIONS",
    "DECISION_REASONS",
    "DECISION_STAGES",
    "DECISION_SUBJECT_KINDS",
    "REASON_CODES",
    "RETRIEVAL_REASONS",
    "decision_digest",
    "decision_trace",
    "list_decisions",
    "record_decision",
]

DECISION_STAGES = ("retrieve", "screen", "rank", "extract", "verify", "select")
DECISION_ACTIONS = ("candidate", "selected", "rejected", "ranked", "verified")
DECISION_SUBJECT_KINDS = ("paper", "claim", "hypothesis", "query")

#: Why a candidate was retrieved or screened out (deterministic rules).
RETRIEVAL_REASONS = frozenset(
    {
        "year_cutoff",
        "license",
        "retracted",
        "covered",
        "no_identifier",
        "no_artifact",
        "cap",
        "duplicate",
        "low_score",
    }
)
#: Why a compiled claim or a verification step did not survive.
DECISION_REASONS = frozenset({"no_quote", "bad_offsets", "below_threshold"})
REASON_CODES = RETRIEVAL_REASONS | DECISION_REASONS

_COLUMNS = (
    "id, run_id, seq, stage, subject_kind, subject_id, action, reason, reason_code,"
    " citation_token, call_digest, response_digest, model, system_fingerprint, cached,"
    " prompt_tokens, completion_tokens, payload, created_at"
)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _decode(row: Any) -> dict[str, Any]:
    body = dict(row)
    body["cached"] = bool(body["cached"])
    body["payload"] = json.loads(body["payload"])
    return body


def _stored_payload(payload: Mapping[str, Any]) -> str:
    """Serialise once; a non-JSON value is a validation error, not a TypeError."""
    try:
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"decision payload is not JSON-serializable: {exc}") from exc


def _known(value: object, allowed: Container[str], field: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ValidationError(f"unknown decision {field} {value!r}")
    return value


def _citation_exists(store: LiseStore, token: str) -> bool:
    """A citation must name a token the corpus actually carries."""
    with store.locked() as conn:
        row = conn.execute(
            "SELECT 1 FROM corpus_entities"
            " WHERE id = ? OR json_extract(payload, '$.citation_token') = ? LIMIT 1",
            (token, token),
        ).fetchone()
    return row is not None


def record_decision(
    store: LiseStore,
    run_id: str,
    *,
    stage: str,
    subject_kind: str,
    subject_id: str = "",
    action: str,
    reason: str,
    reason_code: str = "",
    citation_token: str = "",
    call_digest: str = "",
    response_digest: str = "",
    model: str = "",
    system_fingerprint: str = "",
    cached: bool = False,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    payload: Mapping[str, Any] | None = None,
) -> str:
    """Append one explained decision and return its deterministic id.

    The sequence is assigned inside the write transaction, so two concurrent
    callers cannot claim the same seq; the id is derived from it, which makes
    one decision independently checkable against the journal.
    """
    _known(stage, DECISION_STAGES, "stage")
    _known(subject_kind, DECISION_SUBJECT_KINDS, "subject_kind")
    _known(action, DECISION_ACTIONS, "action")
    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("a decision needs a non-empty reason")
    reason = reason.strip()
    if reason_code and not isinstance(reason_code, str):
        raise ValidationError("reason_code must be a string")
    if reason_code and reason_code not in REASON_CODES:
        raise ValidationError(
            f"unknown decision reason_code {reason_code!r}: expected one of {sorted(REASON_CODES)}"
        )
    try:
        body = canonical_payload("decision", dict(payload or {}))
    except TypeError as exc:
        raise ValidationError(f"decision payload is not JSON-serializable: {exc}") from exc
    if citation_token and not _citation_exists(store, citation_token):
        raise ValidationError(f"citation token {citation_token!r} is not in the corpus")
    if prompt_tokens < 0 or completion_tokens < 0:
        raise ValidationError("token counts must be non-negative")

    with store.write_transaction() as conn:
        if conn.execute("SELECT 1 FROM corpus_runs WHERE id = ?", (run_id,)).fetchone() is None:
            raise ValidationError(f"unknown run {run_id!r}: a decision needs a registered run")
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM agent_decisions WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
        decision_id = (
            "d"
            + hashlib.sha256(f"{run_id}|{seq}|{stage}|{subject_id}|{action}".encode()).hexdigest()[
                :16
            ]
        )
        conn.execute(
            "INSERT INTO agent_decisions"
            " (id, run_id, seq, stage, subject_kind, subject_id, action, reason, reason_code,"
            "  citation_token, call_digest, response_digest, model, system_fingerprint, cached,"
            "  prompt_tokens, completion_tokens, payload, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                decision_id,
                run_id,
                seq,
                stage,
                subject_kind,
                subject_id,
                action,
                reason,
                reason_code,
                citation_token,
                call_digest,
                response_digest,
                model,
                system_fingerprint,
                int(bool(cached)),
                int(prompt_tokens),
                int(completion_tokens),
                _stored_payload(body),
                _now(),
            ),
        )
    return decision_id


def list_decisions(
    store: LiseStore, run_id: str, *, stage: str | None = None, limit: int = 500
) -> list[dict[str, Any]]:
    """One run's decisions in seq order, optionally narrowed to one stage."""
    if stage is not None:
        _known(stage, DECISION_STAGES, "stage")
    query = f"SELECT {_COLUMNS} FROM agent_decisions WHERE run_id = ?"
    params: list[Any] = [run_id]
    if stage is not None:
        query += " AND stage = ?"
        params.append(stage)
    query += " ORDER BY seq LIMIT ?"
    params.append(max(0, int(limit)))
    with store.locked() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_decode(row) for row in rows]


def decision_trace(store: LiseStore, token: str) -> list[dict[str, Any]]:
    """Every decision that mentions one citation, oldest first."""
    with store.locked() as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM agent_decisions"
            " WHERE citation_token = ? ORDER BY created_at, run_id, seq",
            (token,),
        ).fetchall()
    return [_decode(row) for row in rows]


def decision_digest(store: LiseStore, run_id: str) -> tuple[int, str]:
    """Count and sha256 of one run's decisions, canonicalised in seq order."""
    rows = list_decisions(store, run_id, limit=10**9)
    canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return len(rows), hashlib.sha256(canonical.encode("utf-8")).hexdigest()
