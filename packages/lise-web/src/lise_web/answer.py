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
    """
    pairs = [pair for pair in matrix.get("pairs") or () if isinstance(pair, Mapping)]
    refs = _claim_refs(matrix)
    tiers = dict(matrix.get("tiers") or {})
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
        "conflicts": int((matrix.get("summary") or {}).get("pairs") or len(pairs)),
        "nulls": len(nulls),
        "risks": len(flags),
    }
    coverage = {
        "identified": int(funnel.get("identified") or 0),
        "screened": int(funnel.get("screened") or 0),
        "eligible": int(funnel.get("eligible") or 0),
        "included": int(funnel.get("included") or 0),
        "full_text_claims": int(tiers.get("full_text") or 0),
        "abstract_claims": int(tiers.get("abstract") or 0),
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
        for flag in sorted(flags, key=lambda item: str(item.get("summary") or "")):
            lines.append(
                f"- {_flat(flag.get('severity'))} {_flat(flag.get('kind'))}: "
                f"{_flat(flag.get('summary'))} "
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
                f"{_flat(item.get('claim_id')) or 'the hypothesis'}: "
                f"{_flat(item.get('justification')).rstrip('.')}."
            )
        limitation = _flat(falsification.get("limitation")).rstrip(".")
        lines.append(
            f"- {int(bool(limitation))} falsifier-declared limitation(s): {limitation or 'none'}."
        )
        decisive = _flat(falsification.get("test")).rstrip(".")
        lines.append(f"- {int(bool(decisive))} decisive test(s): {decisive or 'none'}.")
    else:
        lines.append("- 0 falsifier counterexamples (falsification unavailable).")
    for warning in warnings:
        lines.append(f"- 1 run warning: {_flat(warning.get('message'))}.")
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
    """Rank corpus entities by FTS5 bm25; an empty token set matches nothing."""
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
