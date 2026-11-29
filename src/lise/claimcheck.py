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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lise.extractor import RESPONSE_FORMAT, SCHEMA_SHA256, ExtractionPrompt, RawExtraction
from lise.kernel import LiseStore
from lise.models import ValidationError

__all__ = [
    "CLAIM_CHECK_BATCH_PROMPT_VERSION",
    "CLAIM_CHECK_BATCH_SYSTEM_PROMPT",
    "CLAIM_CHECK_BATCH_USER_TEMPLATE",
    "CLAIM_CHECK_PROMPT_VERSION",
    "CLAIM_CHECK_SYSTEM_PROMPT",
    "CLAIM_CHECK_USER_TEMPLATE",
    "VERDICTS",
    "ClaimCheck",
    "ClaimCheckCall",
    "ClaimCheckerClient",
    "build_claim_batch_prompt",
    "build_claim_check_prompt",
    "check_claim",
    "check_paper",
    "check_paper_batch",
    "parse_claim_batch",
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

_BATCH_KEYS = frozenset({"verdicts"})
_BATCH_ITEM_KEYS = frozenset({"index", "verdict", "reason"})

#: One call may cover a whole paper: the same task, numbered. The verdict
#: vocabulary and the reason rule are the single-check ones; a batch that drops,
#: repeats or invents an index is refused, because a silently missing verdict
#: would read as "clean".
_BATCH_SHAPE = '{"verdicts": [{"index": 1, "verdict": "follows", "reason": "one sentence"}]}'

CLAIM_CHECK_BATCH_SYSTEM_PROMPT = (
    "You check whether each of several claims follows from its own verbatim quote. "
    "You see a numbered list of claim/quote pairs; you do not see the rest of the "
    "paper and must not assume it. Each quote was already checked character by "
    "character against the paper, so do not judge whether it exists. Return exactly "
    "one JSON object shaped like "
    + _BATCH_SHAPE
    + ". Give exactly one entry per pair, using the pair's number as index, with no "
    "extras; a missing or repeated index is an error. verdict is follows when the "
    "quote states the claim's result under the claim's conditions, without making it "
    "stronger; overstates when the quote supports a weaker, narrower or less certain "
    "statement (direction, magnitude, certainty, subgroup); unsupported when the "
    "quote does not report the result at all (background, method, another outcome); "
    "summary when the claim is the authors' aggregate or conclusion and the quote is "
    "one of its parts, which is not a defect by itself. reason is one sentence in "
    "your own words and is mandatory for every verdict except follows. Never rewrite "
    "a claim and never invent a quote. Answer with JSON only, with no prose before or "
    "after it."
)

CLAIM_CHECK_BATCH_USER_TEMPLATE = "Claim {index}: {claim}\nQuote {index}: {quote}\n"

CLAIM_CHECK_BATCH_PROMPT_VERSION = hashlib.sha256(
    (
        CLAIM_CHECK_BATCH_SYSTEM_PROMPT
        + "\n"
        + CLAIM_CHECK_BATCH_USER_TEMPLATE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]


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


def build_claim_batch_prompt(claims: Sequence[Mapping[str, Any]]) -> ExtractionPrompt:
    """Number every claim/quote pair and build the one-call input."""
    if not claims:
        raise ValidationError("a batch claim check needs at least one claim")
    blocks: list[str] = []
    paper_id = ""
    for index, claim in enumerate(claims, start=1):
        text = str(claim.get("text") or "").strip()
        quote = str(claim.get("quote") or "").strip()
        if not text:
            raise ValidationError(f"batch claim {index} needs a non-empty claim")
        if not quote:
            raise ValidationError(f"batch claim {index} needs a non-empty quote")
        if not paper_id:
            paper_id = str(claim.get("paper_id") or "")
        blocks.append(
            CLAIM_CHECK_BATCH_USER_TEMPLATE.format(index=index, claim=text, quote=quote).strip()
        )
    user = "\n\n".join(blocks)
    return ExtractionPrompt(
        paper_id=paper_id,
        artifact_sha256="",
        prompt_version=CLAIM_CHECK_BATCH_PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=user,
        messages=(
            {"role": "system", "content": CLAIM_CHECK_BATCH_SYSTEM_PROMPT},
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


def parse_claim_batch(raw_json: str, count: int) -> list[ClaimCheck]:
    """Validate one batch answer against the closed vocabulary and every index."""
    if count < 0:
        raise ValidationError("a batch claim check needs a non-negative claim count")
    try:
        data = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"batch claim check is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("batch claim check must be a JSON object")
    unknown = set(data) - _BATCH_KEYS
    if unknown:
        raise ValidationError(f"unknown batch key(s) {', '.join(sorted(unknown))}")
    items = data.get("verdicts")
    if not isinstance(items, (list, tuple)):
        raise ValidationError("batch claim check verdicts must be a list")
    answers: dict[int, ClaimCheck] = {}
    for item in items:
        if not isinstance(item, Mapping):
            raise ValidationError("a batch verdict must be a JSON object")
        unknown = set(item) - _BATCH_ITEM_KEYS
        if unknown:
            raise ValidationError(f"unknown claim check key(s) {', '.join(sorted(unknown))}")
        index = item.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            raise ValidationError("a batch index must be an integer")
        if not 1 <= index <= count:
            raise ValidationError(f"batch index {index} is out of range 1..{count}")
        if index in answers:
            raise ValidationError(f"duplicate batch index {index}")
        verdict = item.get("verdict")
        if verdict not in VERDICTS:
            raise ValidationError(
                f"unknown verdict {verdict!r}: expected one of {sorted(VERDICTS)}"
            )
        reason = item.get("reason", "")
        if not isinstance(reason, str):
            raise ValidationError("reason must be a string")
        if verdict != "follows" and not reason.strip():
            raise ValidationError("a non-follows verdict needs a reason")
        answers[index] = ClaimCheck(verdict=str(verdict), reason=reason.strip())
    missing = [index for index in range(1, count + 1) if index not in answers]
    if missing:
        raise ValidationError(f"missing batch index(es): {', '.join(map(str, missing))}")
    return [answers[index] for index in range(1, count + 1)]


def prepare_claim_check(store: LiseStore, claim_id: str) -> ClaimCheckCall:
    """Read one stored claim and build its prompt; nothing is written."""
    claim = store.corpus().get(claim_id)
    if claim is None:
        raise ValidationError(f"claim check: unknown claim {claim_id!r}")
    if claim.kind != "claim":
        raise ValidationError(f"claim check: {claim_id!r} is not a claim")
    entry = _claim_entry(claim)
    return ClaimCheckCall(claim_id=claim_id, claim=entry, prompt=build_claim_check_prompt(entry))


def _result_row(entry: Mapping[str, Any], answer: ClaimCheck) -> dict[str, Any]:
    """One verdict in the shape every caller and the CLI already print."""
    return {
        "claim_id": entry["id"],
        "paper_id": entry["paper_id"],
        "citation_token": entry["citation_token"],
        "verdict": answer.verdict,
        "reason": answer.reason,
    }


def check_claim(store: LiseStore, claim_id: str, client: ClaimCheckerClient) -> dict[str, Any]:
    """Ask the verifier about one claim; never write to the corpus."""
    call = prepare_claim_check(store, claim_id)
    answer = parse_claim_check(client.complete(call.prompt).raw_json)
    return _result_row(call.claim, answer)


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


def check_paper_batch(
    store: LiseStore,
    paper_id: str,
    client: ClaimCheckerClient,
    *,
    limit: int = 200,
) -> dict[str, Any]:
    """Check every stored claim of one paper in a single model call.

    The trade is the per-claim isolation: a batch asks about many pairs at once,
    so one malformed answer fails the whole paper instead of one verdict. An
    empty paper is a zero report and calls nothing.
    """
    paper = store.corpus().get(paper_id)
    if paper is None:
        raise ValidationError(f"claim check: unknown paper {paper_id!r}")
    if paper.kind != "paper":
        raise ValidationError(f"claim check: {paper_id!r} is not a paper")
    claims = store.corpus().claims_of(paper_id, limit=limit)
    verdicts = {verdict: 0 for verdict in VERDICTS}
    if not claims:
        return {
            "paper_id": paper_id,
            "claims": 0,
            "verdicts": verdicts,
            "rejected": 0,
            "results": [],
        }
    entries = [_claim_entry(claim) for claim in claims]
    prompt = build_claim_batch_prompt(entries)
    answers = parse_claim_batch(client.complete(prompt).raw_json, len(entries))
    results = [_result_row(entry, answer) for entry, answer in zip(entries, answers, strict=True)]
    for item in results:
        verdicts[item["verdict"]] += 1
    return {
        "paper_id": paper_id,
        "claims": len(results),
        "verdicts": verdicts,
        "rejected": verdicts["overstates"] + verdicts["unsupported"],
        "results": results,
    }
