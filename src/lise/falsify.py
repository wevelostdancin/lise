"""Try to falsify one hypothesis against the claims the corpus holds.

The contradiction matrix says when two claims disagree; this pass asks the
model to look for the evidence that would end the hypothesis: a counterexample
in the claims, the boundary the evidence already reveals, and one observation
that would settle the question. It reads the corpus and writes nothing: a
falsification is a question to a researcher, not a new edge.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lise.extractor import RESPONSE_FORMAT, SCHEMA_SHA256, ExtractionPrompt, RawExtraction
from lise.kernel import LiseStore
from lise.models import EVIDENCE_RELATIONS, ValidationError

__all__ = [
    "FALSIFICATION_PROMPT_VERSION",
    "FALSIFIER_SYSTEM_PROMPT",
    "FALSIFIER_USER_TEMPLATE",
    "Falsification",
    "FalsificationCall",
    "FalsifierClient",
    "build_falsifier_prompt",
    "falsify",
    "parse_falsification",
    "prepare_falsification",
    "report_falsification",
]

_SHAPE = (
    '{"counterexamples": [{"index": 0, "justification": "one sentence"}], '
    '"limitation": "the boundary of the hypothesis, or null", '
    '"test": "one observation that would refute the hypothesis"}'
)

FALSIFIER_SYSTEM_PROMPT = (
    "You are an adversarial reviewer of one hypothesis. You get the hypothesis and a "
    "numbered list of claims already extracted and quote-verified from papers: some "
    "are its evidence, some are candidates. Your job is to falsify the hypothesis, "
    "not to confirm it. Return exactly one JSON object shaped like "
    + _SHAPE
    + ". A counterexample is a claim whose result contradicts the hypothesis or "
    "reports no effect where the hypothesis predicts one; the single strongest one is "
    "enough, and an empty list is a valid answer. limitation is the boundary the "
    "evidence itself reveals (population, model, dose, design, time) in one sentence, "
    "or null when the evidence does not bound the hypothesis. test names the "
    "observation, comparison and outcome that would settle the question, in one "
    "sentence. Never invent a claim: index must be one of the claims shown, and a "
    "counterexample needs a one-sentence justification in your own words. Answer with "
    "JSON only, with no prose before or after it."
)

FALSIFIER_USER_TEMPLATE = "Hypothesis: {hypothesis}\nClaims:\n"

FALSIFICATION_PROMPT_VERSION = hashlib.sha256(
    (
        FALSIFIER_SYSTEM_PROMPT
        + "\n"
        + FALSIFIER_USER_TEMPLATE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]

_KEYS = frozenset({"counterexamples", "limitation", "test"})
_ITEM_KEYS = frozenset({"index", "justification"})


@dataclass(frozen=True)
class Counterexample:
    """One claim the model offers as a counterexample, with its reason."""

    claim_id: str
    justification: str


@dataclass(frozen=True)
class Falsification:
    """The model's answer: counterexamples, a boundary and a settling test."""

    counterexamples: tuple[Counterexample, ...]
    limitation: str | None
    test: str


class FalsifierClient(Protocol):
    """The same transport shape as the extractor; a fake is enough in tests."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...


def _claim_line(index: int, claim: Mapping[str, Any]) -> str:
    facets = ", ".join(
        f"{key}={value}" for key, value in sorted((claim.get("facets") or {}).items())
    )
    text = str(claim.get("text") or "").strip()
    quote = str(claim.get("quote") or "").strip()
    return f"[{index}] {text}\n    facets: {facets}\n    quote: {quote[:400]}"


def build_falsifier_prompt(
    hypothesis: str,
    claims: Sequence[Mapping[str, Any]],
) -> ExtractionPrompt:
    """Build the deterministic input of one falsification call."""
    asked = hypothesis.strip()
    if not asked:
        raise ValidationError("a falsification needs a non-empty hypothesis")
    if not claims:
        raise ValidationError("a falsification needs at least one claim")
    body = "\n".join(_claim_line(index, claim) for index, claim in enumerate(claims))
    user = FALSIFIER_USER_TEMPLATE.replace("{hypothesis}", asked) + body
    return ExtractionPrompt(
        paper_id="",
        artifact_sha256="",
        prompt_version=FALSIFICATION_PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=user,
        messages=(
            {"role": "system", "content": FALSIFIER_SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ),
        response_format=dict(RESPONSE_FORMAT),
    )


def parse_falsification(raw_json: str, claims: Sequence[Mapping[str, Any]]) -> Falsification:
    """Validate one answer against the claims that were shown.

    A hallucinated index, a duplicate, an unknown key, an empty justification or
    a missing test is a refusal: a falsification without a settling observation
    is an opinion.
    """
    try:
        data = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"falsification is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("falsification must be a JSON object")
    unknown = set(data) - _KEYS
    if unknown:
        raise ValidationError(f"unknown falsification key(s) {', '.join(sorted(unknown))}")

    test = data.get("test")
    if not isinstance(test, str) or not test.strip():
        raise ValidationError("a falsification needs a non-empty test")
    limitation = data.get("limitation")
    if limitation is not None and (not isinstance(limitation, str) or not limitation.strip()):
        raise ValidationError("limitation must be a non-empty string or null")

    items = data.get("counterexamples", [])
    if not isinstance(items, (list, tuple)):
        raise ValidationError("counterexamples must be a list")
    seen: set[int] = set()
    chosen: list[Counterexample] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValidationError("a counterexample must be an object")
        extra = set(item) - _ITEM_KEYS
        if extra:
            raise ValidationError(f"unknown counterexample field(s) {', '.join(sorted(extra))}")
        index = item.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("counterexample index must be an integer")
        if not 0 <= index < len(claims):
            raise ValidationError(f"index {index} is outside the {len(claims)} claims shown")
        if index in seen:
            raise ValidationError(f"claim {index} is named twice")
        justification = item.get("justification")
        if not isinstance(justification, str) or not justification.strip():
            raise ValidationError("a counterexample needs a justification")
        claim_id = str(claims[index].get("id") or "")
        if not claim_id:
            raise ValidationError("a counterexample claim has no id")
        seen.add(index)
        chosen.append(Counterexample(claim_id=claim_id, justification=justification.strip()))
    return Falsification(
        counterexamples=tuple(chosen),
        limitation=limitation.strip() if isinstance(limitation, str) else None,
        test=test.strip(),
    )


def _claim_entry(entity: Any, by_claim: Mapping[str, str]) -> dict[str, Any]:
    payload = entity.payload
    return {
        "id": entity.id,
        "text": str(payload.get("text") or ""),
        "quote": str(payload.get("quote") or ""),
        "facets": payload.get("facets") or {},
        "citation_token": str(payload.get("citation_token") or ""),
        "relation": by_claim.get(entity.id),
    }


@dataclass(frozen=True)
class FalsificationCall:
    """The deterministic input of one falsification, plus the claims it shows."""

    hypothesis_id: str
    hypothesis: str
    claims: tuple[dict[str, Any], ...]
    prompt: ExtractionPrompt


def prepare_falsification(
    store: LiseStore, hypothesis_id: str, *, candidates: int = 20
) -> FalsificationCall:
    """Build the claim pool and the prompt; no model call, no write.

    The pool is the hypothesis's current evidence plus the claims a lexical
    search of its text brings up, so the answer can name a claim the evidence
    step skipped. It is sorted by claim id, so the prompt is reproducible.
    """
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None:
        raise ValidationError(f"falsify: unknown hypothesis {hypothesis_id!r}")
    if hypothesis.kind != "hypothesis":
        raise ValidationError(f"falsify: {hypothesis_id!r} is not a hypothesis")
    question = str(hypothesis.payload.get("text") or "").strip()
    if not question:
        raise ValidationError(f"falsify: hypothesis {hypothesis_id!r} has no text")

    links = [link for link in corpus.links_of(hypothesis_id) if link.rel in EVIDENCE_RELATIONS]
    by_claim = {link.dst_id: link.rel for link in links}
    evidence = corpus.get_many([link.dst_id for link in links])
    pool: dict[str, Any] = {
        claim_id: entity
        for claim_id, entity in evidence.items()
        if entity is not None and entity.kind == "claim"
    }
    for entity in corpus.find_claims(question, limit=max(0, candidates)):
        if entity.kind == "claim":
            pool.setdefault(entity.id, entity)
    claims = [_claim_entry(entity, by_claim) for _, entity in sorted(pool.items())]
    if not claims:
        raise ValidationError(f"falsify: no claims to test hypothesis {hypothesis_id!r}")

    prompt = build_falsifier_prompt(question, claims)
    return FalsificationCall(
        hypothesis_id=hypothesis_id,
        hypothesis=question,
        claims=tuple(claims),
        prompt=prompt,
    )


def report_falsification(call: FalsificationCall, raw: RawExtraction) -> dict[str, Any]:
    """Validate one answer against the claims shown and render the report."""
    result = parse_falsification(raw.raw_json, call.claims)
    by_id = {str(claim["id"]): claim for claim in call.claims}
    report = {
        "hypothesis_id": call.hypothesis_id,
        "hypothesis": call.hypothesis,
        "model": raw.model,
        "prompt_version": call.prompt.prompt_version,
        "claims_seen": len(call.claims),
        "counterexamples": [
            {
                "claim_id": item.claim_id,
                "citation_token": by_id[item.claim_id]["citation_token"],
                "relation": by_id[item.claim_id]["relation"],
                "text": by_id[item.claim_id]["text"],
                "justification": item.justification,
            }
            for item in result.counterexamples
        ],
        "limitation": result.limitation,
        "test": result.test,
    }
    return report


def falsify(
    store: LiseStore,
    hypothesis_id: str,
    client: FalsifierClient,
    *,
    candidates: int = 20,
) -> dict[str, Any]:
    """Ask the model to falsify one hypothesis; never write to the corpus."""
    call = prepare_falsification(store, hypothesis_id, candidates=candidates)
    return report_falsification(call, client.complete(call.prompt))
