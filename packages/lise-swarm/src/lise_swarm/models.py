"""Typed values the swarm exchanges: a query, a plan, events, the result.

There is no free-form message between the waves: a wave reads the corpus and
writes typed rows, the next wave reads those rows. Everything a caller needs to
audit a run is in these values or in the manifest they point at.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "EVENT_STAGES",
    "ResearchPlan",
    "ResearchQuery",
    "ResearchResult",
    "SpendSummary",
    "SwarmEvent",
    "VerdictProof",
    "ZoomReport",
]

#: The waves a caller can observe; the CLI and a future SSE stream share them.
EVENT_STAGES = ("wave_0_pool", "wave_1_abstract_map", "wave_2_deep_delta", "completed")


@dataclass(frozen=True)
class ResearchQuery:
    """One research question with its budget and temporal bounds."""

    question: str
    domain: str = "biomed"
    year_from: int | None = None
    year_to: int | None = None
    max_abstracts: int = 300
    max_fulltexts: int = 40
    token_budget: int = 500_000


@dataclass(frozen=True)
class ResearchPlan:
    """The deterministic plan fixed in the manifest before any model call."""

    question: str
    domain: str
    year_from: int | None
    year_to: int | None
    terms: tuple[str, ...]
    entities: tuple[str, ...]
    inclusion: tuple[str, ...]
    exclusion: tuple[str, ...]
    max_abstracts: int
    max_fulltexts: int
    token_budget: int


@dataclass(frozen=True)
class SwarmEvent:
    """One progress event; counters are typed, never prose."""

    stage: str
    message: str
    run_id: str = ""
    counters: Mapping[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "message": self.message,
            "run_id": self.run_id,
            "counters": dict(self.counters),
        }


@dataclass(frozen=True)
class SpendSummary:
    """What the run spent and what it refused."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    extractor_calls: int = 0
    resumed_papers: int = 0
    rejected_claims: int = 0
    refused_arms: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "extractor_calls": self.extractor_calls,
            "resumed_papers": self.resumed_papers,
            "rejected_claims": self.rejected_claims,
            "refused_arms": self.refused_arms,
        }


@dataclass(frozen=True)
class VerdictProof:
    """Why two claims disagree: citations, canonical chain and the split axes."""

    a_citation: str
    b_citation: str
    verdict: str
    axes: Mapping[str, str] = field(default_factory=dict)
    chain: tuple[tuple[str, str, str], ...] = ()
    evidence_tiers: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "a_citation": self.a_citation,
            "b_citation": self.b_citation,
            "verdict": self.verdict,
            "axes": dict(self.axes),
            "chain": [list(item) for item in self.chain],
            "evidence_tiers": list(self.evidence_tiers),
        }


@dataclass(frozen=True)
class ResearchResult:
    """Everything one run produced; replay rebuilds it from the manifest."""

    run_id: str
    plan: ResearchPlan
    prisma_summary: Mapping[str, int]
    delta_matrix: Mapping[str, Any]
    verdict_proofs: tuple[VerdictProof, ...]
    study_contexts: tuple[str, ...]
    falsification: Mapping[str, Any] | None
    spend_summary: SpendSummary
    manifest_sha256: str
    entities: int = 0
    mentions: int = 0
    entities_skipped: int = 0
    #: /2 pins the decision journal; a legacy /1 manifest is unpinned.
    pinned: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "plan": plan_to_dict(self.plan),
            "prisma_summary": dict(self.prisma_summary),
            "delta_matrix": dict(self.delta_matrix),
            "verdict_proofs": [proof.as_dict() for proof in self.verdict_proofs],
            "study_contexts": list(self.study_contexts),
            "falsification": None if self.falsification is None else dict(self.falsification),
            "spend_summary": self.spend_summary.as_dict(),
            "manifest_sha256": self.manifest_sha256,
            "entities": self.entities,
            "mentions": self.mentions,
            "entities_skipped": self.entities_skipped,
            "pinned": self.pinned,
        }


def plan_to_dict(plan: ResearchPlan) -> dict[str, Any]:
    return {
        "question": plan.question,
        "domain": plan.domain,
        "year_from": plan.year_from,
        "year_to": plan.year_to,
        "terms": list(plan.terms),
        "entities": list(plan.entities),
        "inclusion": list(plan.inclusion),
        "exclusion": list(plan.exclusion),
        "max_abstracts": plan.max_abstracts,
        "max_fulltexts": plan.max_fulltexts,
        "token_budget": plan.token_budget,
    }


def plan_from_dict(data: Mapping[str, Any]) -> ResearchPlan:
    return ResearchPlan(
        question=str(data["question"]),
        domain=str(data["domain"]),
        year_from=None if data.get("year_from") is None else int(data["year_from"]),
        year_to=None if data.get("year_to") is None else int(data["year_to"]),
        terms=tuple(str(item) for item in data.get("terms") or ()),
        entities=tuple(str(item) for item in data.get("entities") or ()),
        inclusion=tuple(str(item) for item in data.get("inclusion") or ()),
        exclusion=tuple(str(item) for item in data.get("exclusion") or ()),
        max_abstracts=(
            int(data["max_abstracts"]) if data.get("max_abstracts") is not None else 300
        ),
        max_fulltexts=(int(data["max_fulltexts"]) if data.get("max_fulltexts") is not None else 40),
        token_budget=(
            int(data["token_budget"]) if data.get("token_budget") is not None else 500_000
        ),
    )


@dataclass(frozen=True)
class ZoomReport:
    """What one follow-up Zoom-In pass over a finished run actually read."""

    run_id: str
    blocks: tuple[tuple[str, str], ...] = ()
    claims: int = 0
    rejected: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "blocks": [list(block) for block in self.blocks],
            "claims": self.claims,
            "rejected": self.rejected,
        }
