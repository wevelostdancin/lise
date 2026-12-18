"""Structural hypothesis candidates from the verified corpus, without a model.

Three lenses are deterministic: cross-paper disagreements from resolve.corpus_conflicts,
empty cells in the facet grid, and replicated no-effect results. Novelty is not
quality: every candidate carries a testable comparison, a cost ordinal, prior
plausibility from support, and the raw components of its score so a reader can
recompute the rank by hand. The conflict scan is a screen with limited recall;
its limitations are carried on each candidate, never hidden.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from lise.kernel import LiseStore
from lise.matching import match_form
from lise.models import OUTCOME_CLASSES, REQUIRED_FACETS
from lise.resolve import corpus_conflicts, split_condition
from lise.service import create_hypothesis

__all__ = [
    "CANDIDATE_ALGORITHM",
    "CANDIDATE_KINDS",
    "dedupe_key",
    "ensure_candidate",
    "generate_candidates",
    "materialize_candidates",
]

CANDIDATE_KINDS = ("contradiction", "empty_cell", "negative_result")
CANDIDATE_ALGORITHM = "lise.hypotheses/1"

_KIND_RANK = {"contradiction": 0, "negative_result": 1, "empty_cell": 2}
_TESTABILITY = {"contradiction": 1.0, "negative_result": 0.8, "empty_cell": 0.6}
_COST_ORDINAL = {
    "in_vitro": 1,
    "ex_vivo": 2,
    "modeling": 3,
    "observational": 3,
    "in_vivo": 4,
    "case_report": 4,
    "rct": 5,
    "meta_analysis": 6,
    "review": 6,
}
_COST_LABEL = {
    1: "in_vitro",
    2: "ex_vivo",
    3: "model",
    4: "animal",
    5: "trial",
    6: "synthesis",
}
_WEIGHTS = {"testability": 0.45, "cost": 0.25, "plausibility": 0.30}
_CONFLICT_LIMITATION = (
    "The conflict scan is a screen with limited recall; its extras need a hand check,"
    " not a gold set."
)
_TEXT_LIMITATION = "Arms and outcomes are text-normalized, not entity-resolved."
_EMPTY_LIMITATION = "An empty cell is absence in this corpus, not evidence of no effect."
_BIAS_LIMITATION = "Publication bias can hide or inflate no-effect results."


def _canonical(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _identity_subject(subject: Mapping[str, Any]) -> dict[str, Any]:
    """The stable part of a subject: axes are display, never identity."""
    return {key: value for key, value in subject.items() if key != "axes"}


def dedupe_key(candidate: Mapping[str, Any]) -> str:
    """Identity of a candidate: algorithm, kind and subject without axes."""
    payload = {
        "algorithm": CANDIDATE_ALGORITHM,
        "kind": candidate["kind"],
        "subject": _identity_subject(candidate["subject"]),
    }
    return "hypothesis:" + hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()[:32]


def _support(rows: Iterable[tuple[str, str | None]]) -> dict[str, Any]:
    by_claim: dict[str, str] = {}
    for claim_id, paper_id in rows:
        by_claim.setdefault(str(claim_id), paper_id or "")
    claims = sorted(
        ({"claim_id": claim_id, "paper_id": paper_id} for claim_id, paper_id in by_claim.items()),
        key=lambda row: row["claim_id"],
    )
    papers = sorted({row["paper_id"] for row in claims if row["paper_id"]})
    return {"claims": claims, "papers": papers, "count": len(claims)}


def _experiment_cost(study_type: str) -> dict[str, Any]:
    ordinal = _COST_ORDINAL.get(study_type, 3)
    return {
        "ordinal": ordinal,
        "label": _COST_LABEL[ordinal],
        "reason": f"Frozen cost table gives study type {study_type or 'unspecified'} ordinal {ordinal}.",
    }


def _raw(
    *,
    kind: str,
    text: str,
    subject: dict[str, Any],
    support: dict[str, Any],
    decisive_test: str,
    testability_reason: str,
    provenance_source: str,
    limitations: Sequence[str],
) -> dict[str, Any]:
    candidate: dict[str, Any] = {
        "dedupe_key": "",
        "kind": kind,
        "text": text,
        "subject": subject,
        "support": support,
        "testability": {
            "score": _TESTABILITY[kind],
            "decisive_test": decisive_test,
            "reason": testability_reason,
        },
        "experiment_cost": _experiment_cost(str(subject["study_type"])),
        "prior_plausibility": {
            "score": 0.0,
            "supported_claims": support["count"],
            "reason": "",
        },
        "components": {
            "testability": _TESTABILITY[kind],
            "cost": 0.0,
            "plausibility": 0.0,
            "weights": dict(_WEIGHTS),
            "weighted": {"testability": 0.0, "cost": 0.0, "plausibility": 0.0},
        },
        "score": 0.0,
        "provenance": {"source": provenance_source, "limitations": list(limitations)},
    }
    candidate["dedupe_key"] = dedupe_key(candidate)
    return candidate


def _rank(raw: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Compute prior plausibility and score, then sort deterministically."""
    maxima = {
        kind: max((c["support"]["count"] for c in raw if c["kind"] == kind), default=0)
        for kind in CANDIDATE_KINDS
    }
    ranked: list[dict[str, Any]] = []
    for candidate in raw:
        count = int(candidate["support"]["count"])
        plausibility = min(1.0, count / max(1, maxima[candidate["kind"]]))
        testability = float(candidate["testability"]["score"])
        cost = 1.0 - (int(candidate["experiment_cost"]["ordinal"]) - 1) / 5.0
        weighted = {
            "testability": _WEIGHTS["testability"] * testability,
            "cost": _WEIGHTS["cost"] * cost,
            "plausibility": _WEIGHTS["plausibility"] * plausibility,
        }
        row = dict(candidate)
        row["prior_plausibility"] = {
            "score": plausibility,
            "supported_claims": count,
            "reason": (
                f"{count} supporting claims out of at most {maxima[candidate['kind']]}"
                f" for {candidate['kind']} in this run."
            ),
        }
        row["components"] = {
            "testability": testability,
            "cost": cost,
            "plausibility": plausibility,
            "weights": dict(_WEIGHTS),
            "weighted": weighted,
        }
        row["score"] = round(sum(weighted.values()), 4)
        ranked.append(row)
    return sorted(
        ranked,
        key=lambda row: (-row["score"], _KIND_RANK[row["kind"]], row["dedupe_key"]),
    )


def _axis(facets: Mapping[str, Any]) -> tuple[str, str, str]:
    arm_text = split_condition(str(facets.get("intervention") or ""))[0]
    arm = match_form(arm_text) if arm_text else ""
    outcome_class = facets.get("outcome_class")
    outcome_text = str(facets.get("outcome") or "")
    outcome = (
        str(outcome_class)
        if isinstance(outcome_class, str) and outcome_class
        else (match_form(outcome_text) if outcome_text else "")
    )
    return arm, outcome, str(facets.get("study_type") or "")


def _contradictions(
    store: LiseStore, *, domain: str, topic_id: str | None, claim_limit: int | None
) -> tuple[list[dict[str, Any]], int]:
    scan = corpus_conflicts(store, domain=domain, topic_id=topic_id, limit=claim_limit)
    pairs = scan["pairs"]
    if not pairs:
        return [], int(scan["claims"])
    ids = sorted({pair[key] for pair in pairs for key in ("a", "b")})
    entities = store.corpus().get_many(ids)
    clusters: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for pair in pairs:
        left = entities.get(str(pair["a"]))
        if left is None:
            continue
        facets = left.payload.get("facets")
        if not isinstance(facets, Mapping):
            continue
        arm, outcome, study_type = _axis(facets)
        key = (domain, arm, outcome, study_type)
        cluster = clusters.setdefault(
            key,
            {
                "pairs": 0,
                "axes": set(),
                "claims": [],
                "papers": [],
                "conditional": False,
                "arm": arm,
                "outcome": outcome,
                "study_type": study_type,
            },
        )
        cluster["pairs"] += 1
        cluster["axes"].update(str(axis) for axis in pair.get("axes") or ())
        cluster["conditional"] = (
            cluster["conditional"] or pair.get("verdict") == "conditional_divergence"
        )
        papers = pair.get("papers") or (None, None)
        a_paper = papers[0] if len(papers) > 0 else None
        b_paper = papers[1] if len(papers) > 1 else None
        cluster["claims"].append((str(pair["a"]), a_paper))
        cluster["claims"].append((str(pair["b"]), b_paper))
        cluster["papers"].extend(paper for paper in (a_paper, b_paper) if isinstance(paper, str))

    out: list[dict[str, Any]] = []
    for key in sorted(clusters):
        cluster = clusters[key]
        axes = sorted(cluster["axes"])
        arm, outcome, study_type = cluster["arm"], cluster["outcome"], cluster["study_type"]
        papers = len(set(cluster["papers"]))
        text = (
            f"{arm} versus comparator on {outcome} in {study_type} studies: "
            f"{cluster['pairs']} cross-paper pairs across {papers} papers disagree."
        )
        if cluster["conditional"] and axes:
            decisive = (
                f"Run a {study_type} comparison of {arm} on {outcome}"
                f" while controlling {', '.join(axes)}."
            )
        else:
            decisive = (
                f"Run a {study_type} comparison of {arm} on {outcome}"
                " with matched population and design."
            )
        subject = {
            "domain": key[0],
            "arm": arm,
            "outcome": outcome,
            "outcome_class": outcome if outcome in OUTCOME_CLASSES else None,
            "study_type": study_type,
            "comparator": None,
            "axes": axes,
        }
        out.append(
            _raw(
                kind="contradiction",
                text=text,
                subject=subject,
                support=_support(cluster["claims"]),
                decisive_test=decisive,
                testability_reason="The disagreement names a concrete cross-paper comparison.",
                provenance_source="corpus_conflicts",
                limitations=(_CONFLICT_LIMITATION, _TEXT_LIMITATION),
            )
        )
    return out, int(scan["claims"])


def _grid_candidates(
    store: LiseStore,
    *,
    domain: str,
    topic_id: str | None,
    claim_limit: int | None,
    min_support: int,
    top_k_per_cell: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    corpus = store.corpus()
    ids = corpus.claim_ids_for_cluster(domain=domain, topic_id=topic_id, limit=claim_limit)
    claims = [entity for entity in corpus.get_many(ids).values() if entity is not None]
    arm_counts: dict[str, int] = {}
    outcome_counts: dict[str, int] = {}
    study_counts: dict[str, int] = {}
    arm_claims: dict[str, list[tuple[str, str | None]]] = {}
    negative: dict[tuple[str, str, str], list[tuple[str, str | None]]] = {}
    observed: set[tuple[str, str, str]] = set()
    for entity in claims:
        facets = entity.payload.get("facets")
        if not isinstance(facets, Mapping) or not set(facets) >= REQUIRED_FACETS:
            continue
        arm, outcome, study_type = _axis(facets)
        paper_id = entity.payload.get("paper_id")
        paper = paper_id if isinstance(paper_id, str) else None
        row = (entity.id, paper)
        arm_counts[arm] = arm_counts.get(arm, 0) + 1
        outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1
        study_counts[study_type] = study_counts.get(study_type, 0) + 1
        arm_claims.setdefault(arm, []).append(row)
        observed.add((arm, outcome, study_type))
        if str(facets.get("direction") or "") == "no_effect":
            negative.setdefault((arm, outcome, study_type), []).append(row)

    empty: list[dict[str, Any]] = []
    arms = sorted(arm for arm, count in arm_counts.items() if count >= min_support)
    outcomes = sorted(o for o, count in outcome_counts.items() if count >= min_support)
    studies = sorted(s for s, count in study_counts.items() if count >= min_support)
    by_cell: dict[tuple[str, str], list[str]] = {}
    for arm in arms:
        for outcome in outcomes:
            for study_type in studies:
                triple = (arm, outcome, study_type)
                if triple not in observed:
                    by_cell.setdefault((outcome, study_type), []).append(arm)
    for (outcome, study_type), cell_arms in sorted(by_cell.items()):
        kept = sorted(cell_arms, key=lambda arm: (-arm_counts[arm], arm))[:top_k_per_cell]
        for arm in kept:
            support = _support(arm_claims[arm])
            subject: dict[str, Any] = {
                "domain": domain,
                "arm": arm,
                "outcome": outcome,
                "outcome_class": outcome if outcome in OUTCOME_CLASSES else None,
                "study_type": study_type,
                "comparator": None,
                "axes": [],
            }
            empty.append(
                _raw(
                    kind="empty_cell",
                    text=(
                        f"No {study_type} study of {arm} on {outcome} in {domain};"
                        f" {support['count']} claims study {arm} elsewhere."
                    ),
                    subject=subject,
                    support=support,
                    decisive_test=(
                        f"Run a {study_type} study of {arm} on {outcome}"
                        " and compare it with the observed arms."
                    ),
                    testability_reason="The missing arm/outcome/design cell defines a direct comparison.",
                    provenance_source="claim_index",
                    limitations=(_TEXT_LIMITATION, _EMPTY_LIMITATION),
                )
            )

    negatives: list[dict[str, Any]] = []
    for (arm, outcome, study_type), rows in sorted(negative.items()):
        if len(rows) < min_support:
            continue
        subject = {
            "domain": domain,
            "arm": arm,
            "outcome": outcome,
            "outcome_class": outcome if outcome in OUTCOME_CLASSES else None,
            "study_type": study_type,
            "comparator": None,
            "axes": [],
        }
        negatives.append(
            _raw(
                kind="negative_result",
                text=(
                    f"Replicate or explain mechanistically the no-effect result for {arm}"
                    f" on {outcome} in {study_type} studies ({len(rows)} claims)."
                ),
                subject=subject,
                support=_support(rows),
                decisive_test=(
                    f"Replicate the {arm} comparison on {outcome} in {study_type}"
                    " with adequate power, then test a mechanism."
                ),
                testability_reason="A replicated no-effect result invites a powered replication.",
                provenance_source="claim_facets",
                limitations=(_BIAS_LIMITATION, _TEXT_LIMITATION),
            )
        )
    return empty, negatives, len(claims)


def generate_candidates(
    store: LiseStore,
    *,
    domain: str = "biomed",
    topic_id: str | None = None,
    claim_limit: int | None = None,
    min_support: int = 2,
    top_k_per_cell: int = 3,
    max_candidates: int = 100,
) -> dict[str, Any]:
    """Read the corpus and return ranked, testable structural hypotheses.

    The run cap uses per-kind reservation: each kind first takes up to
    max(1, max_candidates // len(CANDIDATE_KINDS)) of its top rows in global
    order, then the remaining slots are filled by global rank. Score-primary
    order is untouched; reservation keeps grounded disagreements from being
    crowded out entirely by cheap empty cells (novelty is not quality).
    """
    contradictions, conflict_claims = _contradictions(
        store, domain=domain, topic_id=topic_id, claim_limit=claim_limit
    )
    empty, negatives, grid_claims = _grid_candidates(
        store,
        domain=domain,
        topic_id=topic_id,
        claim_limit=claim_limit,
        min_support=min_support,
        top_k_per_cell=top_k_per_cell,
    )
    raw = [*contradictions, *negatives, *empty]
    generated = {
        "contradiction": len(contradictions),
        "empty_cell": len(empty),
        "negative_result": len(negatives),
    }
    ranked = _rank(raw)
    cap = max(0, int(max_candidates))
    quota = max(1, cap // len(CANDIDATE_KINDS)) if cap else 0
    chosen: set[str] = set()
    for kind in CANDIDATE_KINDS:
        taken = 0
        for row in ranked:
            if row["kind"] == kind and taken < quota:
                chosen.add(row["dedupe_key"])
                taken += 1
    remaining = cap - len(chosen)
    if remaining > 0:
        for row in ranked:
            if row["dedupe_key"] not in chosen:
                chosen.add(row["dedupe_key"])
                remaining -= 1
                if remaining == 0:
                    break
    emitted = [row for row in ranked if row["dedupe_key"] in chosen]
    emitted_counts = {
        kind: sum(1 for row in emitted if row["kind"] == kind) for kind in CANDIDATE_KINDS
    }
    counts = {"generated": generated, "emitted": emitted_counts, "total": len(emitted)}
    return {
        "candidates": emitted,
        "counts": counts,
        "scan": {
            "domain": domain,
            "topic_id": topic_id,
            "claims_scanned": max(conflict_claims, grid_claims),
            "min_support": min_support,
            "top_k_per_cell": top_k_per_cell,
            "max_candidates": max_candidates,
            "algorithm": CANDIDATE_ALGORITHM,
        },
    }


def ensure_candidate(
    store: LiseStore,
    candidate: Mapping[str, Any],
    *,
    session_id: str,
    topic_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Materialize one candidate at most once, keyed by its subject only."""
    key = dedupe_key(candidate)
    corpus = store.corpus()
    existing = corpus.find_by_dedupe_key(key)
    if existing is not None:
        return {"hypothesis_id": existing.id, "dedupe_key": key, "created": False}
    note = f"{CANDIDATE_ALGORITHM} {candidate['kind']} score={candidate['score']}"
    hypothesis_id = create_hypothesis(
        store,
        str(candidate["text"]),
        session_id=session_id,
        topic_id=topic_id,
        note=note,
        run_id=run_id,
        dedupe_key=key,
    )
    return {"hypothesis_id": hypothesis_id, "dedupe_key": key, "created": True}


def materialize_candidates(
    store: LiseStore,
    candidates: Iterable[Mapping[str, Any]],
    *,
    session_id: str,
    topic_id: str | None = None,
    run_id: str | None = None,
) -> list[dict[str, Any]]:
    """Ensure every candidate in input order; one row per candidate."""
    return [
        ensure_candidate(store, candidate, session_id=session_id, topic_id=topic_id, run_id=run_id)
        for candidate in candidates
    ]
