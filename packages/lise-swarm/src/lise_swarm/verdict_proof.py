"""VerdictProof: why two claims disagree, and on which axis.

A proof is not a sentence: it names both claims, the canonicalisation chain of
the axis values and the evidence tiers involved, so a reader can walk from a
matrix cell back to two quoted sentences.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from lise_ontology.grounder import OntologyGrounder
from lise_swarm.models import VerdictProof

__all__ = ["build_verdict_proofs"]

_AXIS_FACET = {
    "population": "system",
    "co_intervention": "intervention",
    "timepoint": "timepoint",
    "analysis_scope": "analysis_scope",
    "dosage": "dosage",
}


def _canonical(grounder: OntologyGrounder | None, value: str) -> tuple[str, str, str]:
    """(value, kind, curie-or-empty): the chain step for one facet value."""
    text = " ".join(value.split())
    if grounder is not None and text:
        result = grounder.ground(text)
        if result.status == "matched" and result.curie:
            return text, "curie", result.curie
        if result.status == "ambiguous":
            return text, "ambiguous", ",".join(result.candidates)
    return text, "text", ""


def build_verdict_proofs(
    delta: Mapping[str, Any],
    claims: Mapping[str, Mapping[str, Any]],
    grounder: OntologyGrounder | None = None,
) -> tuple[VerdictProof, ...]:
    """Build one proof per conflicting pair of the delta matrix."""
    proofs: list[VerdictProof] = []
    for pair in delta.get("pairs") or ():
        if not isinstance(pair, Mapping):
            continue
        if pair.get("verdict") not in ("contradiction", "conditional_divergence"):
            continue
        a_id = str(pair.get("a") or "")
        b_id = str(pair.get("b") or "")
        a_payload = claims.get(a_id, {})
        b_payload = claims.get(b_id, {})
        a_facets = a_payload.get("facets") or {}
        b_facets = b_payload.get("facets") or {}
        chain: list[tuple[str, str, str]] = []
        axes_value: dict[str, str] = {}
        for axis in pair.get("axes") or ():
            facet = _AXIS_FACET.get(str(axis), str(axis))
            a_value = str(a_facets.get(facet) or "")
            b_value = str(b_facets.get(facet) or "")
            if not a_value and not b_value:
                continue
            a_text, a_kind, a_curie = _canonical(grounder, a_value)
            b_text, b_kind, b_curie = _canonical(grounder, b_value)
            chain.append((f"{axis}:a", f"{a_kind}:{a_text}", a_curie))
            chain.append((f"{axis}:b", f"{b_kind}:{b_text}", b_curie))
            axes_value[str(axis)] = f"{a_value} | {b_value}"
        tiers = tuple(
            sorted(
                {
                    str(a_payload.get("evidence_tier") or "full_text"),
                    str(b_payload.get("evidence_tier") or "full_text"),
                }
            )
        )
        proofs.append(
            VerdictProof(
                a_citation=str(a_payload.get("citation_token") or a_id),
                b_citation=str(b_payload.get("citation_token") or b_id),
                verdict=str(pair.get("verdict")),
                axes=axes_value,
                chain=tuple(chain),
                evidence_tiers=tiers,
            )
        )
    return tuple(proofs)
