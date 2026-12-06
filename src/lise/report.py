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

__all__ = ["evidence_status", "investigate", "render_markdown"]

_MAX_EXAMPLES = 3


def _claim_ref(store: LiseStore, claim_id: str, fallback: Mapping[str, Any]) -> dict[str, Any]:
    entity = store.corpus().get(claim_id)
    payload = entity.payload if entity is not None else {}
    return {
        "claim_id": claim_id,
        "citation_token": str(payload.get("citation_token") or ""),
        "text": str(payload.get("text") or fallback.get("text") or ""),
        "relation": str(fallback.get("relation") or ""),
        "certainty": str(fallback.get("certainty") or "high"),
        "certainty_reasons": list(fallback.get("certainty_reasons") or ()),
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


def _status_block(recorded: str, check: Any, *, artifacts_checked: bool) -> dict[str, Any]:
    """The recorded verdict next to the one the evidence supports right now."""
    if not artifacts_checked:
        live = "unchecked"
    elif check.ok:
        live = "verified"
    else:
        live = "failed"
    return {
        "recorded": recorded,
        "live": live,
        "edges": len(check.evidence),
        "problems": len(check.problems),
        "artifacts_checked": artifacts_checked,
    }


def evidence_status(
    store: LiseStore,
    hypothesis_id: str,
    *,
    artifact_store: Any | None = None,
    require_artifact: bool = True,
) -> dict[str, Any]:
    """Compare the status a hypothesis carries with what its evidence verifies now.

    The status is a historical verdict and is never rewritten here: a hypothesis
    closed as supported stays supported even after an artifact drifts. Without
    an artifact store the live verdict is unchecked, not verified, because a
    quote nobody read against its text is not proof.
    """
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None or hypothesis.kind != "hypothesis":
        raise ValidationError(f"evidence_status: unknown hypothesis {hypothesis_id!r}")
    check = citecheck(
        store,
        hypothesis_id,
        artifact_store=artifact_store,
        require_artifact=require_artifact,
    )
    recorded = str(hypothesis.payload.get("status") or "")
    return _status_block(recorded, check, artifacts_checked=artifact_store is not None)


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
    divergences = [
        {
            "a": _claim_ref(store, pair["a"], by_id[pair["a"]]),
            "b": _claim_ref(store, pair["b"], by_id[pair["b"]]),
            "axes": list(pair["axes"]),
            "reason": pair["reason"],
        }
        for pair in matrix["pairs"]
        if pair["verdict"] == "conditional_divergence"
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
    status = str(hypothesis.payload.get("status") or "")
    certainty = Counter(str(claim.get("certainty") or "high") for claim in matrix["claims"])
    reasons = sorted(
        {reason for claim in matrix["claims"] for reason in claim.get("certainty_reasons", ())}
    )
    return {
        "hypothesis_id": hypothesis_id,
        "hypothesis": str(hypothesis.payload.get("text") or ""),
        "status": status,
        "evidence_status": _status_block(
            status, check, artifacts_checked=artifact_store is not None
        ),
        "evidence": {
            "claims": len(matrix["claims"]),
            "papers": len(papers),
            "relations": dict(sorted(relations.items())),
        },
        "matrix": dict(matrix["summary"]),
        "evidence_certainty": {
            "levels": dict(sorted(certainty.items())),
            "reasons": reasons,
        },
        "contradictions": contradictions,
        "conditional_divergences": divergences,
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


def _live_note(report: Mapping[str, Any]) -> str:
    """How the recorded status reads against the evidence that verifies now."""
    live = report.get("evidence_status")
    if not isinstance(live, Mapping):
        return ""
    note = f" · live: {live.get('live')}"
    if live.get("artifacts_checked") is False and live.get("live") == "unchecked":
        return note + " (artifacts not checked)"
    problems = int(live.get("problems") or 0)
    if live.get("live") == "failed" and problems:
        suffix = "problem" if problems == 1 else "problems"
        return f"{note} ({problems} {suffix})"
    return note


def _certainty_note(claim: Mapping[str, Any]) -> str:
    """How sure is this evidence row, and why was it downgraded?"""
    level = str(claim.get("certainty") or "high")
    reasons = list(claim.get("certainty_reasons") or ())
    return f"{level} ({', '.join(reasons)})" if reasons else level


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render one report as Markdown: plain text a researcher can read."""
    evidence = report["evidence"]
    relations = ", ".join(f"{value} {key}" for key, value in evidence["relations"].items())
    lines = [
        f"# {report['hypothesis']}",
        "",
        f"Status: {report['status'] or 'unknown'}{_live_note(report)} · evidence:"
        f" {evidence['claims']} claims"
        f" from {evidence['papers']} paper{'s' if evidence['papers'] != 1 else ''}"
        f" ({relations or 'none'})",
        "",
    ]
    certainty = report.get("evidence_certainty") or {}
    levels = ", ".join(
        f"{name}={count}" for name, count in sorted((certainty.get("levels") or {}).items())
    )
    reasons = ", ".join(certainty.get("reasons") or ())
    lines.append(f"Evidence certainty: {levels or 'none'}" + (f" ({reasons})" if reasons else ""))
    lines += [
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
            f"{index}. {a['relation']} [{_certainty_note(a)}]"
            f" `{a['citation_token']}` — {a['text']}",
            f"   {b['relation']} [{_certainty_note(b)}] `{b['citation_token']}` — {b['text']}",
            f"   {pair['reason']}",
            "",
        ]
    divergences = report.get("conditional_divergences", [])
    lines += [f"## Conditional divergences ({len(divergences)})", ""]
    if not divergences:
        lines.append("None: no pair disagrees and explains the difference by a condition.")
        lines.append("")
    for index, pair in enumerate(divergences, start=1):
        axes = ", ".join(pair["axes"]) or "none"
        a, b = pair["a"], pair["b"]
        lines += [
            f"{index}. {a['relation']} [{_certainty_note(a)}]"
            f" `{a['citation_token']}` — {a['text']}",
            f"   {b['relation']} [{_certainty_note(b)}] `{b['citation_token']}` — {b['text']}",
            f"   Explained by: {axes}. {pair['reason']}",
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
