"""Deterministic, offline quality measurements over an existing corpus.

Every function in this module reads rows that are already in the corpus (or
batches already on disk): no model, no network, no writes. Rates always carry
their numerator and denominator so an empty scope reports 0.0 instead of a
misleading percentage.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from lise.artifacts import ArtifactStore
from lise.kernel import LiseStore
from lise.models import (
    DIRECTIONAL_EVIDENCE_RELATIONS,
    PROMPT_FACET_KEYS,
    CorpusEntity,
    ValidationError,
    published_day,
)
from lise.score import GoldenCase, score_report
from lise.service import CITATION_OUTCOMES, citation_outcome

__all__ = [
    "ANSWER_STATES",
    "arena",
    "citation_fidelity",
    "retraction_free_rate",
    "temporal_holdout",
    "token_usage",
]

ANSWER_STATES: tuple[str, ...] = ("clean", "unchecked", "exposed")

_BUCKETS = ("pre_cutoff", "post_cutoff", "undated")


def _rate(numerator: int, denominator: int) -> dict[str, int | float]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": round(numerator / denominator, 4) if denominator else 0.0,
    }


def _cited_papers(store: LiseStore, claims: Sequence[CorpusEntity]) -> dict[str, CorpusEntity]:
    """Fetch every paper cited by these claims in one batched read."""
    paper_ids = [
        paper_id
        for claim in claims
        if isinstance(paper_id := claim.payload.get("paper_id"), str) and paper_id
    ]
    return store.corpus().get_many(paper_ids)


def token_usage(store: LiseStore, run_ids: Sequence[str]) -> dict[str, Any]:
    """Sum the token usage recorded in the run manifests; price is never computed.

    A run the corpus does not hold is named in missing, never silently skipped:
    a total that quietly ignores a run is a wrong total. A run whose manifest
    carries no usage is named in without_usage, so a zero reads as absence, not
    as a free call. A repeated id counts once, because one run is one call.
    """
    detail: list[dict[str, Any]] = []
    missing: list[str] = []
    without_usage: list[str] = []
    cached = 0
    prompt_total = 0
    completion_total = 0
    for run_id in dict.fromkeys(run_ids):
        run = store.get_run(run_id)
        if run is None:
            missing.append(run_id)
            continue
        payload = run["payload"]
        data = payload if isinstance(payload, Mapping) else {}
        prompt = int(data.get("prompt_tokens") or 0)
        completion = int(data.get("completion_tokens") or 0)
        if prompt == 0 and completion == 0:
            without_usage.append(run_id)
        is_cached = data.get("cached") is True
        if is_cached:
            cached += 1
        prompt_total += prompt
        completion_total += completion
        detail.append(
            {
                "run_id": run_id,
                "model": run["model"],
                "prompt_version": run["prompt_version"],
                "paper_id": data.get("paper_id"),
                "cached": is_cached,
                "prompt_tokens": prompt,
                "completion_tokens": completion,
            }
        )
    return {
        "runs": len(dict.fromkeys(run_ids)),
        "found": len(detail),
        "missing": missing,
        "cached": cached,
        "without_usage": without_usage,
        "prompt_tokens": prompt_total,
        "completion_tokens": completion_total,
        "total_tokens": prompt_total + completion_total,
        "detail": detail,
    }


def citation_fidelity(
    store: LiseStore,
    claims: Sequence[CorpusEntity],
    *,
    artifact_store: ArtifactStore | None = None,
    require_artifact: bool = True,
) -> dict[str, Any]:
    """How many claims survive the same citation verdict as lise check.

    The verdict is the same one `lise check` gives, including its default: a
    paper without an artifact cannot make its quotes verified. One batched paper
    read and one shared artifact cache keep this linear in papers, not in claims;
    a missing paper is an outcome, never an exception.
    """
    papers = _cited_papers(store, claims)
    text_cache: dict[str, tuple[str, str] | None] = {}
    outcomes = {key: 0 for key in CITATION_OUTCOMES}
    problems: list[dict[str, Any]] = []
    for claim in claims:
        paper_id = claim.payload.get("paper_id")
        paper = papers.get(paper_id) if isinstance(paper_id, str) else None
        outcome, why = citation_outcome(
            claim,
            paper,
            artifact_store=artifact_store,
            require_artifact=require_artifact,
            text_cache=text_cache,
        )
        outcomes[outcome] += 1
        if outcome != "verified":
            problems.append({"claim_id": claim.id, "outcome": outcome, "problems": list(why)})
    paper_ids = {
        paper_id
        for claim in claims
        if isinstance(paper_id := claim.payload.get("paper_id"), str) and paper_id
    }
    return {
        "claims": len(claims),
        "papers": len(paper_ids),
        "verified": _rate(outcomes["verified"], len(claims)),
        "outcomes": outcomes,
        "problems": problems,
    }


def retraction_free_rate(
    store: LiseStore,
    hypotheses: Sequence[CorpusEntity],
) -> dict[str, Any]:
    """Classify each hypothesis with evidence as clean, unchecked or exposed.

    A paper is clean only when its record says it is not retracted and that
    someone actually checked; no check is unchecked, never clean. Any retracted
    citation exposes the answer, even when other citations are clean. A
    hypothesis without evidence is counted separately, not as a clean answer.
    """
    corpus = store.corpus()
    states = {key: 0 for key in ANSWER_STATES}
    unchecked_answers: list[dict[str, Any]] = []
    exposed_answers: list[dict[str, Any]] = []
    no_evidence = 0
    for hypothesis in hypotheses:
        links = [
            link
            for link in corpus.links_of(hypothesis.id)
            if link.rel in DIRECTIONAL_EVIDENCE_RELATIONS
        ]
        if not links:
            no_evidence += 1
            continue
        claims = corpus.get_many([link.dst_id for link in links])
        paper_ids: list[str] = []
        for claim in claims.values():
            if claim.kind != "claim":
                continue
            paper_id = claim.payload.get("paper_id")
            if isinstance(paper_id, str) and paper_id:
                paper_ids.append(paper_id)
        papers = corpus.get_many(paper_ids)
        cited: list[tuple[str, CorpusEntity | None]] = []
        for paper_id in dict.fromkeys(paper_ids):
            cited.append((paper_id, papers.get(paper_id)))
        retracted = [
            paper_id
            for paper_id, paper in cited
            if paper is not None and paper.payload.get("is_retracted")
        ]
        if retracted:
            states["exposed"] += 1
            exposed_answers.append({"hypothesis_id": hypothesis.id, "papers": retracted})
            continue
        unchecked = [
            paper_id
            for paper_id, paper in cited
            if paper is None or not paper.payload.get("retraction_checked_at")
        ]
        if unchecked:
            states["unchecked"] += 1
            unchecked_answers.append({"hypothesis_id": hypothesis.id, "papers": unchecked})
        else:
            states["clean"] += 1
    answers = len(hypotheses) - no_evidence
    return {
        "answers": answers,
        **states,
        "no_evidence": no_evidence,
        "share_without_retracted": _rate(states["clean"] + states["unchecked"], answers),
        "verified_clean_rate": _rate(states["clean"], answers),
        "exposed_answers": exposed_answers,
        "unchecked_answers": unchecked_answers,
    }


def temporal_holdout(
    store: LiseStore,
    claims: Sequence[CorpusEntity],
    *,
    cutoff: str,
) -> dict[str, Any]:
    """Split claims and their papers by publication day, exposing the leakage.

    Leakage is the share of the passed claims whose paper was published on or
    after the cutoff, so one late paper cited twice leaks twice. The cutoff is
    inclusive on the post side: a paper published on the cutoff day is
    post-cutoff. A paper with no usable publication day is undated, never
    silently placed before the cutoff.
    """
    if not isinstance(cutoff, str) or len(cutoff) != 10:
        raise ValidationError(f"cutoff must be an ISO date (YYYY-MM-DD): {cutoff!r}")
    try:
        date.fromisoformat(cutoff)
    except ValueError as exc:
        raise ValidationError(f"cutoff must be an ISO date (YYYY-MM-DD): {cutoff!r}") from exc

    papers = _cited_papers(store, claims)
    claim_counts = {key: 0 for key in _BUCKETS}
    paper_counts = {key: 0 for key in _BUCKETS}
    for claim in claims:
        paper_id = claim.payload.get("paper_id")
        paper = papers.get(paper_id) if isinstance(paper_id, str) else None
        day = published_day(paper.payload) if paper is not None else None
        if day is None:
            claim_counts["undated"] += 1
        elif day < cutoff:
            claim_counts["pre_cutoff"] += 1
        else:
            claim_counts["post_cutoff"] += 1
    for paper in papers.values():
        day = published_day(paper.payload)
        if day is None:
            paper_counts["undated"] += 1
        elif day < cutoff:
            paper_counts["pre_cutoff"] += 1
        else:
            paper_counts["post_cutoff"] += 1
    return {
        "cutoff": cutoff,
        "claims": claim_counts,
        "papers": paper_counts,
        "leakage": _rate(claim_counts["post_cutoff"], len(claims)),
    }


_TIE_EPSILON = 1e-4
_COUNTERS = ("correct", "wrong", "missed", "extra")


def _micro(facets: Mapping[str, Mapping[str, int | float]]) -> float:
    """Micro F1 over every facet value of one case or one whole run."""
    totals = {key: sum(int(item[key]) for item in facets.values()) for key in _COUNTERS}
    correct, wrong, missed, extra = (totals[key] for key in _COUNTERS)
    precision_denominator = correct + wrong + extra
    recall_denominator = correct + wrong + missed
    precision = correct / precision_denominator if precision_denominator else 0.0
    recall = correct / recall_denominator if recall_denominator else 0.0
    if not precision + recall:
        return 0.0
    return round(2 * precision * recall / (precision + recall), 4)


def _winner(score_a: float, score_b: float) -> str:
    if abs(score_a - score_b) <= _TIE_EPSILON:
        return "tie"
    return "a" if score_a > score_b else "b"


def arena(
    cases: Sequence[GoldenCase],
    runs: Mapping[str, Mapping[str, Sequence[Mapping[str, Any]]]],
    *,
    meta: Mapping[str, Mapping[str, Any]] | None = None,
    include_extra: bool = True,
    match_quotes: str = "exact",
) -> dict[str, Any]:
    """Compare runs on the golden set, charging each for the claims it skipped.

    Every run is scored in coverage mode, so emitting one perfect claim out of
    twenty cannot earn F1 = 1.0. Pairs are formed over the sorted run names;
    swapping two runs' productions mirrors every winner and negates every delta.
    """
    if not cases:
        raise ValidationError("arena needs at least one golden case")
    names = [case.name for case in cases]
    for name, production in runs.items():
        unknown = sorted(set(production) - set(names))
        if unknown:
            raise ValidationError(f"arena run {name!r} cites unknown case(s): {', '.join(unknown)}")

    reports: dict[str, dict[str, Any]] = {}
    for name, production in runs.items():
        report = score_report(
            cases,
            production,
            include_unmatched=True,
            include_extra=include_extra,
            match_quotes=match_quotes,
        )
        reports[name] = {
            "cases": {entry["name"]: _micro(entry["facets"]) for entry in report["cases"]},
            "case_claims": {entry["name"]: entry["claims"] for entry in report["cases"]},
            "claims": report["totals"]["claims"],
            "facets": {key: counts["f1"] for key, counts in report["totals"]["facets"].items()},
            # Where exact comparison says "wrong", the overlap says whether the
            # model paraphrased the finding or invented another one.
            "token_f1": {
                key: counts["token_f1"] for key, counts in report["totals"]["facets"].items()
            },
            "token_pairs": {
                key: counts["token_pairs"] for key, counts in report["totals"]["facets"].items()
            },
            "micro": _micro(report["totals"]["facets"]),
            "missing_cases": [case_name for case_name in names if case_name not in production],
            "meta": dict((meta or {}).get(name, {})),
        }

    pairs: list[dict[str, Any]] = []
    ordered = sorted(runs)
    for index, a in enumerate(ordered):
        for b in ordered[index + 1 :]:
            facets = {
                key: {
                    "a": reports[a]["facets"][key],
                    "b": reports[b]["facets"][key],
                    "winner": _winner(reports[a]["facets"][key], reports[b]["facets"][key]),
                }
                for key in sorted(PROMPT_FACET_KEYS)
            }
            by_case: dict[str, dict[str, Any]] = {}
            wins = {"a": 0, "b": 0, "tie": 0}
            for case_name in names:
                score_a = reports[a]["cases"][case_name]
                score_b = reports[b]["cases"][case_name]
                winner = _winner(score_a, score_b)
                by_case[case_name] = {
                    "a": score_a,
                    "b": score_b,
                    "winner": winner,
                    "claims": {
                        "a": reports[a]["case_claims"][case_name],
                        "b": reports[b]["case_claims"][case_name],
                    },
                }
                wins[winner] += 1
            score_a = reports[a]["micro"]
            score_b = reports[b]["micro"]
            pairs.append(
                {
                    "a": a,
                    "b": b,
                    "facets": facets,
                    "cases": by_case,
                    "wins": wins,
                    "micro": {
                        "a": score_a,
                        "b": score_b,
                        "winner": _winner(score_a, score_b),
                        "delta": round(score_a - score_b, 4),
                    },
                }
            )
    return {"cases": names, "runs": reports, "pairs": pairs}
