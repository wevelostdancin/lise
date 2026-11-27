"""A read-only verdict matrix over the evidence of one hypothesis.

A pair of claims can disagree because the evidence points in opposite
directions, because it was gathered under different conditions, or because one
edge was closed before the other was asserted. Another pair simply cannot be
judged: a missing facet is reported, never filled in with a default. This
module names those cases; it does not write a verdict back to the corpus.
"""

from __future__ import annotations

from collections.abc import Mapping
from itertools import combinations
from typing import Any

from lise.kernel import LiseStore
from lise.models import EVIDENCE_RELATIONS, FACET_KEYS, CorpusEntity, ValidationError
from lise.store import Link

__all__ = ["contradiction_matrix"]

_DIRECTION = "direction"
#: Facets whose difference explains a disagreement. sample_size is reported but
#: does not turn a pair into a scope difference on its own: it changes power,
#: not the conditions of the effect.
_COMPARABLE_FACETS = frozenset({"system", "intervention", "outcome", "study_type"})
#: A verdict needs these. An unknown condition is never guessed, so a missing
#: one is "insufficient_scope" rather than a contradiction.
_REQUIRED_FACETS = frozenset({"system", "intervention", "outcome", _DIRECTION, "study_type"})
_NEUTRAL = "neutral"
_VERDICTS = (
    "contradiction",
    "scope_difference",
    "supersession",
    "insufficient_scope",
    "agree",
)


def _claim_entry(link: Link, entity: CorpusEntity) -> dict[str, Any]:
    """Render one evidence edge and the claim it names."""
    payload = entity.payload
    raw_facets = payload.get("facets")
    facets: dict[str, str] = dict(raw_facets) if isinstance(raw_facets, Mapping) else {}
    paper_id = payload.get("paper_id")
    return {
        "claim_id": entity.id,
        "paper_id": paper_id if isinstance(paper_id, str) else None,
        "relation": link.rel,
        "confidence": link.confidence,
        "valid_from": link.valid_from,
        "valid_to": link.valid_to,
        "facets": facets,
        "missing_facets": sorted(FACET_KEYS - set(facets)),
    }


def _classify(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Classify one unordered pair, stopping at the first rule that applies."""
    verdict = ""
    differs: list[str] = []
    reason = ""

    if a["relation"] == b["relation"] or _NEUTRAL in (a["relation"], b["relation"]):
        verdict = "agree"
        reason = (
            f"both edges are {a['relation']}"
            if a["relation"] == b["relation"]
            else "neutral evidence does not oppose a claim"
        )
    elif (a["valid_to"] is None) != (b["valid_to"] is None):
        closed, open_edge = (a, b) if a["valid_to"] is not None else (b, a)
        closed_from, open_from = closed["valid_from"], open_edge["valid_from"]
        if closed_from is not None and open_from is not None and closed_from < open_from:
            verdict = "supersession"
            reason = (
                f"earlier {closed_from} edge closed on {closed['valid_to']}"
                f" before the open {open_from} edge"
            )

    if not verdict:
        a_facets, b_facets = a["facets"], b["facets"]
        differs = sorted(
            key
            for key in _COMPARABLE_FACETS
            if key in a_facets and key in b_facets and a_facets[key] != b_facets[key]
        )
        if differs:
            verdict = "scope_difference"
            if len(differs) == 1:
                key = differs[0]
                reason = f"{key} differs: {a_facets[key]} vs {b_facets[key]}"
            else:
                reason = f"facets differ: {', '.join(differs)}"
        else:
            missing = sorted(
                (_REQUIRED_FACETS & set(a["missing_facets"]))
                | (_REQUIRED_FACETS & set(b["missing_facets"]))
            )
            if missing:
                verdict = "insufficient_scope"
                reason = f"missing facets: {', '.join(missing)}"
            else:
                verdict = "contradiction"
                if a_facets[_DIRECTION] == b_facets[_DIRECTION]:
                    reason = (
                        f"same conditions, opposite evidence: {a['relation']} vs {b['relation']}"
                    )
                else:
                    reason = (
                        "same conditions, direction"
                        f" {a_facets[_DIRECTION]} vs {b_facets[_DIRECTION]}"
                    )

    return {
        "a": a["claim_id"],
        "b": b["claim_id"],
        "verdict": verdict,
        "differs": differs,
        "reason": reason,
    }


def contradiction_matrix(store: LiseStore, hypothesis_id: str) -> dict[str, Any]:
    """Return the sorted claim list, every pair verdict and a complete summary.

    Unknown ids and ids of other kinds are refused: an empty matrix is not a
    finding. Only evidence edges are read, and nothing here writes to the store.
    """
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None:
        raise ValidationError(f"contradiction_matrix: unknown hypothesis {hypothesis_id!r}")
    if hypothesis.kind != "hypothesis":
        raise ValidationError(f"contradiction_matrix: {hypothesis_id!r} is not a hypothesis")

    evidence = [link for link in corpus.links_of(hypothesis_id) if link.rel in EVIDENCE_RELATIONS]
    entities = corpus.get_many([link.dst_id for link in evidence])
    claims: list[dict[str, Any]] = []
    for link in evidence:
        entity = entities.get(link.dst_id)
        if entity is None or entity.kind != "claim":
            raise ValidationError(f"contradiction_matrix: evidence {link.dst_id!r} is not a claim")
        claims.append(_claim_entry(link, entity))
    claims.sort(key=lambda claim: claim["claim_id"])

    pairs = [_classify(a, b) for a, b in combinations(claims, 2)]
    pairs.sort(key=lambda pair: (pair["a"], pair["b"]))
    summary: dict[str, int] = {verdict: 0 for verdict in _VERDICTS}
    for pair in pairs:
        summary[pair["verdict"]] += 1

    return {
        "hypothesis_id": hypothesis_id,
        "claims": claims,
        "pairs": pairs,
        "summary": summary,
    }
