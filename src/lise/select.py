"""Pick the claims of one paper that answer a question.

The model never writes a claim: it chooses among claims that already passed
quote verification, and the only thing it adds is a hypothesis→claim link with a
relation and a justification. Relevance is therefore an evidence edge, not a
score — a claim that does not answer the question is not linked, and a claim
that contradicts it is linked as `refutes`, not hidden in a ranking.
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
    "PROMPT_VERSION",
    "SELECTION_SYSTEM_PROMPT",
    "SELECTION_USER_TEMPLATE",
    "Selection",
    "SelectionClient",
    "apply_selection",
    "build_selection_prompt",
    "parse_selection",
    "select_for_paper",
]

_SELECTION_SHAPE = (
    '{"selections": [{"index": 0, "relation": "supports", "justification": "one sentence"}]}'
)

#: The task is a choice among existing claims, so the prompt is one system
#: message and a compact numbered list; the paper text is never sent.
SELECTION_SYSTEM_PROMPT = (
    "You choose which claims of one paper answer a research question. The claims "
    "are already extracted and quote-verified; never rewrite them. Select a claim "
    "only if it bears on the question: a result that supports the expected effect, "
    "a result that contradicts it (including a null result), or a result that "
    "bounds it (population, dose, design, time). A claim that merely mentions the "
    "topic is not selected. Return exactly one JSON object shaped like "
    + _SELECTION_SHAPE
    + ". relation is supports (evidence for the proposition in the question), "
    "refutes (evidence against it) or neutral (qualifies the answer without moving "
    "it). justification is one sentence in your own words. An empty list is a valid "
    "answer when no claim answers the question. Answer with JSON only, with no prose "
    "before or after it."
)

#: Every fixed label lives here, so editing one changes PROMPT_VERSION.
SELECTION_USER_TEMPLATE = "Question: {question}\nPaper: {paper_id}\nClaims:\n"

#: sha256 over the fixed material of the selection prompt, truncated to 12 hex.
PROMPT_VERSION = hashlib.sha256(
    (
        SELECTION_SYSTEM_PROMPT
        + "\n"
        + SELECTION_USER_TEMPLATE
        + "\n"
        + json.dumps(RESPONSE_FORMAT, sort_keys=True)
    ).encode("utf-8")
).hexdigest()[:12]

_KEYS = frozenset({"index", "relation", "justification"})


@dataclass(frozen=True)
class Selection:
    """One chosen claim: the link the model proposes, not a new claim."""

    claim_id: str
    relation: str
    justification: str


class SelectionClient(Protocol):
    """The same transport shape as the extractor; a fake is enough in tests."""

    def complete(self, prompt: ExtractionPrompt) -> RawExtraction: ...


def _claim_line(index: int, claim: Mapping[str, Any]) -> str:
    facets = ", ".join(
        f"{key}={value}" for key, value in sorted((claim.get("facets") or {}).items())
    )
    text = str(claim.get("text") or "").strip()
    quote = str(claim.get("quote") or "").strip()
    return f"[{index}] {text}\n    facets: {facets}\n    quote: {quote[:400]}"


def build_selection_prompt(
    paper_id: str,
    question: str,
    claims: Sequence[Mapping[str, Any]],
) -> ExtractionPrompt:
    """Build the deterministic input of one selection call.

    `ExtractionPrompt` is reused on purpose: it is the input shape the single
    model seam already accepts, and a second dataclass would duplicate it.
    """
    asked = question.strip()
    if not asked:
        raise ValidationError("a selection needs a non-empty question")
    if not claims:
        raise ValidationError("a selection needs at least one claim")
    body = "\n".join(_claim_line(index, claim) for index, claim in enumerate(claims))
    user = (
        SELECTION_USER_TEMPLATE.replace("{question}", asked).replace("{paper_id}", paper_id) + body
    )
    return ExtractionPrompt(
        paper_id=paper_id,
        artifact_sha256="",
        prompt_version=PROMPT_VERSION,
        schema_sha256=SCHEMA_SHA256,
        text=user,
        messages=(
            {"role": "system", "content": SELECTION_SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ),
        response_format=dict(RESPONSE_FORMAT),
    )


def parse_selection(
    raw_json: str,
    claims: Sequence[Mapping[str, Any]],
) -> tuple[Selection, ...]:
    """Validate one model answer against the claims that were shown.

    A hallucinated index, a duplicate, an unknown relation or an empty
    justification is a refusal, not a warning: the link would point at a claim
    the model never saw or at a relation the graph does not know.
    """
    try:
        data = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValidationError(f"selection is not valid JSON: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValidationError("selection must be a JSON object")
    unknown = set(data) - {"selections"}
    if unknown:
        raise ValidationError(f"unknown selection key(s) {', '.join(sorted(unknown))}")
    items = data.get("selections", [])
    if not isinstance(items, (list, tuple)):
        raise ValidationError("selections must be a list")

    seen: set[int] = set()
    chosen: list[Selection] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValidationError("selection must be an object")
        extra = set(item) - _KEYS
        if extra:
            raise ValidationError(f"unknown selection field(s) {', '.join(sorted(extra))}")
        index = item.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("index must be an integer")
        if not 0 <= index < len(claims):
            raise ValidationError(f"index {index} is outside the {len(claims)} claims shown")
        if index in seen:
            raise ValidationError(f"claim {index} is selected twice")
        relation = item.get("relation")
        if relation not in EVIDENCE_RELATIONS:
            raise ValidationError(
                f"unknown relation {relation!r}: expected one of {sorted(EVIDENCE_RELATIONS)}"
            )
        justification = item.get("justification")
        if not isinstance(justification, str) or not justification.strip():
            raise ValidationError("a selected claim needs a justification")
        seen.add(index)
        chosen.append(
            Selection(
                claim_id=str(claims[index].get("id") or ""),
                relation=str(relation),
                justification=justification.strip(),
            )
        )
    for selection in chosen:
        if not selection.claim_id:
            raise ValidationError("a selected claim has no id")
    return tuple(chosen)


def select_for_paper(
    client: SelectionClient,
    paper_id: str,
    question: str,
    claims: Sequence[Mapping[str, Any]],
) -> tuple[Selection, ...]:
    """Ask the model once which claims of one paper answer the question."""
    prompt = build_selection_prompt(paper_id, question, claims)
    raw = client.complete(prompt)
    return parse_selection(raw.raw_json, claims)


def apply_selection(
    store: LiseStore,
    hypothesis_id: str,
    selections: Sequence[Selection],
    *,
    session_id: str,
    run_id: str | None = None,
) -> list[str]:
    """Write the chosen links through `add_evidence`; no claim is created."""
    from lise import service

    corpus = store.corpus()
    written: list[str] = []
    for selection in selections:
        claim = corpus.get(selection.claim_id)
        if claim is None or claim.kind != "claim":
            raise ValidationError(f"selection {selection.claim_id!r} is not a claim")
        service.add_evidence(
            store,
            hypothesis_id,
            selection.claim_id,
            relation=selection.relation,
            justification=selection.justification,
            session_id=session_id,
            run_id=run_id,
        )
        written.append(selection.claim_id)
    return written
