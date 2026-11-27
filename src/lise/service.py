"""Provenance-checked operations on the research corpus.

This is the public write layer: every attach, evidence link or status change
validates its provenance and commits the entity, its links, its audit record
and, for hypotheses, its version row in one transaction.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from lise.kernel import LiseStore
from lise.models import (
    EVIDENCE_RELATIONS,
    HYPOTHESIS_STATUSES,
    Claim,
    CorpusEntity,
    Method,
    Paper,
    ValidationError,
    canonical_payload,
)
from lise.store import SqliteCorpusStore

__all__ = [
    "CLOSING_STATUSES",
    "EVIDENCE_RELATIONS",
    "HYPOTHESIS_STATUSES",
    "REL_CLAIM_PAPER",
    "CiteCheck",
    "add_evidence",
    "attach_claim",
    "attach_method",
    "attach_paper",
    "citecheck",
    "create_hypothesis",
    "evidence_of",
    "hypothesis_history",
    "list_entities",
    "update_hypothesis",
]

REL_CLAIM_PAPER = "claim_of"
CLOSING_STATUSES = frozenset({"supported", "refuted"})

_VERSION_INSERT = (
    "INSERT INTO corpus_hypothesis_versions"
    " (hypothesis_id, version, status, note, evidence_count, actor, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?)"
)


@dataclass(frozen=True)
class CiteCheck:
    """The result of checking the evidence chain of one hypothesis."""

    hypothesis_id: str
    ok: bool
    problems: tuple[str, ...]
    evidence: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly report."""
        return {
            "hypothesis_id": self.hypothesis_id,
            "ok": self.ok,
            "problems": list(self.problems),
            "evidence": [dict(item) for item in self.evidence],
        }


def _now() -> str:
    """Current time as an ISO-8601 UTC string."""
    return datetime.now(UTC).isoformat()


def _corpus(store: LiseStore) -> SqliteCorpusStore:
    """The typed corpus facade over one durable store."""
    return SqliteCorpusStore(store)


def _live_paper(store: LiseStore, paper_id: str, *, owner: str) -> CorpusEntity:
    """Load the cited paper, rejecting an unknown or retracted one."""
    paper = _corpus(store).get(paper_id)
    if paper is None or paper.kind != "paper":
        raise ValidationError(f"{owner} cites unknown paper {paper_id}")
    if paper.payload.get("is_retracted"):
        raise ValidationError(f"paper {paper_id} is retracted: its claims are not evidence")
    return paper


def attach_paper(
    store: LiseStore,
    paper: Paper,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
) -> str:
    """Attach one publication and return its generated id."""
    payload = canonical_payload("paper", asdict(paper))
    with store.write_transaction():
        entity_id = _corpus(store).add_entity(
            "paper", payload, topic_id=topic_id, session_id=session_id
        )
        store.add_audit("agent", "attach_paper", session_id, audit or f"paper {entity_id}")
    return entity_id


def attach_claim(
    store: LiseStore,
    claim: Claim,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
) -> str:
    """Attach a claim to an existing, non-retracted paper and link the two."""
    payload = canonical_payload("claim", asdict(claim))
    with store.write_transaction():
        _live_paper(store, claim.paper_id, owner="claim")
        corpus = _corpus(store)
        entity_id = corpus.add_entity("claim", payload, topic_id=topic_id, session_id=session_id)
        corpus.link(entity_id, claim.paper_id, REL_CLAIM_PAPER)
        store.add_audit("agent", "attach_claim", session_id, audit or f"claim {entity_id}")
    return entity_id


def attach_method(
    store: LiseStore,
    method: Method,
    *,
    session_id: str,
    topic_id: str | None = None,
    audit: str = "",
) -> str:
    """Attach a method that cites an existing paper."""
    payload = canonical_payload("method", asdict(method))
    with store.write_transaction():
        _live_paper(store, method.paper_id, owner="method")
        entity_id = _corpus(store).add_entity(
            "method", payload, topic_id=topic_id, session_id=session_id
        )
        store.add_audit("agent", "attach_method", session_id, audit or f"method {entity_id}")
    return entity_id


def create_hypothesis(
    store: LiseStore,
    text: str,
    *,
    session_id: str,
    topic_id: str | None = None,
    note: str | None = None,
) -> str:
    """Open a hypothesis at version 1 with its first history row."""
    payload = canonical_payload(
        "hypothesis", {"text": text, "status": "open", "version": 1, "note": note}
    )
    with store.write_transaction() as conn:
        entity_id = _corpus(store).add_entity(
            "hypothesis", payload, topic_id=topic_id, session_id=session_id
        )
        conn.execute(
            _VERSION_INSERT,
            (entity_id, 1, "open", note, 0, "agent", _now()),
        )
        store.add_audit("agent", "create_hypothesis", session_id, f"hypothesis {entity_id}")
    return entity_id


def add_evidence(
    store: LiseStore,
    hypothesis_id: str,
    claim_id: str,
    *,
    relation: str = "supports",
    confidence: float = 1.0,
    reviewer: str = "agent",
    session_id: str,
    audit: str = "",
) -> dict[str, Any]:
    """Link a claim to a hypothesis; a repeated call updates the same link."""
    if relation not in EVIDENCE_RELATIONS:
        raise ValidationError(
            f"unknown evidence relation {relation!r}: expected one of {sorted(EVIDENCE_RELATIONS)}"
        )
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValidationError(f"confidence {confidence!r} must be a number in 0.0..1.0")
    value = float(confidence)
    if not 0.0 <= value <= 1.0:
        raise ValidationError(f"confidence {confidence!r} is outside 0.0..1.0")

    with store.write_transaction():
        corpus = _corpus(store)
        hypothesis = corpus.get(hypothesis_id)
        if hypothesis is None or hypothesis.kind != "hypothesis":
            raise ValidationError(f"unknown hypothesis {hypothesis_id!r}")
        claim = corpus.get(claim_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"evidence {claim_id!r} is not a claim")
        paper_id = claim.payload.get("paper_id")
        if not isinstance(paper_id, str):
            raise ValidationError(f"evidence {claim_id!r} cites unknown paper {paper_id}")
        _live_paper(store, paper_id, owner=f"claim {claim_id}")
        corpus.link(hypothesis_id, claim_id, relation, confidence=value, reviewer_id=reviewer)
        store.add_audit(
            "agent",
            "add_evidence",
            session_id,
            audit or f"evidence {claim_id} {relation} {hypothesis_id}",
        )
    return {
        "hypothesis_id": hypothesis_id,
        "claim_id": claim_id,
        "relation": relation,
        "confidence": value,
        "reviewer": reviewer,
    }


def _verified_evidence(store: LiseStore, hypothesis_id: str) -> list[dict[str, Any]]:
    """Recheck every evidence edge and return the rendered evidence rows."""
    corpus = _corpus(store)
    for link in corpus.links_of(hypothesis_id):
        if link.rel not in EVIDENCE_RELATIONS:
            continue
        claim = corpus.get(link.dst_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"evidence {link.dst_id} does not exist")
        paper_id = claim.payload.get("paper_id")
        paper = corpus.get(paper_id) if isinstance(paper_id, str) else None
        if paper is None or paper.kind != "paper":
            raise ValidationError(f"evidence {link.dst_id} cites unknown paper {paper_id}")
        if paper.payload.get("is_retracted"):
            raise ValidationError(f"evidence {link.dst_id} cites retracted paper {paper_id}")
    return evidence_of(store, hypothesis_id)


def update_hypothesis(
    store: LiseStore,
    hypothesis_id: str,
    *,
    status: str,
    note: str | None = None,
    blocked_reason: str | None = None,
    session_id: str,
    actor: str = "agent",
) -> dict[str, Any]:
    """Append one status version, after validating the closing evidence."""
    with store.write_transaction() as conn:
        corpus = _corpus(store)
        entity = corpus.get(hypothesis_id)
        if entity is None or entity.kind != "hypothesis":
            raise ValidationError(f"unknown hypothesis {hypothesis_id!r}")
        if status not in HYPOTHESIS_STATUSES:
            raise ValidationError(
                f"unknown hypothesis status {status!r}: "
                f"expected one of {sorted(HYPOTHESIS_STATUSES)}"
            )
        if status == "blocked":
            if blocked_reason is None or not blocked_reason.strip():
                raise ValidationError("a blocked hypothesis needs a blocked_reason")
            reason: str | None = blocked_reason.strip()
        else:
            if blocked_reason is not None:
                raise ValidationError("only a blocked hypothesis carries a blocked_reason")
            reason = None

        if status in CLOSING_STATUSES:
            needed = "supports" if status == "supported" else "refutes"
            if not [link for link in corpus.links_of(hypothesis_id) if link.rel == needed]:
                raise ValidationError(f"a {status} hypothesis needs at least one {needed} relation")
            evidence = _verified_evidence(store, hypothesis_id)
        else:
            evidence = evidence_of(store, hypothesis_id)

        version = int(entity.payload.get("version", 1)) + 1
        corpus.update_payload(
            hypothesis_id,
            {
                **entity.payload,
                "status": status,
                "version": version,
                "note": note,
                "blocked_reason": reason,
            },
        )
        conn.execute(
            _VERSION_INSERT,
            (
                hypothesis_id,
                version,
                status,
                note,
                len(evidence),
                actor,
                _now(),
            ),
        )
        store.add_audit(
            actor,
            "update_hypothesis",
            session_id,
            f"hypothesis {hypothesis_id} {status} v{version}",
        )
    return {
        "hypothesis_id": hypothesis_id,
        "status": status,
        "version": version,
        "note": note,
        "blocked_reason": reason,
        "evidence": evidence,
        "evidence_count": len(evidence),
    }


def hypothesis_history(store: LiseStore, hypothesis_id: str) -> list[dict[str, Any]]:
    """Return the append-only version history, oldest first."""
    with store.locked() as conn:
        rows = conn.execute(
            "SELECT version, status, note, evidence_count, actor, created_at"
            " FROM corpus_hypothesis_versions WHERE hypothesis_id = ? ORDER BY version",
            (hypothesis_id,),
        ).fetchall()
    return [
        {
            "version": int(row["version"]),
            "status": row["status"],
            "note": row["note"],
            "evidence_count": int(row["evidence_count"]),
            "actor": row["actor"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def evidence_of(store: LiseStore, hypothesis_id: str) -> list[dict[str, Any]]:
    """Render the evidence edges of a hypothesis with their citation data."""
    corpus = _corpus(store)
    result: list[dict[str, Any]] = []
    for link in corpus.links_of(hypothesis_id):
        if link.rel not in EVIDENCE_RELATIONS:
            continue
        claim = corpus.get(link.dst_id)
        claim_payload = claim.payload if claim is not None and claim.kind == "claim" else {}
        paper_id = claim_payload.get("paper_id")
        paper = corpus.get(paper_id) if isinstance(paper_id, str) else None
        paper_payload = paper.payload if paper is not None and paper.kind == "paper" else {}
        result.append(
            {
                "claim_id": link.dst_id,
                "relation": link.rel,
                "confidence": link.confidence,
                "reviewer_id": link.reviewer_id,
                "created_at": link.created_at,
                "citation_token": claim_payload.get("citation_token"),
                "paper_id": paper_id,
                "paper_title": paper_payload.get("title"),
                "locator": claim_payload.get("locator"),
                "quote_offsets": claim_payload.get("quote_offsets"),
                "is_retracted": paper_payload.get("is_retracted"),
            }
        )
    return result


def citecheck(store: LiseStore, hypothesis_id: str) -> CiteCheck:
    """Check that every evidence edge still resolves to a citable claim."""
    evidence = evidence_of(store, hypothesis_id)
    problems: list[str] = []
    if not evidence:
        problems.append("the hypothesis cites no evidence")
    corpus = _corpus(store)
    for item in evidence:
        claim_id = str(item["claim_id"])
        claim = corpus.get(claim_id)
        if claim is None or claim.kind != "claim":
            problems.append(f"evidence {claim_id} does not exist")
            continue
        paper_id = item["paper_id"]
        paper = corpus.get(paper_id) if isinstance(paper_id, str) else None
        if paper is None or paper.kind != "paper":
            problems.append(f"evidence {claim_id} cites unknown paper {paper_id}")
            continue
        if paper.payload.get("is_retracted"):
            problems.append(f"evidence {claim_id} cites retracted paper {paper_id}")
        if not item["citation_token"]:
            problems.append(f"evidence {claim_id} has no citation token")
        if not item["quote_offsets"]:
            problems.append(f"evidence {claim_id} has no quote offsets")
    return CiteCheck(
        hypothesis_id=hypothesis_id,
        ok=not problems,
        problems=tuple(problems),
        evidence=tuple(evidence),
    )


def list_entities(
    store: LiseStore,
    *,
    session_id: str | None = None,
    topic_id: str | None = None,
    kind: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List the latest matching entities as plain dictionaries."""
    corpus = _corpus(store)
    if topic_id is not None:
        entities = corpus.by_topic(topic_id, kind=kind)
    elif session_id is not None:
        entities = [e for e in corpus.by_session(session_id) if kind is None or e.kind == kind]
    else:
        entities = corpus.search("", kind=kind, limit=limit)
    if topic_id is not None or session_id is not None:
        entities = entities[-limit:] if limit > 0 else []
    return [
        {
            "id": entity.id,
            "kind": entity.kind,
            "topic_id": entity.topic_id,
            "session_id": entity.session_id,
            "created_at": entity.created_at,
            "payload": entity.payload,
        }
        for entity in entities
    ]
