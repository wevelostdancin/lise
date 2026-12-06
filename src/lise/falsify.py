"""Try to falsify one hypothesis against the claims the corpus holds.

The contradiction matrix says when two claims disagree; this pass asks the
model to look for the evidence that would end the hypothesis: a counterexample
in the claims, the boundary the evidence already reveals, and one observation
that would settle the question. It reads the corpus and writes nothing: a
falsification is a question to a researcher, not a new edge.

Recording is the one opt-in write: the report becomes an artifact and one audit
row, so a negative result survives the terminal without becoming evidence. No
claim, edge or hypothesis version is written, and the content address makes a
repeat of the same answer idempotent.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from lise.artifacts import ArtifactStore
from lise.extractor import RESPONSE_FORMAT, SCHEMA_SHA256, ExtractionPrompt, RawExtraction
from lise.kernel import LiseStore
from lise.models import DIRECTIONAL_EVIDENCE_RELATIONS, ValidationError

__all__ = [
    "FALSIFICATION_PROMPT_VERSION",
    "FALSIFIER_SYSTEM_PROMPT",
    "FALSIFIER_USER_TEMPLATE",
    "RECORD_ACTION",
    "Falsification",
    "FalsificationCall",
    "FalsifierClient",
    "attempts",
    "build_falsifier_prompt",
    "falsify",
    "parse_falsification",
    "prepare_falsification",
    "record_falsification",
    "report_falsification",
]

#: The audit action of one recorded falsification. The detail line reads
#: "falsification <hypothesis> <sha256> counterexamples=<n>", so a reader of
#: the journal sees a sentence rather than a blob, and attempts finds its rows.
RECORD_ACTION = "record_falsification"
_RECORD_PREFIX = "falsification"
#: A hypothesis id is one token: the audit detail is a sentence that attempts
#: must read back exactly, so whitespace and control characters are refused at
#: write time instead of producing a row nobody can parse.
_ID_PATTERN = re.compile(r"[^\s\x00-\x1f\x7f]{1,128}")
_DETAIL_PATTERN = re.compile(
    r"falsification ([^\s\x00-\x1f\x7f]{1,128}) ([0-9a-f]{64}) counterexamples=(\d+)"
)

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
    store: LiseStore,
    hypothesis_id: str,
    *,
    candidates: int = 20,
    paper_ids: Sequence[str] | None = None,
) -> FalsificationCall:
    """Build the claim pool and the prompt; no model call, no write.

    The pool is the hypothesis's current evidence plus the claims a lexical
    search of its text brings up, so the answer can name a claim the evidence
    step skipped. It is sorted by claim id, so the prompt is reproducible.

    `paper_ids` restricts the pool to one run's papers. A multi-topic database
    would otherwise answer one question with another topic's claims, and the
    falsifier would name a counterexample the run never read.
    """
    allowed = None if paper_ids is None else {str(paper_id) for paper_id in paper_ids}
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None:
        raise ValidationError(f"falsify: unknown hypothesis {hypothesis_id!r}")
    if hypothesis.kind != "hypothesis":
        raise ValidationError(f"falsify: {hypothesis_id!r} is not a hypothesis")
    question = str(hypothesis.payload.get("text") or "").strip()
    if not question:
        raise ValidationError(f"falsify: hypothesis {hypothesis_id!r} has no text")

    links = [
        link
        for link in corpus.links_of(hypothesis_id)
        if link.rel in DIRECTIONAL_EVIDENCE_RELATIONS
    ]
    by_claim = {link.dst_id: link.rel for link in links}
    evidence = corpus.get_many([link.dst_id for link in links])
    pool: dict[str, Any] = {
        claim_id: entity
        for claim_id, entity in evidence.items()
        if entity is not None
        and entity.kind == "claim"
        and (allowed is None or str(entity.payload.get("paper_id")) in allowed)
    }
    for entity in corpus.find_claims(question, limit=max(0, candidates)):
        if entity.kind == "claim" and (
            allowed is None or str(entity.payload.get("paper_id")) in allowed
        ):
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
    paper_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Ask the model to falsify one hypothesis; never write to the corpus."""
    call = prepare_falsification(store, hypothesis_id, candidates=candidates, paper_ids=paper_ids)
    return report_falsification(call, client.complete(call.prompt))


def _record_parts(store: LiseStore, report: Mapping[str, Any]) -> tuple[str, int]:
    """The hypothesis and the counterexample count a record needs.

    The id must be one token: the audit detail is read back by attempts, and a
    whitespace inside the id would make a written row unreadable. A record for
    a hypothesis the corpus does not hold is refused too, so a typo cannot leave
    an orphan artifact nobody can find from a hypothesis.
    """
    hypothesis_id = report.get("hypothesis_id")
    if not isinstance(hypothesis_id, str) or _ID_PATTERN.fullmatch(hypothesis_id) is None:
        raise ValidationError(
            "a recorded falsification needs a hypothesis_id without whitespace"
            " or control characters"
        )
    hypothesis = store.corpus().get(hypothesis_id)
    if hypothesis is None or hypothesis.kind != "hypothesis":
        raise ValidationError(f"record_falsification: unknown hypothesis {hypothesis_id!r}")
    counterexamples = report.get("counterexamples", ())
    if not isinstance(counterexamples, (list, tuple)):
        raise ValidationError("counterexamples must be a list")
    return hypothesis_id, len(counterexamples)


def record_falsification(
    store: LiseStore,
    artifacts: ArtifactStore,
    report: Mapping[str, Any],
    *,
    session_id: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Keep one report as an artifact plus one audit row; never touch the corpus.

    A falsification is a question to a researcher, so recording it writes no
    claim, no edge and no hypothesis version. The content address makes the
    record idempotent: the same answer recorded twice keeps one attempt, and a
    different answer is a second attempt, not a correction of the first.
    """
    hypothesis_id, count = _record_parts(store, report)
    text = json.dumps(dict(report), ensure_ascii=False, sort_keys=True, indent=2)
    ref = artifacts.put(text)
    detail = f"{_RECORD_PREFIX} {hypothesis_id} {ref.sha256} counterexamples={count}"
    with store.write_transaction():
        existing = _find_record(store.audit_by_action(RECORD_ACTION), hypothesis_id, detail, run_id)
        if existing is not None:
            parsed = _parse_record_detail(str(existing["detail"]))
            return {
                "recorded": False,
                "hypothesis_id": hypothesis_id,
                "artifact": parsed[1] if parsed is not None else ref.sha256,
                "counterexamples": parsed[2] if parsed is not None else count,
                "created_at": existing["created_at"],
            }
        store.add_audit("agent", RECORD_ACTION, session_id, detail, run_id)
    return {
        "recorded": True,
        "hypothesis_id": hypothesis_id,
        "artifact": ref.sha256,
        "counterexamples": count,
    }


def _parse_record_detail(detail: str) -> tuple[str, str, int] | None:
    """Read the one-line audit detail; a foreign row is not an attempt.

    The parser refuses a line it did not write instead of guessing, so a
    renamed action or a hand-edited journal cannot be mistaken for a record.
    """
    match = _DETAIL_PATTERN.fullmatch(detail)
    if match is None:
        return None
    return match.group(1), match.group(2), int(match.group(3))


def _find_record(
    rows: Sequence[Mapping[str, Any]],
    hypothesis_id: str,
    detail: str,
    run_id: str | None,
) -> Mapping[str, Any] | None:
    """The row this record would duplicate, if any.

    A repeated answer is one attempt even across runs; an explicit run_id names
    one call, so a second answer under the same run is a repeat of the record
    rather than a new attempt. Both checks stay inside one hypothesis: one run
    may legitimately record attempts for several hypotheses.
    """
    for row in rows:
        parsed = _parse_record_detail(str(row["detail"]))
        if parsed is None or parsed[0] != hypothesis_id:
            continue
        if row["detail"] == detail or (run_id is not None and row["run_id"] == run_id):
            return row
    return None


def attempts(
    store: LiseStore,
    hypothesis_id: str,
    *,
    artifacts: ArtifactStore | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """List the recorded falsifications of one hypothesis, newest first.

    Without an artifact store each row keeps the digest, the date, the run and
    the counterexample count; with one, the row carries the report it was
    recorded from, or the reason the artifact cannot be read. Listing never
    changes the corpus.
    """
    corpus = store.corpus()
    hypothesis = corpus.get(hypothesis_id)
    if hypothesis is None or hypothesis.kind != "hypothesis":
        raise ValidationError(f"attempts: unknown hypothesis {hypothesis_id!r}")
    items: list[dict[str, Any]] = []
    records: list[tuple[dict[str, Any], tuple[str, str, int]]] = []
    for row in store.audit_by_action(RECORD_ACTION):
        parsed = _parse_record_detail(str(row["detail"]))
        if parsed is None:
            raise ValidationError(f"attempts: unreadable falsification record {row['detail']!r}")
        records.append((row, parsed))
    if limit <= 0:
        return {"hypothesis_id": hypothesis_id, "attempts": items, "count": 0}
    for row, parsed in records:
        if parsed[0] != hypothesis_id:
            continue
        _, sha256, count = parsed
        item: dict[str, Any] = {
            "artifact": sha256,
            "created_at": row["created_at"],
            "run_id": row["run_id"],
            "counterexamples": count,
            "report": None,
            "problem": None,
        }
        if artifacts is not None:
            try:
                text = artifacts.get(sha256)
            except LookupError:
                item["problem"] = f"artifact {sha256} is missing"
            else:
                try:
                    item["report"] = json.loads(text)
                except json.JSONDecodeError:
                    item["problem"] = f"artifact {sha256} is not valid JSON"
        items.append(item)
        if len(items) >= max(0, limit):
            break
    return {"hypothesis_id": hypothesis_id, "attempts": items, "count": len(items)}
