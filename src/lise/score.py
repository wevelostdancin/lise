"""Measure facet extraction against a labelled golden set.

A produced claim is matched to an expected one by its verbatim quote, and only
the facets either side actually claims are measured: a facet nobody annotated
says nothing about the extractor, and counting it as correct would let a model
that emits no facets score well.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from lise.models import PROMPT_FACET_KEYS, ValidationError, _facets

__all__ = [
    "FREE_FACETS",
    "GOLDEN_VERSION",
    "QUOTE_MATCH_MODES",
    "TOKEN_F1_THRESHOLD",
    "GoldenCase",
    "GoldenClaim",
    "load_golden",
    "score_case",
    "score_report",
]

GOLDEN_VERSION = 1

_COUNTERS = ("correct", "wrong", "missed", "extra")
#: "shared" is not a claim outcome of its own: it counts produced claims whose
#: quote repeats the evidence of an already matched claim (one sentence that
#: reports several biomarkers, or the same fact quoted twice). They are extra
#: rows of the batch but not extra findings, so the number is reported apart
#: instead of being folded into "extra".
_CLAIM_COUNTERS = ("expected", "matched", "missed", "extra", "shared")


@dataclass(frozen=True)
class GoldenClaim:
    """One labelled quote and its expected facets."""

    quote: str
    facets: Mapping[str, str]


@dataclass(frozen=True)
class GoldenCase:
    """The expected claims for one named paper."""

    name: str
    paper: str
    claims: tuple[GoldenClaim, ...]


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a non-empty string")
    return value.strip()


def _parse_claim(raw: object, index: int, source: str, case_index: int) -> GoldenClaim:
    label = f"{source}: cases[{case_index}].claims[{index}]"
    if not isinstance(raw, Mapping):
        raise ValidationError(f"{label} must be an object")
    quote = _text(raw.get("quote"), f"{label}.quote")
    try:
        facets = _facets(raw.get("facets"))
    except ValidationError as exc:
        raise ValidationError(f"{label}.facets: {exc}") from exc
    return GoldenClaim(quote=quote, facets=dict(facets) if facets else {})


def _parse_case(raw: object, index: int, source: str) -> GoldenCase:
    label = f"{source}: cases[{index}]"
    if not isinstance(raw, Mapping):
        raise ValidationError(f"{label} must be an object")
    name = _text(raw.get("name"), f"{label}.name")
    paper = raw.get("paper")
    if not isinstance(paper, str):
        raise ValidationError(f"{label}.paper must be a string")
    raw_claims = raw.get("claims")
    if not isinstance(raw_claims, (list, tuple)) or not raw_claims:
        raise ValidationError(f"{label}.claims must be a non-empty list")
    claims = tuple(
        _parse_claim(item, claim_index, source, index)
        for claim_index, item in enumerate(raw_claims)
    )
    return GoldenCase(name=name, paper=paper, claims=claims)


def load_golden(path: Path) -> tuple[GoldenCase, ...]:
    """Read and validate one version-1 golden JSON file."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"golden file {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"golden file {path}: {exc}") from exc
    source = f"golden file {path}"
    if not isinstance(data, Mapping):
        raise ValidationError(f"{source}: golden must be a JSON object")
    version = data.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != GOLDEN_VERSION:
        raise ValidationError(f"{source}: version must be {GOLDEN_VERSION}, got {version!r}")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, (list, tuple)) or not raw_cases:
        raise ValidationError(f"{source}: cases must be a non-empty list")
    cases = tuple(_parse_case(item, index, source) for index, item in enumerate(raw_cases))
    names = [case.name for case in cases]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if duplicated:
        raise ValidationError(f"{source}: duplicate case name(s) {', '.join(duplicated)}")
    for case in cases:
        if not case.paper:
            continue
        for claim in case.claims:
            if claim.quote.strip() not in case.paper:
                raise ValidationError(
                    f"{source}: case {case.name!r} quote is not a substring of its paper:"
                    f" {claim.quote.strip()[:60]!r}"
                )
    return cases


def _counters() -> dict[str, int]:
    return {key: 0 for key in _COUNTERS}


#: Free-text facets are compared token by token as well as exactly: "24 rats"
#: and "24 adult albino rats" are the same finding in different words, and an
#: exact comparison calls both a miss and an invention without saying which.
TOKEN_F1_THRESHOLD = 0.5
FREE_FACETS: frozenset[str] = frozenset(PROMPT_FACET_KEYS) - {
    "direction",
    "study_type",
    "outcome_class",
}


def _tokens(value: str) -> list[str]:
    """Casefold and split a facet value on everything that is not a word."""
    return [item for item in re.split(r"[^0-9a-z]+", value.casefold()) if item]


def token_f1(expected: str, produced: str) -> float:
    """Overlap F1 of two phrases, on casefolded alphanumeric tokens.

    Multiset overlap, so a repeated word counts twice; 0.0 when nothing is
    shared (an invention), 1.0 when the same words appear in another order (a
    paraphrase). Both sides empty is 1.0: two silences agree.
    """
    left, right = _tokens(expected), _tokens(produced)
    if not left or not right:
        return 0.0 if left or right else 1.0
    overlap = sum((Counter(left) & Counter(right)).values())
    if not overlap:
        return 0.0
    precision = overlap / len(right)
    recall = overlap / len(left)
    return 2 * precision * recall / (precision + recall)


#: How a produced quote is matched to a golden one. "exact" is the v0.11 rule;
#: "contains" accepts a longer or shorter span that contains the labelled one,
#: because a model may quote the surrounding sentence and still cite the fact.
#: "overlap" also accepts a different window over the same evidence: a real
#: paper repeats a result in the abstract, the results and the discussion, and a
#: gold label names one of those sentences while the model quotes another. It is
#: a reading of the same finding, not a second one, and it is reported next to
#: (never instead of) the stricter numbers.
QUOTE_MATCH_MODES: tuple[str, ...] = ("exact", "contains", "overlap")
#: A shared stretch of this many characters, and this share of the shorter
#: quote, is the same evidence quoted with another window.
_OVERLAP_CHARS = 40
_OVERLAP_SHARE = 0.6


def _longest_shared(left: str, right: str) -> int:
    """Length of the longest common substring of two quotes."""
    match = SequenceMatcher(None, left, right, autojunk=False).find_longest_match(
        0, len(left), 0, len(right)
    )
    return match.size


def _quotes_match(expected: str, produced: str, mode: str) -> bool:
    # An empty quote is not evidence of anything: without this guard the
    # containment branch would match it against the first golden claim.
    if not expected or not produced:
        return False
    if mode == "exact":
        return produced == expected
    if expected in produced or produced in expected:
        return True
    if mode != "overlap":
        return False
    longest = _longest_shared(expected, produced)
    return longest >= _OVERLAP_CHARS and longest >= _OVERLAP_SHARE * min(
        len(expected), len(produced)
    )


def golden_matches(
    case: GoldenCase,
    produced: Sequence[Mapping[str, Any]],
    *,
    match_quotes: str = "exact",
) -> tuple[bool, ...]:
    """For each golden claim, whether any produced quote matches it.

    Coverage asks a different question than scoring: one produced sentence may
    cover two golden claims that quote the same span, and a model that found a
    claim twice still found it. score_case keeps its one-to-one greedy match;
    this function deliberately does not consume a produced claim.
    """
    quotes = [
        str(candidate.get("quote") or "").strip()
        for candidate in produced
        if isinstance(candidate, Mapping)
    ]
    return tuple(
        any(
            quote and _quotes_match(expected.quote.strip(), quote, match_quotes) for quote in quotes
        )
        for expected in case.claims
    )


def score_case(
    case: GoldenCase,
    produced: Sequence[Mapping[str, Any]],
    *,
    include_unmatched: bool = False,
    include_extra: bool = True,
    match_quotes: str = "exact",
) -> dict[str, Any]:
    """Compare one produced batch against one golden case, consuming each claim once.

    Produced facets are expected already canonical (a claim body loaded from an
    extract batch); this function compares them as they are. By default only the
    claims both sides produced are measured. With include_unmatched the run is
    charged for the claims it missed; include_extra also charges it for the
    facets of claims it invented, which only makes sense when the golden set is
    exhaustive rather than a sample of a longer paper.
    """
    if match_quotes not in QUOTE_MATCH_MODES:
        raise ValidationError(
            f"unknown quote match mode {match_quotes!r}: expected one of {QUOTE_MATCH_MODES}"
        )
    facets = {key: _counters() for key in sorted(PROMPT_FACET_KEYS)}
    token_sums = {key: 0.0 for key in sorted(PROMPT_FACET_KEYS)}
    token_pairs = {key: 0 for key in sorted(PROMPT_FACET_KEYS)}
    #: The same overlap over every answered pair, correct ones counted as 1.0:
    #: the wrong-only mean cannot show that a model agrees with the label.
    token_all_sums = {key: 0.0 for key in sorted(PROMPT_FACET_KEYS)}
    token_all_pairs = {key: 0 for key in sorted(PROMPT_FACET_KEYS)}
    claims = {key: 0 for key in _CLAIM_COUNTERS}
    claims["expected"] = len(case.claims)
    used = [False] * len(produced)
    unmatched_expected: list[GoldenClaim] = []

    for expected in case.claims:
        quote = expected.quote.strip()
        match: Mapping[str, Any] | None = None
        for index, candidate in enumerate(produced):
            if used[index]:
                continue
            produced_quote = candidate.get("quote")
            if isinstance(produced_quote, str) and _quotes_match(
                quote, produced_quote.strip(), match_quotes
            ):
                match = candidate
                used[index] = True
                break
        if match is None:
            claims["missed"] += 1
            unmatched_expected.append(expected)
            continue
        claims["matched"] += 1
        produced_facets = match.get("facets")
        if not isinstance(produced_facets, Mapping):
            produced_facets = {}
        for key, counts in facets.items():
            expected_value = expected.facets.get(key)
            produced_value = produced_facets.get(key)
            if expected_value is None and produced_value is None:
                # Neither side claims this facet: nothing to measure, and
                # counting it as correct would let a silent model score well.
                continue
            if expected_value is None:
                outcome = "extra"
            elif produced_value is None:
                outcome = "missed"
            elif expected_value == produced_value:
                outcome = "correct"
                if key in FREE_FACETS:
                    token_all_sums[key] += 1.0
                    token_all_pairs[key] += 1
            else:
                outcome = "wrong"
                # Same finding in other words, or a different finding? The
                # exact counter cannot tell; the overlap can.
                if key in FREE_FACETS:
                    overlap = token_f1(expected_value, produced_value)
                    token_sums[key] += overlap
                    token_pairs[key] += 1
                    token_all_sums[key] += overlap
                    token_all_pairs[key] += 1
            counts[outcome] += 1

    claims["extra"] = len(produced) - used.count(True)
    matched_quotes = [
        str(candidate.get("quote") or "").strip()
        for index, candidate in enumerate(produced)
        if used[index]
    ]
    shared = 0
    for index, candidate in enumerate(produced):
        if used[index]:
            continue
        quote = str(candidate.get("quote") or "").strip()
        if quote and any(_quotes_match(matched, quote, match_quotes) for matched in matched_quotes):
            shared += 1
    claims["shared"] = shared
    if include_unmatched:
        for expected in unmatched_expected:
            for key in expected.facets:
                if key in facets:
                    facets[key]["missed"] += 1
        if include_extra:
            for index, candidate in enumerate(produced):
                if used[index]:
                    continue
                produced_facets = candidate.get("facets")
                if isinstance(produced_facets, Mapping):
                    for key in produced_facets:
                        if key in facets:
                            facets[key]["extra"] += 1
    token: dict[str, dict[str, float | int]] = {}
    for key in sorted(PROMPT_FACET_KEYS):
        pairs = token_pairs[key]
        all_pairs = token_all_pairs[key]
        token[key] = {
            "pairs": pairs,
            "mean": round(token_sums[key] / pairs, 4) if pairs else 0.0,
            "all_pairs": all_pairs,
            "all_mean": round(token_all_sums[key] / all_pairs, 4) if all_pairs else 0.0,
        }
    return {"name": case.name, "claims": claims, "facets": facets, "token_f1": token}


def score_report(
    cases: Sequence[GoldenCase],
    produced: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    include_unmatched: bool = False,
    include_extra: bool = True,
    match_quotes: str = "exact",
) -> dict[str, Any]:
    """Score every case and sum its counters into zero-safe per-facet rates.

    The default measures only claims both sides produced; coverage mode also
    charges the run for claims it never produced, and for the facets of claims
    it invented unless include_extra is false.
    """
    reports = [
        score_case(
            case,
            produced.get(case.name, ()),
            include_unmatched=include_unmatched,
            include_extra=include_extra,
            match_quotes=match_quotes,
        )
        for case in cases
    ]
    claims = {key: sum(report["claims"][key] for report in reports) for key in _CLAIM_COUNTERS}
    totals = {key: _counters() for key in sorted(PROMPT_FACET_KEYS)}
    token_sums = {key: 0.0 for key in sorted(PROMPT_FACET_KEYS)}
    token_pairs = {key: 0 for key in sorted(PROMPT_FACET_KEYS)}
    token_all_sums = {key: 0.0 for key in sorted(PROMPT_FACET_KEYS)}
    token_all_pairs = {key: 0 for key in sorted(PROMPT_FACET_KEYS)}
    for report in reports:
        for key, counts in report["facets"].items():
            for outcome in _COUNTERS:
                totals[key][outcome] += counts[outcome]
        for key, token in report.get("token_f1", {}).items():
            pairs = int(token["pairs"])
            token_sums[key] += float(token["mean"]) * pairs
            token_pairs[key] += pairs
            all_pairs = int(token.get("all_pairs") or 0)
            token_all_sums[key] += float(token.get("all_mean") or 0.0) * all_pairs
            token_all_pairs[key] += all_pairs

    facets: dict[str, dict[str, float | int]] = {}
    for key, counts in totals.items():
        correct, wrong, missed, extra = (counts[name] for name in _COUNTERS)
        precision_denominator = correct + wrong + extra
        recall_denominator = correct + wrong + missed
        precision = correct / precision_denominator if precision_denominator else 0.0
        recall = correct / recall_denominator if recall_denominator else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        # Silence and invention are different failures: a model that stays
        # quiet is incomplete, a model that guesses is wrong. One blended F1
        # would reward guessing, so the rates are reported apart.
        answered = correct + wrong
        answered_accuracy = correct / answered if answered else 0.0
        silence_rate = missed / recall_denominator if recall_denominator else 0.0
        hallucination_rate = (
            (wrong + extra) / precision_denominator if precision_denominator else 0.0
        )
        facets[key] = {
            **counts,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "answered_accuracy": round(answered_accuracy, 4),
            "silence_rate": round(silence_rate, 4),
            "hallucination_rate": round(hallucination_rate, 4),
            # Overlap of the wording where exact comparison said "wrong".
            "token_f1": round(token_sums[key] / token_pairs[key], 4) if token_pairs[key] else 0.0,
            "token_pairs": token_pairs[key],
            # The same overlap over every answered pair, correct counted as 1.0.
            "token_all_f1": (
                round(token_all_sums[key] / token_all_pairs[key], 4)
                if token_all_pairs[key]
                else 0.0
            ),
            "token_all_pairs": token_all_pairs[key],
        }
    return {"cases": reports, "totals": {"claims": claims, "facets": facets}}
