"""Deterministic answers and corpus search over verified read models only.

No model call and no new provenance arithmetic: the answer renders the same
matrix, funnel, falsifier and bio snapshots the other tabs serve, and quotes
only claim spans those read models already carry.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from lise.kernel import LiseStore

__all__ = ["answer_view", "search_view"]

_TOKEN = re.compile(r"\w+", re.UNICODE)
_NULL_DIRECTIONS = frozenset({"no_effect", "unclear"})

# Static SQL: the table is chosen from a fixed two-entry map, never from a
# request; the MATCH expression and the limit are bound parameters.
_CLAIM_SQL = """SELECT e.id AS id,
       json_extract(e.payload, '$.text') AS title,
       json_extract(e.payload, '$.quote') AS snippet,
       bm25(corpus_claims_fts) AS score
  FROM corpus_claims_fts
  JOIN corpus_entities AS e ON e.rowid = corpus_claims_fts.rowid
 WHERE corpus_claims_fts MATCH ?
 ORDER BY score, e.id
 LIMIT ?
"""
_PAPER_SQL = """SELECT e.id AS id,
       json_extract(e.payload, '$.title') AS title,
       json_extract(e.payload, '$.abstract') AS snippet,
       bm25(corpus_papers_fts, 4.0, 1.0) AS score
  FROM corpus_papers_fts
  JOIN corpus_entities AS e ON e.rowid = corpus_papers_fts.rowid
 WHERE corpus_papers_fts MATCH ?
 ORDER BY score, e.id
 LIMIT ?
"""
_SEARCH_SQL = {"claims": _CLAIM_SQL, "papers": _PAPER_SQL}


def _timestamp() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _flat(value: object) -> str:
    """One-line rendering of a read-model string, never a source of new facts."""
    return " ".join(str(value or "").split())


def _claim_refs(matrix: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    refs: dict[str, Mapping[str, Any]] = {}
    for pair in matrix.get("pairs") or ():
        if not isinstance(pair, Mapping):
            continue
        for side in ("a", "b"):
            ref = pair.get(side)
            if not isinstance(ref, Mapping):
                continue
            claim_id = str(ref.get("claim_id") or "")
            if claim_id:
                refs.setdefault(claim_id, ref)
    return [refs[claim_id] for claim_id in sorted(refs)]


def _quote(ref: Mapping[str, Any]) -> tuple[str, tuple[int, int]]:
    offsets = ref.get("quote_offsets") or (0, 0)
    return str(ref.get("quote") or ""), (int(offsets[0]), int(offsets[1]))


def answer_view(
    *,
    question: str,
    matrix: Mapping[str, Any],
    funnel: Mapping[str, Any],
    falsification: Mapping[str, Any],
    bio: Mapping[str, Any] | None,
    warnings: Sequence[Mapping[str, str]] = (),
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Build one citation-backed markdown answer from a run's verified views.

    Every factual line carries a claim id from the matrix or an explicit count;
    the citations list holds the exact quote spans the markdown refers to.
    `counts['conflicts']` is the number of contradictory/conditionally divergent
    pairs, split into `coverage['contradictions']` and
    `coverage['conditional_divergences']`; tier counts are unique claims, not
    pair sides.
    """
    pairs = [pair for pair in matrix.get("pairs") or () if isinstance(pair, Mapping)]
    refs = _claim_refs(matrix)
    # matrix.tiers counts pair *sides*; coverage counts unique claims by tier.
    tier_by_claim = {str(ref["claim_id"]): str(ref.get("evidence_tier") or "") for ref in refs}
    verdicts = dict(matrix.get("summary") or {})
    contradictions = int(verdicts.get("contradiction") or 0)
    divergences = int(verdicts.get("conditional_divergence") or 0)
    nulls = sorted(
        {
            str(ref["claim_id"])
            for ref in refs
            if str((ref.get("facets") or {}).get("direction") or "") in _NULL_DIRECTIONS
        }
    )
    flags = list(bio.get("flags") or ()) if bio is not None and bio.get("enabled") else []
    counts = {
        "confirmed": len(refs) - len(nulls),
        # Total conflict pairs: contradictions + conditional divergences; the
        # per-verdict split lives in coverage so counts keeps its four keys.
        "conflicts": contradictions + divergences,
        "nulls": len(nulls),
        "risks": len(flags),
    }
    coverage = {
        "identified": int(funnel.get("identified") or 0),
        "screened": int(funnel.get("screened") or 0),
        "eligible": int(funnel.get("eligible") or 0),
        "included": int(funnel.get("included") or 0),
        "full_text_claims": sum(1 for tier in tier_by_claim.values() if tier == "full_text"),
        "table_claims": sum(1 for tier in tier_by_claim.values() if tier == "table"),
        "supplement_claims": sum(1 for tier in tier_by_claim.values() if tier == "supplement"),
        "abstract_claims": sum(1 for tier in tier_by_claim.values() if tier == "abstract"),
        "contradictions": contradictions,
        "conditional_divergences": divergences,
        "compared_claims": len(refs),
    }
    citations = []
    for ref in refs:
        quote, offsets = _quote(ref)
        citations.append(
            {
                "claim_id": str(ref["claim_id"]),
                "paper_id": str((ref.get("paper") or {}).get("paper_id") or ""),
                "locator": str(ref.get("locator") or ""),
                "quote_offsets": list(offsets),
                "quote": quote,
            }
        )

    axes: dict[str, list[Mapping[str, Any]]] = {}
    for pair in pairs:
        names = [str(axis) for axis in pair.get("axes") or ()] or ["unclassified"]
        for name in names:
            axes.setdefault(name, []).append(pair)

    lines = ["# Answer", "", "## Question", "", f"> {_flat(question)}", "", "## Verdict", ""]
    lines.append(
        f"- Verdict: {counts['conflicts']} conflict pair(s) on {len(axes)} axis label(s); "
        f"{len(refs)} cited claim(s), {counts['nulls']} null result(s), "
        f"{counts['risks']} bio risk flag(s)."
    )
    lines.extend(
        [
            "",
            "## Counters",
            "",
            f"- confirmed: {counts['confirmed']} directional claim(s).",
            f"- conflicts: {counts['conflicts']} pair(s).",
            f"- nulls: {counts['nulls']} claim(s).",
            f"- risks: {counts['risks']} flag(s).",
            "",
            "## Conflicts by axis",
            "",
        ]
    )
    if axes:
        for axis in sorted(axes):
            for pair in axes[axis]:
                a, b = pair.get("a") or {}, pair.get("b") or {}
                a_quote, _ = _quote(a)
                b_quote, _ = _quote(b)
                lines.append(
                    f"- **{_flat(axis)}** · {_flat(pair.get('verdict'))}: "
                    f'"{_flat(a_quote)}" [{_flat(a.get("claim_id"))}]; '
                    f'"{_flat(b_quote)}" [{_flat(b.get("claim_id"))}].'
                )
    else:
        lines.append("- 0 conflicts across 0 axis labels.")

    lines.extend(["", "## Nulls", ""])
    if nulls:
        by_id = {str(ref["claim_id"]): ref for ref in refs}
        for claim_id in nulls:
            ref = by_id[claim_id]
            direction = _flat((ref.get("facets") or {}).get("direction"))
            quote, _ = _quote(ref)
            lines.append(f'- {direction}: "{_flat(quote)}" [{claim_id}].')
    else:
        lines.append(f"- 0 null results among {len(refs)} compared claims.")

    lines.extend(["", "## Transfer and off-target risks", ""])
    if flags:
        for index, flag in enumerate(
            sorted(flags, key=lambda item: str(item.get("summary") or "")), 1
        ):
            lines.append(
                f"- flag {index}/{counts['risks']}: {_flat(flag.get('severity'))} "
                f"{_flat(flag.get('kind'))}: {_flat(flag.get('summary'))} "
                f"({len(flag.get('supporting_claims') or ())} supporting claim(s))."
            )
    else:
        lines.append(
            "- 0 bio risk flags (bio snapshot unavailable)."
            if bio is None or not bio.get("enabled")
            else "- 0 bio risk flags."
        )

    lines.extend(["", "## What to read", ""])
    if citations:
        for citation in citations:
            lines.append(
                f"- [{citation['claim_id']}] {_flat(citation['locator'])} · "
                f'{citation["paper_id"]}: "{_flat(citation["quote"])}".'
            )
    else:
        lines.append("- 0 cited claims.")

    lines.extend(["", "## Limitations", ""])
    if falsification.get("available"):
        counterexamples = list(falsification.get("counterexamples") or ())
        for index, item in enumerate(counterexamples, 1):
            lines.append(
                f"- counterexample {index}/{len(counterexamples)} vs "
                f"[{_flat(item.get('claim_id'))}]: "
                f"{_flat(item.get('justification')).rstrip('.')}."
            )
        limitation = _flat(falsification.get("limitation")).rstrip(".")
        lines.append(
            f"- {int(bool(limitation))} falsifier-declared limitation(s): {limitation or 'none'}."
        )
        decisive = _flat(falsification.get("test")).rstrip(".")
        lines.append(
            f"- {int(bool(decisive))} decisive test(s) for {counts['conflicts']} "
            f"conflict pair(s): {decisive or 'none'}."
        )
    else:
        lines.append("- 0 falsifier counterexamples (falsification unavailable).")
    for index, warning in enumerate(warnings, 1):
        lines.append(
            f"- run warning {index}/{len(warnings)} for {coverage['included']} "
            f"included paper(s): {_flat(warning.get('message'))}."
        )
    lines.append(
        f"- {coverage['identified'] - coverage['included']} paper(s) outside the final "
        f"included pool of {coverage['included']}."
    )

    return {
        "format": "markdown",
        "markdown": "\n".join(lines).rstrip() + "\n",
        "citations": citations,
        "counts": counts,
        "coverage": coverage,
        "generated_at": generated_at or _timestamp(),
    }


def _match_expression(query: str) -> str:
    """Quote every token so FTS5 sees data, never operators or SQL."""
    return " AND ".join('"' + token.replace('"', '""') + '"' for token in _TOKEN.findall(query))


def search_view(store: LiseStore, query: str, kind: str, limit: int) -> dict[str, Any]:
    """Rank corpus entities by FTS5 bm25; an empty token set matches nothing.

    This is deliberately not `LiseStore.find_claims/find_papers`: those add
    corpus synonyms and an AND-then-OR fallback and return entities. The wire
    search uses a strict AND of the asked words, a stable id tie-break and an
    explicit score/snippet so the response is deterministic and kind-scoped.
    """
    expression = _match_expression(query)
    results: list[dict[str, Any]] = []
    if expression:
        # A malformed MATCH is a zero-result search, never a 500.
        try:
            with store.locked() as conn:
                rows = conn.execute(_SEARCH_SQL[kind], (expression, int(limit))).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for row in rows:
            results.append(
                {
                    "id": str(row["id"]),
                    "kind": kind,
                    "title": str(row["title"] or ""),
                    "snippet": str(row["snippet"] or ""),
                    "score": float(row["score"]),
                }
            )
    return {"query": query, "kind": kind, "results": results, "count": len(results)}
