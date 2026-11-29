"""Does a stored claim follow from its own verbatim quote?

The citation gate proves the quote reads at its offsets in the artifact. This
seam asks the next question and nothing more: does the claim say what the quote
says? A second model judges one claim at a time, sees only the claim, its quote
and its facets, and returns a closed verdict. It is read-only: a verdict is a
question to a researcher, never an edge, a status or a rewritten claim.

Without human annotation this is the semantic half of verification: the quote is
checked mechanically, the claim-to-quote relation by a model that did not
produce it. Agreement is reported as agreement, never as truth.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from lise.extractor import RESPONSE_FORMAT, SCHEMA_SHA256, ExtractionPrompt, RawExtraction
from lise.kernel import LiseStore
from lise.models import ValidationError

__all__ = [
    "CLAIM_CHECK_PROMPT_VERSION",
    "CLAIM_CHECK_SYSTEM_PROMPT",
    "CLAIM_CHECK_USER_TEMPLATE",
    "VERDICTS",
    "ClaimCheck",
    "ClaimCheckCall",
    "ClaimCheckerClient",
    "build_claim_check_prompt",
    "check_claim",
    "check_paper",
    "parse_claim_check",
    "prepare_claim_check",
]

#: The closed vocabulary. "follows" accepts the claim as stated; "summary"
#: names an author's aggregate that the quote does not carry and that is not a
#: defect by itself (the extractor allows summary sentences); the other two name
#: why the quote does not carry the claim.
VERDICTS: tuple[str, ...] = ("follows", "overstates", "unsupported", "summary")

_SHAPE = '{"verdict": "follows", "reason": "one sentence"}'

CLAIM_CHECK_SYSTEM_PROMPT = (
    "You check whether one claim follows from the verbatim quote that was stored "
    "for it. You see the claim and its quote; you do not see the rest of the "
    "paper and must not assume it. The quote was already checked character by "
    "character against the paper, so do not judge whether it exists. Return "
    "exactly one JSON object shaped like "
    + _SHAPE
    + ". verdict is follows when the quote states the claim's result under the "
    "claim's conditions, without making it stronger; overstates when the quote "
    "supports a weaker, narrower or less certain statement (direction, magnitude, "
    "certainty, subgroup); unsupported when the quote does not report the result "
    "at all (background, method, another outcome); summary when the claim is the "
    "authors' aggregate or conclusion and the quote is one of its parts, which is "
    "not a defect by itself. reason is one sentence in your own words and is "
    "mandatory for every verdict except follows. Never rewrite the claim and "
    "never invent a quote. Answer with JSON only, with no prose before or after it."
)

CLAIM_CHECK_USER_TEMPLATE = "Claim: {claim}\nQuote: {quote}\n"

CLAIM_CHECK_PROMPT_VERSION = hashlib.sha256(
    (
        CLAIM_CHECK_SYSTEM_PROMPT
        + "\n"
        + CLAIM_CHECK_USER_TEMPLATE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]

_KEYS = frozenset({"verdict", "reason"})


@dataclass(frozen=True)
class ClaimCheck:
    """One model answer: a closed verdict and the sentence behind it."""

    verdict: str
    reason: str


@dataclass(frozen=True)
class ClaimCheckCall:
    """The deterministic input of one check, plus the claim it is about."""

    claim_id: str
    claim: dict[str, Any]
    prompt: ExtractionPrompt


class ClaimCheckerClient(Protocol):
    """The same transport shape as the other seams; a fake is enough in tests."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...


def _claim_entry(entity: Any) -> dict[str, Any]:
    payload = entity.payload
    return {
        "id": entity.id,
        "paper_id": str(payload.get("paper_id") or ""),
        "text": str(payload.get("text") or ""),
        "quote": str(payload.get("quote") or ""),
        "citation_token": str(payload.get("citation_token") or ""),
        "facets": payload.get("facets") or {},
    }


def build_claim_check_prompt(claim: Mapping[str, Any]) -> ExtractionPrompt:
    """Build the deterministic input of one check; no model call, no write."""
    text = str(claim.get("text") or "").strip()
    quote = str(claim.get("quote") or "").strip()
    if not text:
        raise ValidationError("a claim check needs a non-empty claim")
    if not quote:
        raise ValidationError("a claim check needs a non-empty quote")
    user = CLAIM_CHECK_USER_TEMPLATE.replace("{claim}", text).replace("{quote}", quote)
    return ExtractionPrompt(
        paper_id=str(claim.get("paper_id") or ""),
        artifact_sha256="",
        prompt_version=CLAIM_CHECK_PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=user,
        messages=(
            {"role": "system", "content": CLAIM_CHECK_SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ),
        response_format=dict(RESPONSE_FORMAT),
    )


def parse_claim_check(raw_json: str) -> ClaimCheck:
    """Validate one answer against the closed vocabulary and the reason rule."""
    try:
        data = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"claim check is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("claim check must be a JSON object")
    unknown = set(data) - _KEYS
    if unknown:
        raise ValidationError(f"unknown claim check key(s) {', '.join(sorted(unknown))}")
    verdict = data.get("verdict")
    if verdict not in VERDICTS:
        raise ValidationError(f"unknown verdict {verdict!r}: expected one of {sorted(VERDICTS)}")
    reason = data.get("reason", "")
    if not isinstance(reason, str):
        raise ValidationError("reason must be a string")
    if verdict != "follows" and not reason.strip():
        raise ValidationError("a non-follows verdict needs a reason")
    return ClaimCheck(verdict=str(verdict), reason=reason.strip())


def prepare_claim_check(store: LiseStore, claim_id: str) -> ClaimCheckCall:
    """Read one stored claim and build its prompt; nothing is written."""
    claim = store.corpus().get(claim_id)
    if claim is None:
        raise ValidationError(f"claim check: unknown claim {claim_id!r}")
    if claim.kind != "claim":
        raise ValidationError(f"claim check: {claim_id!r} is not a claim")
    entry = _claim_entry(claim)
    return ClaimCheckCall(claim_id=claim_id, claim=entry, prompt=build_claim_check_prompt(entry))


def check_claim(store: LiseStore, claim_id: str, client: ClaimCheckerClient) -> dict[str, Any]:
    """Ask the verifier about one claim; never write to the corpus."""
    call = prepare_claim_check(store, claim_id)
    answer = parse_claim_check(client.complete(call.prompt).raw_json)
    return {
        "claim_id": claim_id,
        "paper_id": call.claim["paper_id"],
        "citation_token": call.claim["citation_token"],
        "verdict": answer.verdict,
        "reason": answer.reason,
    }


def check_paper(
    store: LiseStore,
    paper_id: str,
    client: ClaimCheckerClient,
    *,
    limit: int = 200,
) -> dict[str, Any]:
    """Check every stored claim of one paper, newest corpus order first seen.

    A paper with no claims is a zero report, not an error: "nothing to verify"
    is a measurement of the corpus, not a failed call.
    """
    paper = store.corpus().get(paper_id)
    if paper is None:
        raise ValidationError(f"claim check: unknown paper {paper_id!r}")
    if paper.kind != "paper":
        raise ValidationError(f"claim check: {paper_id!r} is not a paper")
    claims = store.corpus().claims_of(paper_id, limit=limit)
    results = [check_claim(store, claim.id, client) for claim in claims]
    verdicts = {verdict: 0 for verdict in VERDICTS}
    for item in results:
        verdicts[item["verdict"]] += 1
    return {
        "paper_id": paper_id,
        "claims": len(results),
        "verdicts": verdicts,
        "rejected": verdicts["overstates"] + verdicts["unsupported"],
        "results": results,
    }
