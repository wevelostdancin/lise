"""One hypothesis, one report: evidence, contradictions, falsification, citations.

The report composes what the corpus already knows and writes nothing. It never
calls a model: the falsification block is the output of `lise.falsify` passed in
by the caller, and the citation block is `lise.check`'s verdict, so the report
cannot claim more than its inputs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from lise.kernel import LiseStore
from lise.models import ValidationError
from lise.resolve import contradiction_matrix
from lise.service import citecheck

__all__ = ["investigate", "render_markdown"]

_MAX_EXAMPLES = 3


def _claim_ref(store: LiseStore, claim_id: str, fallback: Mapping[str, Any]) -> dict[str, Any]:
    entity = store.corpus().get(claim_id)
    payload = entity.payload if entity is not None else {}
    return {
        "claim_id": claim_id,
        "citation_token": str(payload.get("citation_token") or ""),
        "text": str(payload.get("text") or fallback.get("text") or ""),
        "relation": str(fallback.get("relation") or ""),
        "paper_id": payload.get("paper_id"),
    }


def _falsification_block(value: object) -> dict[str, Any] | None:
    """Validate the `lise.falsify` output that the caller passes in."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValidationError("falsification must be an object")
    test = value.get("test")
    if not isinstance(test, str) or not test.strip():
        raise ValidationError("falsification needs a non-empty test")
    limitation = value.get("limitation")
    if limitation is not None and (not isinstance(limitation, str) or not limitation.strip()):
        raise ValidationError("falsification limitation must be a string or null")
    raw = value.get("counterexamples", [])
    if not isinstance(raw, (list, tuple)):
        raise ValidationError("falsification counterexamples must be a list")
    examples: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValidationError("a falsification counterexample must be an object")
        claim_id = item.get("claim_id")
        justification = item.get("justification")
        if not isinstance(claim_id, str) or not claim_id:
            raise ValidationError("a falsification counterexample needs a claim_id")
        if not isinstance(justification, str) or not justification.strip():
            raise ValidationError("a falsification counterexample needs a justification")
        examples.append(
            {
                "claim_id": claim_id,
                "citation_token": str(item.get("citation_token") or ""),
                "text": str(item.get("text") or ""),
                "relation": str(item.get("relation") or ""),
                "justification": justification.strip(),
            }
        )
    return {
        "counterexamples": examples,
        "limitation": limitation.strip() if isinstance(limitation, str) else None,
        "test": test.strip(),
    }


def investigate(
    store: LiseStore,
    hypothesis_id: str,
    *,
    falsification: object | None = None,
    artifact_store: Any | None = None,
    require_artifact: bool = True,
) -> dict[str, Any]:
    """Assemble the report of one hypothesis; never write and never call a model."""
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None:
        raise ValidationError(f"investigate: unknown hypothesis {hypothesis_id!r}")
    if hypothesis.kind != "hypothesis":
        raise ValidationError(f"investigate: {hypothesis_id!r} is not a hypothesis")

    matrix = contradiction_matrix(store, hypothesis_id)
    by_id = {claim["claim_id"]: claim for claim in matrix["claims"]}
    relations = Counter(str(claim["relation"]) for claim in matrix["claims"])
    papers = {str(claim["paper_id"]) for claim in matrix["claims"] if claim.get("paper_id")}
    contradictions = [
        {
            "a": _claim_ref(store, pair["a"], by_id[pair["a"]]),
            "b": _claim_ref(store, pair["b"], by_id[pair["b"]]),
            "reason": pair["reason"],
        }
        for pair in matrix["pairs"]
        if pair["verdict"] == "contradiction"
    ]
    scope = sorted(
        (pair for pair in matrix["pairs"] if pair["verdict"] == "scope_difference"),
        key=lambda pair: (len(pair["differs"]), pair["reason"]),
    )
    check = citecheck(
        store,
        hypothesis_id,
        artifact_store=artifact_store,
        require_artifact=require_artifact,
    )
    cited = {str(item["claim_id"]) for item in check.evidence}
    return {
        "hypothesis_id": hypothesis_id,
        "hypothesis": str(hypothesis.payload.get("text") or ""),
        "status": str(hypothesis.payload.get("status") or ""),
        "evidence": {
            "claims": len(matrix["claims"]),
            "papers": len(papers),
            "relations": dict(sorted(relations.items())),
        },
        "matrix": dict(matrix["summary"]),
        "contradictions": contradictions,
        "scope_differences": {
            "count": len(scope),
            "examples": [
                {"differs": list(pair["differs"]), "reason": pair["reason"]}
                for pair in scope[:_MAX_EXAMPLES]
            ],
        },
        "falsification": _falsification_block(falsification),
        "citations": {
            "ok": check.ok,
            "claims": len(cited),
            "problems": list(check.problems),
        },
    }


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render one report as Markdown: plain text a researcher can read."""
    evidence = report["evidence"]
    relations = ", ".join(f"{value} {key}" for key, value in evidence["relations"].items())
    lines = [
        f"# {report['hypothesis']}",
        "",
        f"Status: {report['status'] or 'unknown'} · evidence: {evidence['claims']} claims"
        f" from {evidence['papers']} paper{'s' if evidence['papers'] != 1 else ''}"
        f" ({relations or 'none'})",
        "",
        f"## Contradictions ({len(report['contradictions'])})",
        "",
    ]
    if not report["contradictions"]:
        lines.append("None: no pair of evidence claims disagrees under the same conditions.")
        lines.append("")
    for index, pair in enumerate(report["contradictions"], start=1):
        a, b = pair["a"], pair["b"]
        lines += [
            f"{index}. {a['relation']} `{a['citation_token']}` — {a['text']}",
            f"   {b['relation']} `{b['citation_token']}` — {b['text']}",
            f"   {pair['reason']}",
            "",
        ]
    scope = report["scope_differences"]
    lines += [f"## Scope differences ({scope['count']})", ""]
    if not scope["count"]:
        lines.append("None.")
    else:
        lines.append("The claims differ in conditions rather than direction; examples:")
        for example in scope["examples"]:
            lines.append(f"- {example['reason']}")
    lines += ["", "## Falsification", ""]
    falsification = report["falsification"]
    if falsification is None:
        lines.append("No falsification supplied; run `lise falsify` and pass its JSON here.")
    else:
        if not falsification["counterexamples"]:
            lines.append("No counterexample found in the corpus.")
        for item in falsification["counterexamples"]:
            lines += [
                f"Counterexample `{item['citation_token']}` — {item['text']}",
                f"Why: {item['justification']}",
                "",
            ]
        boundary = falsification["limitation"] or "no boundary stated"
        lines += [f"Boundary: {boundary}", "", f"Test: {falsification['test']}"]
    citations = report["citations"]
    lines += [
        "",
        f"## Citations ({citations['claims']} claims)",
        "",
        "citecheck: ok" if citations["ok"] else "citecheck: FAILED",
    ]
    for problem in citations["problems"]:
        lines.append(f"- {problem}")
    return "\n".join(lines) + "\n"
